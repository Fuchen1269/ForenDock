//! Re-read a failing projection by physical rowid so a large value does not hide its neighbours.
use super::*;

#[cfg_attr(windows, link(name = "winsqlite3"))]
#[cfg_attr(not(windows), link(name = "sqlite3"))]
unsafe extern "C" {
    fn sqlite3_blob_open(
        db: Handle,
        schema: *const c_char,
        table: *const c_char,
        column: *const c_char,
        rid: i64,
        write: c_int,
        out: *mut Handle,
    ) -> c_int;
    fn sqlite3_blob_bytes(blob: Handle) -> c_int;
    fn sqlite3_blob_read(blob: Handle, out: Handle, length: c_int, offset: c_int) -> c_int;
    fn sqlite3_blob_close(blob: Handle) -> c_int;
}

pub(super) struct Row<'a> {
    db: &'a Db,
    table: &'a str,
    rid: Option<i64>,
    tail: String,
}

pub(super) enum Field<'a> {
    Inline(Statement),
    Stored(Blob<'a>),
    Extract(&'static str),
}

pub(super) struct Blob<'a> {
    _db: &'a Db,
    handle: Handle,
    size: usize,
    kind: &'static str,
    encoding: String,
}

impl Drop for Blob<'_> {
    fn drop(&mut self) {
        // SAFETY: a successful open is owned by exactly one Blob, with its database still alive.
        unsafe {
            sqlite3_blob_close(self.handle);
        }
    }
}

fn one(db: &Db, query: &str) -> Result<Statement> {
    let stmt = db.prepare(query)?;
    // SAFETY: statement is a live, locally composed SELECT or read-only PRAGMA.
    if unsafe { sqlite3_step(stmt.0) } != ROW || unsafe { sqlite3_column_count(stmt.0) } != 1 {
        return Err("原始字段的记录或类型不可读".into());
    }
    Ok(stmt)
}

pub(super) fn source(db: &Db, quoted: &str) -> Result<String> {
    let table = format!("main.\"{quoted}\" AS t");
    let list = db.prepare(&format!("PRAGMA main.table_list(\"{quoted}\")"))?;
    // SAFETY: table_list's fifth column is the WITHOUT ROWID flag. Check the
    // actual host's result shape and step before reading it.
    if unsafe { sqlite3_column_count(list.0) } < 5 || unsafe { sqlite3_step(list.0) } != ROW {
        return Err("未能核实表的存储结构".into());
    }
    if unsafe { sqlite3_column_int64(list.0, 4) } == 0 {
        return Ok(format!("{table} NOT INDEXED"));
    }
    // NOT INDEXED alone cannot guarantee primary-key order on an index b-tree.
    let keys = db.prepare(&format!("PRAGMA main.index_list(\"{quoted}\")"))?;
    // SAFETY: verify the index name and origin positions first. Each C value
    // is copied or compared before the next step.
    if unsafe { sqlite3_column_count(keys.0) } >= 4 {
        while unsafe { sqlite3_step(keys.0) } == ROW {
            if bytes(&keys, 3, false)? == b"pk" {
                let name =
                    std::str::from_utf8(bytes(&keys, 1, false)?).map_err(|_| "主键名无法读取")?;
                return Ok(format!(
                    "{table} INDEXED BY \"{}\"",
                    name.replace('"', "\"\"")
                ));
            }
        }
    }
    Err("未能确认索引表主键顺序".into())
}

pub(super) fn rowid(db: &Db, columns: &[String], source: &str) -> Option<&'static str> {
    ["rowid", "_rowid_", "oid"].into_iter().find(|alias| {
        !columns.iter().any(|s| s.eq_ignore_ascii_case(alias))
            && db
                .prepare(&format!("SELECT t.{alias} FROM {source} LIMIT 0"))
                .is_ok()
    })
}

impl<'a> Row<'a> {
    pub(super) fn at(
        db: &'a Db,
        table: &'a str,
        source: &str,
        alias: Option<&str>,
        offset: u64,
    ) -> Result<Self> {
        let Some(alias) = alias else {
            return Ok(Self {
                db,
                table,
                rid: None,
                tail: format!(" FROM {source} LIMIT 1 OFFSET {offset}"),
            });
        };
        let stmt = one(
            db,
            &format!("SELECT t.{alias} FROM {source} LIMIT 1 OFFSET {offset}"),
        )?;
        // SAFETY: one() just verified a single result column and a live row.
        let rid = unsafe { sqlite3_column_int64(stmt.0, 0) };
        Ok(Self {
            db,
            table,
            rid: Some(rid),
            tail: format!(" FROM {source} WHERE t.{alias}={rid}"),
        })
    }

