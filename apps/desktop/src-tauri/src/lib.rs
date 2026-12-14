//! Shared process-local data plane for Tauri and offline preview.
//! Webviews can request only case-bound URIs. No command accepts a filesystem path.
mod sqlite;

use serde_json::{Value, json};
use std::{
    fs::{self, File, OpenOptions},
    io::{BufRead, BufReader, Read, Seek, SeekFrom, Write},
    net::{Ipv4Addr, TcpStream},
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
    time::Duration,
};

const FRAME: usize = 12288;
const TIMEOUT: Duration = Duration::from_secs(90);
const MODIFIED: &str = "原件身份已变化，请重新导入";
static SEQ: AtomicU64 = AtomicU64::new(1);
pub type Result<T> = std::result::Result<T, String>;

#[derive(Clone)]
pub struct Bridge {
    root: PathBuf,
}

fn string<'a>(value: &'a Value, field: &str) -> Result<&'a str> {
    value[field]
        .as_str()
        .ok_or_else(|| format!("需要字段 {field}"))
}

fn integer(value: &Value, field: &str, default: u64) -> Result<u64> {
    value.get(field).map_or(Ok(default), |v| {
        v.as_u64().ok_or_else(|| format!("需要整数 {field}"))
    })
}

fn send_request<S: Read + Write>(mut stream: S, request: &[u8]) -> Result<Value> {
    stream.write_all(request).map_err(|_| "守护进程不可写")?;
    let mut out = Vec::new();
    BufReader::new(stream)
        .take(FRAME as u64)
        .read_until(b'\n', &mut out)
        .map_err(|_| "守护进程读取超时")?;
    if !out.ends_with(b"\n") || out.len() > FRAME {
        return Err("守护进程响应不完整".into());
    }
    serde_json::from_slice(&out).map_err(|_| "守护进程响应格式错误".into())
}

fn transport(desc: &Value, request: &[u8]) -> Result<Value> {
    match string(desc, "mode")? {
        #[cfg(unix)]
        "unix" => {
            let sock = std::os::unix::net::UnixStream::connect(string(desc, "address")?)
                .map_err(|_| "无法访问案件控制通道")?;
            sock.set_read_timeout(Some(TIMEOUT))
                .map_err(|e| e.to_string())?;
            sock.set_write_timeout(Some(TIMEOUT))
                .map_err(|e| e.to_string())?;
            send_request(sock, request)
        }
        "loopback" => {
            let port = u16::try_from(integer(desc, "address", 0)?).map_err(|_| "端口无效")?;
            let sock = TcpStream::connect_timeout(
                &(Ipv4Addr::LOCALHOST, port).into(),
                Duration::from_secs(4),
            )
            .map_err(|_| "本地守护进程不可用")?;
            sock.set_read_timeout(Some(TIMEOUT))
                .map_err(|e| e.to_string())?;
            sock.set_write_timeout(Some(TIMEOUT))
                .map_err(|e| e.to_string())?;
            send_request(sock, request)
        }
        _ => Err("此宿主请使用守护进程 --transport loopback".into()),
    }
}

impl Bridge {
    pub fn new(root: impl AsRef<Path>) -> Result<Self> {
        let root = root.as_ref().canonicalize().map_err(|_| "工作区不存在")?;
        if !root.is_dir() {
            return Err("工作区不是目录".into());
        }
        Ok(Self { root })
    }

