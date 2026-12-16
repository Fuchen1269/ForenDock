//! Narrow SQLite FFI. The daemon authorizes the table projection, the desktop reads rows.
//! No caller SQL, extensions, database writes, WAL creation or transfer of raw cells via the daemon.
mod incremental;
use super::Result;
use serde_json::{Value, json};
use std::{
    ffi::{CStr, CString, c_char, c_int, c_void},
    path::Path,
    ptr,
    time::{Duration, Instant},
};

type Handle = *mut c_void;
const READ_ONLY: c_int = 1;
const URI: c_int = 0x40;
const ROW: c_int = 100;
const DONE: c_int = 101;
const TOO_BIG: c_int = 18;

#[cfg_attr(windows, link(name = "winsqlite3"))]
#[cfg_attr(not(windows), link(name = "sqlite3"))]
unsafe extern "C" {
    fn sqlite3_open_v2(
        name: *const c_char,
        db: *mut Handle,
        flags: c_int,
        vfs: *const c_char,
    ) -> c_int;
    fn sqlite3_close(db: Handle) -> c_int;
    fn sqlite3_db_readonly(db: Handle, name: *const c_char) -> c_int;
    fn sqlite3_prepare_v2(
        db: Handle,
        sql: *const c_char,
        n: c_int,
        stmt: *mut Handle,
        tail: *mut *const c_char,
    ) -> c_int;
    fn sqlite3_finalize(stmt: Handle) -> c_int;
    fn sqlite3_step(stmt: Handle) -> c_int;
    fn sqlite3_stmt_readonly(stmt: Handle) -> c_int;
    fn sqlite3_column_name(stmt: Handle, i: c_int) -> *const c_char;
    fn sqlite3_column_count(stmt: Handle) -> c_int;
    fn sqlite3_column_type(stmt: Handle, i: c_int) -> c_int;
    fn sqlite3_column_blob(stmt: Handle, i: c_int) -> *const u8;
    fn sqlite3_column_double(stmt: Handle, i: c_int) -> f64;
    fn sqlite3_column_int64(stmt: Handle, i: c_int) -> i64;
    fn sqlite3_column_text(stmt: Handle, i: c_int) -> *const u8;
    fn sqlite3_column_bytes(stmt: Handle, i: c_int) -> c_int;
    fn sqlite3_limit(db: Handle, id: c_int, value: c_int) -> c_int;
    fn sqlite3_progress_handler(
        db: Handle,
        n: c_int,
        func: unsafe extern "C" fn(Handle) -> c_int,
        ctx: Handle,
    );
}

struct Db(Handle);
struct Statement(Handle);
impl Drop for Db {
    fn drop(&mut self) {
        // SAFETY: handle is owned by Db. All statements go out of scope first.
        unsafe {
            sqlite3_close(self.0);
        }
    }
}
impl Drop for Statement {
    fn drop(&mut self) {
        // SAFETY: a Statement is created for exactly one prepare call.
        unsafe {
            sqlite3_finalize(self.0);
        }
    }
}
impl Db {
    fn prepare(&self, sql: &str) -> Result<Statement> {
        let sql = CString::new(sql).map_err(|_| "表名无效")?;
        let mut stmt = ptr::null_mut();
        // SAFETY: SQL is terminated and valid for the entire call. prepare_v2 copies the text.
        let code =
            unsafe { sqlite3_prepare_v2(self.0, sql.as_ptr(), -1, &mut stmt, ptr::null_mut()) };
        if code != 0 || stmt.is_null() {
            return Err("表结构不可用".into());
        }
        Ok(Statement(stmt))
    }
}

fn check_logs(path: &Path) -> Result<()> {
    for suffix in ["-wal", "-journal"] {
        let mut side = path.as_os_str().to_owned();
        side.push(suffix);
        match std::fs::symlink_metadata(side) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
            Ok(m) if m.is_file() && m.len() == 0 => (),
            _ => return Err("检测到日志，请使用一致的只读快照".into()),
        }
    }
    Ok(())
}

