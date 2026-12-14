//! Narrow SQLite FFI. The daemon authorizes the table projection, the desktop reads rows.
//! No caller SQL, extensions, database writes, WAL creation or raw BLOB transfer.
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

fn cell(stmt: &Statement, index: c_int) -> Result<Value> {
    // SAFETY: index is within column_count, sqlite3_step just yielded ROW.
    // The borrowed buffer is copied before any next call that advances the cursor.
    unsafe {
        match sqlite3_column_type(stmt.0, index) {
            5 => Ok(Value::Null),
            4 => Ok(json!(format!(
                "〈BLOB · {} B〉",
                sqlite3_column_bytes(stmt.0, index)
            ))),
            _ => {
                let ptr = sqlite3_column_text(stmt.0, index);
                let bytes = sqlite3_column_bytes(stmt.0, index);
                if ptr.is_null() || bytes < 0 {
                    return Err("无法读取字段".into());
                }
                let raw = std::slice::from_raw_parts(ptr, (bytes as usize).min(2048));
                let mut text = String::from_utf8_lossy(raw).into_owned();
                if bytes > 2048 {
                    text.push('…');
                }
                Ok(Value::String(text))
            }
        }
    }
}

pub(super) fn page(
    path: &Path,
    table: &str,
    offset: u64,
    limit: u64,
    expected: u64,
) -> Result<Value> {
    if !(1..=100).contains(&limit)
        || offset > 9_007_199_254_740_991
        || table.is_empty()
        || table.chars().count() > 120
        || !(1..=256).contains(&expected)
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
        sqlite3_limit(db.0, 0, 1024 * 1024);
        sqlite3_limit(db.0, 2, 256);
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
    let stmt = db.prepare(&format!(
        "SELECT * FROM \"{quoted}\" LIMIT {} OFFSET {offset}",
        limit + 1
    ))?;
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
                .to_string_lossy()
                .chars()
                .take(128)
                .collect::<String>(),
        );
    }
    let mut rows = Vec::new();
    let mut total = 0;
    let mut next = None;
    loop {
        // SAFETY: statement and read-only connection are live.
        match unsafe { sqlite3_step(stmt.0) } {
            DONE => break,
            ROW => {
                if rows.len() as u64 >= limit || total >= 512 * 1024 {
                    next = Some(offset + rows.len() as u64);
                    break;
                }
                let row = (0..count)
                    .map(|i| cell(&stmt, i))
                    .collect::<Result<Vec<_>>>()?;
                total += row
                    .iter()
                    .filter_map(Value::as_str)
                    .map(str::len)
                    .sum::<usize>();
                rows.push(row);
            }
            _ => return Err("表只读分页失败或超时".into()),
        }
    }
    check_logs(path)?;
    Ok(json!({"columns":columns,"rows":rows,"next":next}))
}