    pub fn control(&self, request: &Value) -> Result<Value> {
        let method = string(request, "method")?;
        let project = &request["project"];
        if (project.as_str().is_none() || project.as_str() == Some(""))
            && !matches!(method, "project.list" | "case.status")
        {
            return Err("请先选择案件".into());
        }
        let descriptor = self.root.join(".control.json");
        let meta = fs::symlink_metadata(&descriptor).map_err(|_| "请先启动 forendock-daemon")?;
        if !meta.is_file() || meta.len() > FRAME as u64 {
            return Err("控制端无效".into());
        }
        let desc: Value =
            serde_json::from_slice(&fs::read(descriptor).map_err(|_| "无法读取控制端")?)
                .map_err(|_| "控制端格式无效")?;
        let id = SEQ.fetch_add(1, Ordering::Relaxed);
        let mut packet = serde_json::to_vec(&json!({"jsonrpc":"2.0","id":id,"auth":string(&desc,"auth")?,
            "method":method, "params":request.get("params").cloned().unwrap_or(json!({})), "project":project}))
            .map_err(|_| "参数无效")?;
        packet.push(b'\n');
        if packet.len() > FRAME {
            return Err("消息过长".into());
        }
        let response = transport(&desc, &packet)?;
        if response["jsonrpc"] != "2.0" || response["id"] != id {
            return Err("守护进程响应编号不符".into());
        }
        if let Some(err) = response.get("error") {
            return Err(err["message"].as_str().unwrap_or("请求失败").to_owned());
        }
        let value = response.get("result").ok_or("无效的服务响应")?;
        if serde_json::to_vec(&value["data"])
            .map_err(|_| "无效数据")?
            .len()
            > 4000
        {
            return Err("案件摘要超过预算".into());
        }
        Ok(value.clone())
    }

    fn evidence(&self, request: &Value) -> Result<Evidence> {
        let uri = string(request, "uri")?;
        let reply = self.control(
            &json!({"method":"vfs.resolve", "project":request["project"],
                                         "params":{"uri":uri}}),
        )?;
        let row = &reply["data"];
        Evidence::open(
            PathBuf::from(string(&reply, "artifact_path")?),
            string(row, "stamp")?.to_owned(),
            string(row, "kind")?.to_owned(),
        )
    }

    pub fn read_window(&self, request: &Value) -> Result<Vec<u8>> {
        self.evidence(request)?.window(
            integer(request, "offset", 0)?,
            integer(request, "length", 4096)?,
        )
    }

    pub fn locate(&self, request: &Value) -> Result<Value> {
        let mut file = self.evidence(request)?;
        let (offset, encoding) =
            line_position(&mut file.file, file.size, integer(request, "line", 1)?)?;
        file.verify()?;
        Ok(json!({"offset":offset, "encoding":encoding}))
    }

    pub fn image(&self, request: &Value) -> Result<(String, Vec<u8>)> {
        let mut file = self.evidence(request)?;
        let mime = match file.kind.as_str() {
            "png" => "image/png",
            "jpeg" => "image/jpeg",
            "gif" => "image/gif",
            "bmp" => "image/bmp",
            _ => return Err("仅支持已登记的栅格图片".into()),
        };
        if file.size > 32 * 1024 * 1024 {
            return Err("图片超过本地预览上限 32 MiB".into());
        }
        let data = file.read(0, file.size)?;
        Ok((mime.into(), data))
    }

    pub fn table(&self, request: &Value) -> Result<Value> {
        let file = self.evidence(request)?;
        let table = string(request, "table")?;
        if file.kind != "sqlite" {
            return Err("请选择本案数据库".into());
        }
        let schema = self.control(&json!({"project":request["project"], "method":"sql.schema",
                                       "params":{"uri":request["uri"],"table":table}}))?;
        if schema["data"]["stamp"] != file.stamp {
            return Err(MODIFIED.into());
        }
        file.verify()?;
        let data = sqlite::page(
            &file.path,
            table,
            integer(request, "offset", 0)?,
            integer(request, "limit", 50)?,
            integer(&schema["data"], "columns", 0)?,
        )?;
        file.verify()?;
        Ok(data)
    }
}