    pub(super) fn field(&self, column: &str) -> Result<Field<'a>> {
        let name = format!("t.\"{}\"", column.replace('"', "\"\""));
        let stmt = self.db.prepare(&format!("SELECT {name}{}", self.tail))?;
        // SAFETY: live, locally composed single-column SELECT. No conversions until ROW.
        match unsafe { sqlite3_step(stmt.0) } {
            ROW => return Ok(Field::Inline(stmt)),
            TOO_BIG => (),
            _ => return Err("独立读取字段失败或超时".into()),
        }
        let class = one(self.db, &format!("SELECT typeof({name}){}", self.tail))?;
        let (kind, encoding) = match bytes(&class, 0, false)? {
            b"blob" => ("BLOB", String::new()),
            b"text" => {
                let mode = one(self.db, "PRAGMA main.encoding")?;
                let encoding =
                    std::str::from_utf8(bytes(&mode, 0, false)?).map_err(|_| "编码无效")?;
                ("TEXT", encoding.to_owned())
            }
            _ => return Err("无法增量读取该存储类型".into()),
        };
        let Some(rid) = self.rid else {
            return Ok(Field::Extract(kind));
        };
        let t = CString::new(self.table).map_err(|_| "表名无效")?;
        let c = CString::new(column).map_err(|_| "列名无效")?;
        let mut handle = ptr::null_mut();
        // SAFETY: both names are NUL-terminated. Read-only flag 0, live immutable database
        // and writable out pointer. A handle is used only if open succeeds.
        let rc = unsafe {
            sqlite3_blob_open(
                self.db.0,
                c"main".as_ptr(),
                t.as_ptr(),
                c.as_ptr(),
                rid,
                0,
                &mut handle,
            )
        };
        if rc != 0 || handle.is_null() {
            // Some versions of SQLite disallow blob_open for all columns
            // on a table with generated fields. Explicit derivation re-reads
            // the record layout from the verified working image.
            return Ok(Field::Extract(kind));
        }
        // SAFETY: blob has not been closed and can never be resized on this read-only connection.
        let mut blob = Blob {
            _db: self.db,
            handle,
            size: 0,
            kind,
            encoding,
        };
        blob.size =
            usize::try_from(unsafe { sqlite3_blob_bytes(handle) }).map_err(|_| "字段长度无效")?;
        Ok(Field::Stored(blob))
    }
}

impl Field<'_> {
    pub(super) fn summary(&self) -> Result<(Value, &'static str, Option<usize>)> {
        match self {
            Field::Inline(stmt) => cell(stmt, 0),
            Field::Extract(kind) => Ok((json!(format!("{kind} · 派生查看")), kind, None)),
            Field::Stored(b) => Ok((
                json!(format!("{} · {} B", b.kind, b.size)),
                b.kind,
                Some(b.size),
            )),
        }
    }
    pub(super) fn read(&self, start: usize) -> Result<Value> {
        match self {
            Field::Inline(stmt) => window(stmt, 0, start),
            Field::Extract(kind) => Ok(json!({"type":kind,"requires_extraction":true})),
            Field::Stored(b) => b.read(start),
        }
    }
}

fn decode(raw: &mut Vec<u8>, encoding: &str, more: bool, start: usize) -> Option<String> {
    match encoding {
        "UTF-8" => match std::str::from_utf8(raw) {
            Ok(value) => Some(value.to_owned()),
            Err(e) if more && e.error_len().is_none() && e.valid_up_to() > 0 => {
                raw.truncate(e.valid_up_to());
                std::str::from_utf8(raw).ok().map(str::to_owned)
            }
            _ => None,
        },
        "UTF-16le" | "UTF-16be" if start.is_multiple_of(2) && raw.len().is_multiple_of(2) => {
            let mut words = raw
                .chunks_exact(2)
                .map(|chunk| {
                    let pair = [chunk[0], chunk[1]];
                    if encoding == "UTF-16le" {
                        u16::from_le_bytes(pair)
                    } else {
                        u16::from_be_bytes(pair)
                    }
                })
                .collect::<Vec<_>>();
            if more && words.len() > 1 && matches!(words.last(), Some(0xd800..=0xdbff)) {
                words.pop();
                raw.truncate(words.len() * 2);
            }
            String::from_utf16(&words).ok()
        }
        _ => None,
    }
}

impl Blob<'_> {
    fn read(&self, start: usize) -> Result<Value> {
        let length = self
            .size
            .checked_sub(start)
            .ok_or("字段位置越界")?
            .min(CELL_WINDOW);
        let offset = c_int::try_from(start).map_err(|_| "字段位置越界")?;
        let mut raw = vec![0u8; length];
        // SAFETY: length <= 4096, the vector is fully allocated, and
        // offset + length <= sqlite3_blob_bytes on this immutable open handle.
        if length > 0
            && unsafe {
                sqlite3_blob_read(
                    self.handle,
                    raw.as_mut_ptr().cast(),
                    length as c_int,
                    offset,
                )
            } != 0
        {
            return Err("读取原始字段窗口失败".into());
        }
        let text = decode(&mut raw, &self.encoding, start + length < self.size, start);
        let end = start + raw.len();
        Ok(
            json!({"size":self.size,"start":start,"hex":hex(&raw),"text":text,"type":self.kind,
             "next":(end<self.size).then_some(end),"encoding":(!self.encoding.is_empty()).then_some(&self.encoding)}),
        )
    }
}