fn file_uri(path: &Path) -> Result<CString> {
    if !path.is_absolute() || !path.is_file() {
        return Err("需要已登记的绝对路径".into());
    }
    let raw = path.to_str().ok_or("文件名无法表示")?;
    #[cfg(windows)]
    let raw = raw.trim_start_matches(r"\\?\").replace('\\', "/");
    let mut uri = String::from("file:");
    #[cfg(windows)]
    uri.push('/');
    for b in raw.bytes() {
        if b.is_ascii_alphanumeric() || b"/.-_:".contains(&b) {
            uri.push(char::from(b));
        } else {
            uri.push_str(&format!("%{b:02X}"));
        }
    }
    uri.push_str("?mode=ro&immutable=1");
    CString::new(uri).map_err(|_| "文件名无效".into())
}

unsafe extern "C" fn progress(context: Handle) -> c_int {
    // SAFETY: the stack deadline outlives the database and all synchronous sqlite3_step calls.
    let deadline = unsafe { &*context.cast::<Instant>() };
    c_int::from(Instant::now() >= *deadline)
}

const MAX_CELL: i32 = 64 * 1024 * 1024;
const CELL_WINDOW: usize = 4096;

fn bytes(stmt: &Statement, index: c_int, blob: bool) -> Result<&[u8]> {
    // SAFETY: the caller has just received ROW and checked column_count. Only the declared
    // SQLite storage class is read. No stepping, finalization or further conversions occur
    // before the caller has consumed the slice. An empty BLOB may have a null pointer.
    unsafe {
        let ptr = if blob {
            sqlite3_column_blob(stmt.0, index)
        } else {
            sqlite3_column_text(stmt.0, index)
        };
        let n = sqlite3_column_bytes(stmt.0, index);
        if n == 0 && blob {
            return Ok(&[]);
        }
        if ptr.is_null() || !(0..=MAX_CELL).contains(&n) {
            return Err("无法读取字段字节".into());
        }
        Ok(std::slice::from_raw_parts(ptr, n as usize))
    }
}

fn hex(raw: &[u8]) -> String {
    const DIGITS: &[u8] = b"0123456789abcdef";
    let mut out = String::with_capacity(2 * raw.len());
    for byte in raw {
        out.push(DIGITS[(byte >> 4) as usize] as char);
        out.push(DIGITS[(byte & 15) as usize] as char);
    }
    out
}

fn cell(stmt: &Statement, index: c_int) -> Result<(Value, &'static str, Option<usize>)> {
    // SAFETY: index is within column_count and the cursor is on a live result row.
    unsafe {
        match sqlite3_column_type(stmt.0, index) {
            5 => Ok((Value::Null, "NULL", None)),
            1 => Ok((
                json!(sqlite3_column_int64(stmt.0, index).to_string()),
                "INTEGER",
                None,
            )),
            2 => Ok((
                json!(sqlite3_column_double(stmt.0, index).to_string()),
                "REAL",
                None,
            )),
            kind => {
                let raw = bytes(stmt, index, kind == 4)?;
                let size = raw.len();
                if kind == 4 {
                    return Ok((json!(format!("BLOB · {size} B")), "BLOB", Some(size)));
                }
                match std::str::from_utf8(raw) {
                    Ok(text) if size <= CELL_WINDOW && !text.contains('\0') => {
                        Ok((json!(text), "TEXT", None))
                    }
                    Ok(_) => Ok((json!(format!("TEXT · {size} B")), "TEXT", Some(size))),
                    Err(_) => Ok((
                        json!(format!("TEXT · 非法 UTF-8 · {size} B")),
                        "TEXT_INVALID",
                        Some(size),
                    )),
                }
            }
        }
    }
}

fn window(stmt: &Statement, index: c_int, start: usize) -> Result<Value> {
    // SAFETY: the requested index has been bounded and the result row is still live.
    let kind = unsafe { sqlite3_column_type(stmt.0, index) };
    if kind != 3 && kind != 4 {
        return Err("仅文本或 BLOB 可按字节查看".into());
    }
    let raw = bytes(stmt, index, kind == 4)?;
    let size = raw.len();
    if start > size {
        return Err("字段位置越界".into());
    }
    let mut end = size.min(start + CELL_WINDOW);
    let mut text = None;
    if kind == 3 {
        // Split a valid UTF-8 field on character boundaries without changing the byte address.
        if let Ok(value) = std::str::from_utf8(raw) {
            while !value.is_char_boundary(end) {
                end -= 1;
            }
            text = value.get(start..end);
        }
    }
    Ok(
        json!({"size":size,"start":start,"hex":hex(&raw[start..end]),"text":text,
              "next":(end<size).then_some(end),"type":if kind==3 {"TEXT"} else {"BLOB"}}),
    )
}

pub(super) fn page(
    path: &Path,
    table: &str,
    offset: u64,
    limit: u64,
    expected: u64,
    field: Option<(u64, u64)>,
) -> Result<Value> {
    if !(1..=100).contains(&limit)
        || offset > 9_007_199_254_740_991
        || table.contains('\0')
        || expected == 0
    {
        return Err("数据页参数无效".into());
    }
    check_logs(path)?;
    let name = file_uri(path)?;
    let mut deadline = Instant::now() + Duration::from_secs(4);
    let mut handle = ptr::null_mut();
    // SAFETY: C strings and out-pointer remain valid. Open is strictly read-only without CREATE.
    let code = unsafe { sqlite3_open_v2(name.as_ptr(), &mut handle, READ_ONLY | URI, ptr::null()) };
    let db = Db(handle);
    if code != 0 || handle.is_null() || unsafe { sqlite3_db_readonly(db.0, c"main".as_ptr()) } != 1
    {
        return Err("无法只读打开 SQLite".into());
    }
    // SAFETY: use a live connection only on this thread. Constants are SQLite limit IDs.
    unsafe {
        sqlite3_limit(db.0, 0, MAX_CELL);
        // Keep the engine's schema limit intact even if unrelated tables are wider.
        if expected > sqlite3_limit(db.0, 2, -1) as u64 {
            return Err("本机 SQLite 的最大列数低于该表列数".into());
        }
        sqlite3_limit(db.0, 7, 0);
        sqlite3_progress_handler(db.0, 4096, progress, (&raw mut deadline).cast());
    }
    for pragma in ["trusted_schema=OFF", "query_only=ON", "temp_store=MEMORY"] {
        let stmt = db.prepare(&format!("PRAGMA {pragma}"))?;
        if unsafe { sqlite3_step(stmt.0) } != DONE {
            return Err("只读环境初始化失败".into());
        }
    }
    let quoted = table.replace('"', "\"\"");
    // Match the table scan used to assign mobile evidence line numbers.
    let source = incremental::source(&db, &quoted)?;
    let scan = |skipped: u64| {
        db.prepare(&format!(
            "SELECT t.* FROM {source} LIMIT {} OFFSET {}",
            limit + 1 - skipped,
            offset + skipped
        ))
    };
    let mut stmt = scan(0)?;
    let count = unsafe { sqlite3_column_count(stmt.0) };
    if count as u64 != expected || unsafe { sqlite3_stmt_readonly(stmt.0) } != 1 {
        return Err("数据表结构已变化".into());
    }
    let mut columns = Vec::new();
    for i in 0..count {
        // SAFETY: i is a valid result index. Copy the C name before stepping.
        let ptr = unsafe { sqlite3_column_name(stmt.0, i) };
        if ptr.is_null() {
            return Err("列名无效".into());
        }
        columns.push(
            unsafe { CStr::from_ptr(ptr) }
                .to_str()
                .map_err(|_| "列名编码无效")?
                .to_owned(),
        );
    }
    let alias = incremental::rowid(&db, &columns, &source);
    let row_budget = 4 * 1024 * 1024;
    let per_value = row_budget / count;
    let mut rows = Vec::new();
    let mut types = Vec::new();
    let mut fields = Vec::new();
    let mut total = 0;
    let mut next = None;
    loop {
        // SAFETY: statement and read-only connection are live. Do not inspect the
        // original result row after SQLITE_TOOBIG, even for unaffected columns.
        let rc = unsafe {
            // LENGTH applies per value. On failure each affected column
            // gets a separate read with no other large projections live.
            sqlite3_limit(db.0, 0, per_value);
            let code = sqlite3_step(stmt.0);
            sqlite3_limit(db.0, 0, row_budget);
            code
        };
        if rc == DONE {
            break;
        }
        if rc != ROW && rc != TOO_BIG {
            return Err("表只读分页失败或超时".into());
        }
        if rows.len() as u64 >= limit || total >= 512 * 1024 {
            next = Some(offset + rows.len() as u64);
            break;
        }
        let deferred = if rc == TOO_BIG {
            Some(incremental::Row::at(
                &db,
                table,
                &source,
                alias,
                offset + rows.len() as u64,
            )?)
        } else {
            None
        };
        if let Some((column, start)) = field {
            if column >= expected || start > c_int::MAX as u64 {
                return Err("字段坐标无效".into());
            }
            let data = match &deferred {
                Some(entry) => entry
                    .field(&columns[column as usize])?
                    .read(start as usize)?,
                None => window(&stmt, column as c_int, start as usize)?,
            };
            check_logs(path)?;
            return Ok(data);
        }
        let mut row = Vec::new();
        let mut row_types = Vec::new();
        for (i, column) in columns.iter().enumerate() {
            let (value, kind, size) = match &deferred {
                Some(entry) => entry.field(column)?.summary()?,
                None => cell(&stmt, i as c_int)?,
            };
            if let Some(n) = size {
                fields.push(json!({"row":rows.len(),"column":i,"size":n}));
            }
            row.push(value);
            row_types.push(kind);
        }
        types.push(row_types);
        total += row
            .iter()
            .filter_map(Value::as_str)
            .map(str::len)
            .sum::<usize>();
        rows.push(row);
        if deferred.is_some() {
            stmt = scan(rows.len() as u64)?;
        }
    }
    check_logs(path)?;
    if field.is_some() {
        return Err("所选数据行已不存在".into());
    }
    Ok(json!({"columns":columns,"rows":rows,"types":types,"fields":fields,"next":next}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_cells_and_local_windows() {
        let mut handle = ptr::null_mut();
        // SAFETY: private in-memory connection, valid C string, and writable out-pointer.
        let rc =
            unsafe { sqlite3_open_v2(c":memory:".as_ptr(), &mut handle, READ_ONLY, ptr::null()) };
        assert_eq!(rc, 0);
        let db = Db(handle);
        let sql = "SELECT 9223372036854775807,CAST(x'61ff00' AS TEXT),x'0000ff', x'', NULL, 1.2, replace(hex(zeroblob(1000)), '0', '汉')";
        let stmt = db.prepare(sql).unwrap();
        // SAFETY: the prepared statement has seven columns and outlives the following reads.
        assert_eq!(unsafe { sqlite3_step(stmt.0) }, ROW);
        assert_eq!(cell(&stmt, 0).unwrap().0, "9223372036854775807");
        assert_eq!(cell(&stmt, 1).unwrap().1, "TEXT_INVALID");
        assert_eq!(window(&stmt, 1, 0).unwrap()["hex"], "61ff00");
        assert_eq!(window(&stmt, 2, 1).unwrap()["hex"], "00ff");
        assert_eq!(window(&stmt, 3, 0).unwrap()["hex"], "");
        assert!(window(&stmt, 3, 1).is_err());
        assert_eq!(cell(&stmt, 4).unwrap().0, Value::Null);
        assert_eq!(cell(&stmt, 5).unwrap().0, "1.2");
        let first = window(&stmt, 6, 0).unwrap();
        let second = window(&stmt, 6, first["next"].as_u64().unwrap() as usize).unwrap();
        assert_eq!(
            first["text"].as_str().unwrap().to_owned() + second["text"].as_str().unwrap(),
            "汉".repeat(2000)
        );
    }
}