// Compute a one-based line pointer locally. Never send text or entire logs over RPC.
fn line_position(file: &mut impl Read, size: u64, line: u64) -> Result<(u64, &'static str)> {
    if line == 0 {
        return Err("行号从 1 开始".into());
    }
    if size == 0 && line == 1 {
        return Ok((0, "utf-8"));
    }
    let max = 64 * 1024 * 1024;
    let mut bytes = vec![0; 65536];
    let mut encoding = "utf-8";
    let mut newline: &[u8] = b"\n";
    let mut start = 0;
    let mut current = 1;
    while start < size && start < max {
        let length = (size - start).min(bytes.len() as u64) as usize;
        let block = &mut bytes[..length];
        file.read_exact(block).map_err(|_| "无法读取文本")?;
        if start == 0 {
            if block.starts_with(&[255, 254]) {
                encoding = "utf-16le";
                newline = b"\n\0";
            } else if block.starts_with(&[254, 255]) {
                encoding = "utf-16be";
                newline = b"\0\n";
            }
            if line == 1 {
                return Ok((0, encoding));
            }
        }
        for (i, unit) in block.chunks_exact(newline.len()).enumerate() {
            if unit == newline {
                current += 1;
                let pos = start + ((i + 1) * newline.len()) as u64;
                if current == line && pos < size {
                    return Ok((pos, encoding));
                }
            }
        }
        start += length as u64;
    }
    Err(if size > max {
        "行定位扫描上限为 64 MiB，请改用字节偏移"
    } else {
        "行号超出文件"
    }
    .into())
}

struct Evidence {
    file: File,
    size: u64,
    path: PathBuf,
    kind: String,
    stamp: String,
}

#[cfg(unix)]
fn matches(meta: &fs::Metadata, stamp: &str) -> bool {
    use std::os::unix::fs::MetadataExt;
    let mtime = meta.mtime() as i128 * 1_000_000_000 + meta.mtime_nsec() as i128;
    let ctime = meta.ctime() as i128 * 1_000_000_000 + meta.ctime_nsec() as i128;
    stamp
        == format!(
            "{}/{}/{}/{}/{}",
            meta.dev(),
            meta.ino(),
            meta.size(),
            mtime,
            ctime
        )
}

#[cfg(windows)]
fn matches(meta: &fs::Metadata, stamp: &str) -> bool {
    use std::os::windows::fs::MetadataExt;
    let fields: Vec<_> = stamp.split('/').collect();
    let mtime = (meta.last_write_time() as i128 - 116444736000000000) * 100;
    fields.len() == 5
        && meta.file_attributes() & 0x400 == 0
        && fields[2] == meta.file_size().to_string()
        && fields[3] == mtime.to_string()
}

impl Evidence {
    fn open(path: PathBuf, stamp: String, kind: String) -> Result<Self> {
        if !path.is_absolute()
            || !fs::symlink_metadata(&path).is_ok_and(|m| m.is_file() && matches(&m, &stamp))
        {
            return Err(MODIFIED.into());
        }
        let mut options = OpenOptions::new();
        options.read(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
            if path.canonicalize().map_err(|_| MODIFIED)? != path {
                return Err(MODIFIED.into());
            }
        }
        let file = options.open(&path).map_err(|_| "无法只读打开文件")?;
        let size = file.metadata().map_err(|_| MODIFIED)?.len();
        let record = Self {
            file,
            size,
            path,
            kind,
            stamp,
        };
        record.verify()?;
        Ok(record)
    }

    fn verify(&self) -> Result<()> {
        for meta in [self.file.metadata(), fs::symlink_metadata(&self.path)] {
            if !meta.is_ok_and(|m| m.is_file() && matches(&m, &self.stamp)) {
                return Err(MODIFIED.into());
            }
        }
        Ok(())
    }

    fn read(&mut self, offset: u64, length: u64) -> Result<Vec<u8>> {
        let count = self.size.checked_sub(offset).ok_or("偏移越界")?.min(length);
        let mut data = vec![0; count as usize];
        self.file
            .seek(SeekFrom::Start(offset))
            .map_err(|_| "无法定位")?;
        self.file.read_exact(&mut data).map_err(|_| "读取失败")?;
        self.verify()?;
        Ok(data)
    }

