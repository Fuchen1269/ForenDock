//! Offline loopback WebKit/browser frontend. No directory browsing, CORS, uploads or cookies.
use forendock_bridge::{Bridge, Result};
use serde_json::{Value, json};
use std::{
    env, fs,
    io::{self, Read, Write},
    net::{Ipv4Addr, Shutdown, TcpListener, TcpStream},
    path::PathBuf,
    sync::Arc,
    thread,
    time::Duration,
};

type Response = (u16, String, Vec<u8>);
const CSP: &str = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; \
img-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; \
object-src 'none'; form-action 'none'";

struct App {
    bridge: Bridge,
    dist: PathBuf,
    host: String,
    token: String,
}

fn json_response(code: u16, data: Value) -> Response {
    (
        code,
        "application/json; charset=utf-8".to_string(),
        data.to_string().into_bytes(),
    )
}

impl App {
    fn asset(&self, path: &str) -> Result<Response> {
        let name = if path == "/" {
            "index.html"
        } else {
            path.strip_prefix('/').ok_or("路径无效")?
        };
        if name.starts_with('.')
            || !name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
        {
            return Err("路径无效".into());
        }
        let mime = match name.rsplit('.').next() {
            Some("js") => "text/javascript; charset=utf-8",
            Some("css") => "text/css; charset=utf-8",
            Some("svg") => "image/svg+xml",
            Some("html") if name == "index.html" => "text/html; charset=utf-8",
            _ => return Err("资源不存在".into()),
        };
        let file = self.dist.join(name);
        if file.canonicalize().map_err(|_| "资源不存在")? != file || !file.is_file() {
            return Err("资源不存在".into());
        }
        Ok((
            200,
            mime.to_string(),
            fs::read(file).map_err(|_| "读取资源失败")?,
        ))
    }

    fn request(&self, stream: &mut TcpStream) -> Result<Response> {
        let mut buf = [0u8; 16384];
        let mut used = 0;
        let end = loop {
            if used == buf.len() {
                return Err("请求头过大".into());
            }
            let n = stream.read(&mut buf[used..]).map_err(|_| "请求超时")?;
            if n == 0 {
                return Err("连接关闭".into());
            }
            used += n;
            if let Some(i) = buf[..used].windows(4).position(|s| s == b"\r\n\r\n") {
                break i + 4;
            }
        };
        let mut headers = [httparse::EMPTY_HEADER; 64];
        let mut req = httparse::Request::new(&mut headers);
        if !req
            .parse(&buf[..end])
            .map_err(|_| "请求错误")?
            .is_complete()
        {
            return Err("请求头不完整".into());
        }
        let path = req.path.ok_or("缺少路径")?;
        let header = |key: &str| {
            let mut values = req
                .headers
                .iter()
                .filter(|h| h.name.eq_ignore_ascii_case(key));
            let raw = values.next()?.value;
            if values.next().is_some() {
                return None;
            }
            std::str::from_utf8(raw).ok()
        };
        let forbidden = || {
            Ok(json_response(
                403,
                json!({"message":"本机工作台连接无效，请使用启动时的地址"}),
            ))
        };
        if header("host") != Some(&self.host)
            || req
                .headers
                .iter()
                .any(|h| h.name.eq_ignore_ascii_case("transfer-encoding"))
        {
            return forbidden();
        }
        if req.method == Some("GET") {
            if path == "/health" {
                return Ok(json_response(200, json!({"ready":true})));
            }
            return self.asset(path);
        }
        if req.method != Some("POST")
            || header("origin") != Some(&format!("http://{}", self.host))
            || header("x-forendock") != Some(&self.token)
            || header("content-type") != Some("application/json")
        {
            return forbidden();
        }
        let size = header("content-length")
            .and_then(|v| v.parse::<usize>().ok())
            .ok_or("缺少请求长度")?;
        if size > 12288 || used - end > size {
            return Err("请求长度无效".into());
        }
        let mut body = vec![0u8; size];
        body[..used - end].copy_from_slice(&buf[end..used]);
        stream
            .read_exact(&mut body[used - end..])
            .map_err(|_| "请求体不完整")?;
        let args: Value = serde_json::from_slice(&body).map_err(|_| "请求体无效")?;
        match path {
            "/rpc" => Ok(json_response(200, self.bridge.control(&args)?)),
            "/table" => Ok(json_response(200, self.bridge.table(&args)?)),
            "/locate" => Ok(json_response(200, self.bridge.locate(&args)?)),
            "/window" => Ok((
                200,
                "application/octet-stream".into(),
                self.bridge.read_window(&args)?,
            )),
            "/image" => {
                let (mime, data) = self.bridge.image(&args)?;
                Ok((200, mime, data))
            }
            _ => Err("未注册的本地操作".into()),
        }
    }

    fn respond(&self, mut stream: TcpStream) -> io::Result<()> {
        stream.set_read_timeout(Some(Duration::from_secs(5)))?;
        stream.set_write_timeout(Some(Duration::from_secs(20)))?;
        let (code, mime, data) = self
            .request(&mut stream)
            .unwrap_or_else(|msg| json_response(400, json!({"message":msg})));
        let status = match code {
            200 => "OK",
            403 => "Forbidden",
            _ => "Bad Request",
        };
        write!(
            stream,
            "HTTP/1.1 {code} {status}\r\nContent-Type: {mime}\r\nContent-Length: {}\r\n\
Connection: close\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n\
X-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\nCross-Origin-Resource-Policy: same-origin\r\n\
Content-Security-Policy: {CSP}\r\n\r\n",
            data.len()
        )?;
        stream.write_all(&data)?;
        // An early rejection can race a body sent in a separate TCP segment.
        // Finish the response first and drain a bounded tail without interpreting it.
        if code != 200 {
            stream.shutdown(Shutdown::Write)?;
            stream.set_read_timeout(Some(Duration::from_millis(150)))?;
            let _ = io::copy(&mut stream.take(12288), &mut io::sink());
        }
        Ok(())
    }
}

fn main() -> Result<()> {
    let args: Vec<String> = env::args().collect();
    if args.len() != 4 {
        return Err("使用 scripts/start_dev.sh 启动工作台".into());
    }
    let bridge = Bridge::new(&args[1])?;
    let dist = PathBuf::from(&args[2])
        .canonicalize()
        .map_err(|_| "请先构建桌面资源")?;
    let port = args[3].parse::<u16>().map_err(|_| "端口无效")?;
    let mut token = String::new();
    io::stdin().read_line(&mut token).map_err(|_| "启动失败")?;
    let token = token.trim().to_owned();
    if token.len() != 64 || !token.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("会话无效".into());
    }
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, port)).map_err(|_| "本机端口不可用")?;
    let host = listener.local_addr().map_err(|_| "监听失败")?.to_string();
    let app = Arc::new(App {
        bridge,
        dist,
        host,
        token,
    });
    println!("http://{}/", app.host);
    io::stdout().flush().map_err(|_| "启动失败")?;
    // The supervisor owns stdin. Stop if it exits, including on a closed terminal.
    thread::spawn(|| {
        let mut b = [0];
        let _ = io::stdin().read(&mut b);
        std::process::exit(0);
    });
    for incoming in listener.incoming() {
        if Arc::strong_count(&app) > 24 {
            continue;
        }
        if let Ok(stream) = incoming {
            let app = Arc::clone(&app);
            thread::spawn(move || {
                let _ = app.respond(stream);
            });
        }
    }
    Ok(())
}