    fn window(&mut self, offset: u64, length: u64) -> Result<Vec<u8>> {
        if !(4096..=65536).contains(&length) {
            return Err("读取窗口须为 4 至 64 KiB".into());
        }
        self.read(offset, length)
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::os::unix::fs::MetadataExt;

    fn fixture(name: &str) -> PathBuf {
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../../tests/fixtures/sample")
            .join(name)
            .canonicalize()
            .expect("run scripts/gen_fixtures.py")
    }

    fn evidence() -> Evidence {
        let path = fixture("disk.raw");
        let meta = path.metadata().unwrap();
        let stamp = format!(
            "{}/{}/{}/{}/{}",
            meta.dev(),
            meta.ino(),
            meta.size(),
            meta.mtime() * 1_000_000_000 + meta.mtime_nsec(),
            meta.ctime() * 1_000_000_000 + meta.ctime_nsec()
        );
        Evidence::open(path, stamp, "raw".into()).unwrap()
    }

    #[test]
    fn sector_offsets_are_local_bounded_and_exact() {
        let mut file = evidence();
        assert!(file.window(0, 4095).is_err());
        assert!(file.window(0, 65537).is_err());
        assert!(file.window(file.size + 1, 4096).is_err());
        assert_eq!(file.window(file.size - 20, 65536).unwrap().len(), 20);
        assert_eq!(&file.window(1048576, 4096).unwrap()[..8], b"FD-SYNTH");
        assert_eq!(&file.window(0, 65536).unwrap()[510..512], &[0x55, 0xaa]);
        file.stamp = "stale".to_owned();
        assert!(file.window(0, 4096).is_err());
    }

    #[test]
    fn bounded_line_location() {
        let mut data = vec![b'x'; 65535];
        data.extend_from_slice(b"\nsecond\r\nnext\n");
        let locate = |line| line_position(&mut &data[..], data.len() as u64, line);
        assert_eq!(locate(2).unwrap(), (65536, "utf-8"));
        assert_eq!(locate(3).unwrap(), (65544, "utf-8"));
        assert!(locate(4).is_err());
        assert!(locate(0).is_err());
        let mut utf16 = &[255, 254, 65, 0, 10, 0, 66, 0][..];
        assert_eq!(line_position(&mut utf16, 8, 2).unwrap(), (6, "utf-16le"));
        let mut big = &[254, 255, 0, 65, 0, 10, 0, 66][..];
        assert_eq!(line_position(&mut big, 8, 2).unwrap(), (6, "utf-16be"));
    }

    #[test]
    fn readonly_pagination_and_quoted_identifiers() {
        let db = fixture("ledger.sqlite");
        let original = fs::read(&db).unwrap();
        let first = sqlite::page(&db, "transfers", 0, 2, 6).unwrap();
        assert_eq!(first["next"], 2);
        assert_eq!(first["rows"][0][0], "1");
        let last = sqlite::page(&db, "transfers", 2, 2, 6).unwrap();
        assert!(last["next"].is_null());
        assert_eq!(last["rows"][0][0], "3");
        assert!(sqlite::page(&db, "transfers", 0, 101, 6).is_err());
        assert!(sqlite::page(&db, "transfers", 0, 20, 9).is_err());
        assert!(sqlite::page(&db, "transfers\" WHERE 1; --", 0, 20, 6).is_err());
        assert_eq!(fs::read(&db).unwrap(), original);
    }

    #[test]
    fn unbound_web_requests_rejected() {
        let bridge = Bridge::new(fixture("disk.raw").parent().unwrap()).unwrap();
        assert!(bridge.control(&json!({"method":"settings.reset"})).is_err());
        assert!(
            bridge
                .read_window(&json!({"path":fixture("disk.raw")}))
                .is_err()
        );
        assert!(bridge.image(&json!({"uri":"file:///test"})).is_err());
    }
}
