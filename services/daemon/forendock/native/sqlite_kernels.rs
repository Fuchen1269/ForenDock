//! Stateless SQLite kernels. Callers own all storage, including error and overflow paths.
use std::mem::{MaybeUninit, align_of, size_of};
use std::ops::Range;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::slice;

const MAX_FFI_BYTES: usize = 64 * 1024 * 1024;
const MAX_PAGE: usize = 65536;
const MAX_PAYLOAD: usize = 1024 * 1024;
const MAX_COLUMNS: usize = 32767;
const ERR_POINTER: i32 = -1;
const ERR_INVALID_LEN: i32 = -2;
const ERR_OVERFLOW: i32 = -3;
const ERR_INVALID_ARG: i32 = -4;
const ERR_PANIC: i32 = -127;
type Status = Result<(), i32>;

#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct FrameMeta {
    pgno: u32,
    db_size_after: u32,
    status: u32,
    s0: u32,
    s1: u32,
}
const _: () = assert!(size_of::<FrameMeta>() == 20);
const _: () = assert!(align_of::<FrameMeta>() == 4);

#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct TextRange {
    start: u32,
    end: u32,
}
const _: () = assert!(size_of::<TextRange>() == 8);
const _: () = assert!(align_of::<TextRange>() == 4);

fn finish(result: std::thread::Result<Status>) -> i32 {
    match result {
        Ok(Ok(())) => 0,
        Ok(Err(code)) => code,
        Err(_) => ERR_PANIC,
    }
}

// Numeric checks do not establish provenance: the caller must own each full allocation.
fn span<T>(ptr: *const T, n: usize) -> Result<Range<usize>, i32> {
    if ptr.is_null() || !ptr.is_aligned() {
        return Err(ERR_POINTER);
    }
    let bytes = n.checked_mul(size_of::<T>()).ok_or(ERR_INVALID_LEN)?;
    if bytes > MAX_FFI_BYTES || bytes > isize::MAX as usize {
        return Err(ERR_INVALID_LEN);
    }
    let start = ptr.addr();
    Ok(start..start.checked_add(bytes).ok_or(ERR_POINTER)?)
}

fn separate(spans: &[Range<usize>]) -> Status {
    for (i, a) in spans.iter().enumerate() {
        for b in spans.iter().take(i) {
            if a.start == b.start || (a.start < b.end && b.start < a.end) {
                return Err(ERR_POINTER);
            }
        }
    }
    Ok(())
}

// Write only whole entries. For a short array, report the required count without
// ever indexing outside it. No references to uninitialized T are constructed.
unsafe fn collect<T: Copy>(
    ptr: *const u8,
    len: usize,
    out: *mut T,
    cap: usize,
    out_len: *mut usize,
    scan: impl FnOnce(&[u8], &mut dyn FnMut(T)) -> Status,
) -> Status {
    separate(&[span(ptr, len)?, span(out, cap)?, span(out_len, 1)?])?;
    // SAFETY: all three buffers were checked above for alignment, extent and
    // disjointness. The caller guarantees their validity until the call returns.
    let (data, entries) = unsafe {
        (
            slice::from_raw_parts(ptr, len),
            slice::from_raw_parts_mut(out.cast::<MaybeUninit<T>>(), cap),
        )
    };
    let mut count = 0usize;
    scan(data, &mut |entry| {
        if let Some(slot) = entries.get_mut(count) {
            slot.write(entry);
        }
        // Each item consumes at least one input byte, bounded by MAX_FFI_BYTES.
        count += 1;
    })?;
    // SAFETY: out_len is a checked, disjoint caller-owned usize.
    unsafe { out_len.write(count) };
    if count > cap {
        Err(ERR_OVERFLOW)
    } else {
        Ok(())
    }
}

fn word(bytes: &[u8], big: bool) -> Result<u32, i32> {
    let array = bytes.try_into().map_err(|_| ERR_INVALID_LEN)?;
    Ok(if big {
        u32::from_be_bytes(array)
    } else {
        u32::from_le_bytes(array)
    })
}

fn checksum(bytes: &[u8], big: bool, (mut a, mut b): (u32, u32)) -> Result<(u32, u32), i32> {
    if bytes.len() % 8 != 0 {
        return Err(ERR_INVALID_LEN);
    }
    for pair in bytes.chunks_exact(8) {
        let x = word(pair.get(..4).ok_or(ERR_INVALID_LEN)?, big)?;
        let y = word(pair.get(4..).ok_or(ERR_INVALID_LEN)?, big)?;
        a = a.wrapping_add(x).wrapping_add(b);
        b = b.wrapping_add(y).wrapping_add(a);
    }
    Ok((a, b))
}

/// # Safety
/// Supply a readable buffer and two distinct writable u32s for the entire call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn fd_wal_checksum(
    data: *const u8,
    len: usize,
    big_endian: u32,
    s0_in: u32,
    s1_in: u32,
    out_s0: *mut u32,
    out_s1: *mut u32,
) -> i32 {
    finish(catch_unwind(AssertUnwindSafe(|| {
        separate(&[span(data, len)?, span(out_s0, 1)?, span(out_s1, 1)?])?;
        if big_endian > 1 {
            return Err(ERR_INVALID_ARG);
        }
        // SAFETY: checked spans above, with caller-guaranteed lifetime and initialization.
        let input = unsafe { slice::from_raw_parts(data, len) };
        let (a, b) = checksum(input, big_endian == 1, (s0_in, s1_in))?;
        // SAFETY: checked distinct writable out parameters.
        unsafe {
            out_s0.write(a);
            out_s1.write(b);
        }
        Ok(())
    })))
}

fn scan_wal(
    data: &[u8],
    page_size: u32,
    big: u32,
    salts: (u32, u32),
    mut state: (u32, u32),
    emit: &mut dyn FnMut(FrameMeta),
) -> Status {
    if !(512..=65536).contains(&page_size) || !page_size.is_power_of_two() || big > 1 {
        return Err(ERR_INVALID_ARG);
    }
    let stride = (page_size as usize)
        .checked_add(24)
        .ok_or(ERR_INVALID_LEN)?;
    if data.len() % stride != 0 {
        return Err(ERR_INVALID_LEN);
    }
    let mut status = 0;
    for frame in data.chunks_exact(stride) {
        let field = |range| word(frame.get(range).ok_or(ERR_INVALID_LEN)?, true);
        let pgno = field(0..4)?;
        let db_size_after = field(4..8)?;
        if status == 0 {
            if (field(8..12)?, field(12..16)?) != salts {
                status = 1;
            } else {
                state = checksum(frame.get(..8).ok_or(ERR_INVALID_LEN)?, big == 1, state)?;
                state = checksum(frame.get(24..).ok_or(ERR_INVALID_LEN)?, big == 1, state)?;
                if state != (field(16..20)?, field(20..24)?) {
                    status = 2;
                } else if pgno == 0 || pgno == u32::MAX {
                    status = 3;
                }
            }
        }
        emit(FrameMeta {
            pgno,
            db_size_after,
            status,
            s0: state.0,
            s1: state.1,
        });
    }
    Ok(())
}

/// # Safety
/// Input, cap FrameMeta slots and one writable usize must be live and disjoint.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn fd_wal_scan_batch(
    data: *const u8,
    len: usize,
    page_size: u32,
    big_endian: u32,
    salt1: u32,
    salt2: u32,
    s0: u32,
    s1: u32,
    out: *mut FrameMeta,
    out_cap: usize,
    out_len: *mut usize,
) -> i32 {
    finish(catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: collect checks the buffer layout before borrowing caller-owned storage.
        unsafe {
            collect(data, len, out, out_cap, out_len, |buf, emit| {
                scan_wal(buf, page_size, big_endian, (salt1, salt2), (s0, s1), emit)
            })
        }
    })))
}

// Match Python's decode error boundaries. Non-ASCII printability can change
// between Unicode versions: keep a superset, then let the host refine it.
fn text_units(data: &[u8], encoding: u32, mut visit: impl FnMut(Option<char>, usize)) {
    if encoding == 1 {
        for chunk in data.utf8_chunks() {
            for c in chunk.valid().chars() {
                visit(Some(c), c.len_utf8());
            }
            if !chunk.invalid().is_empty() {
                visit(None, chunk.invalid().len());
            }
        }
    } else {
        let units = data.chunks_exact(2).filter_map(|pair| {
            let bytes = pair.try_into().ok()?;
            Some(if encoding == 2 {
                u16::from_le_bytes(bytes)
            } else {
                u16::from_be_bytes(bytes)
            })
        });
        for unit in char::decode_utf16(units) {
            match unit {
                Ok(c) => visit(Some(c), c.len_utf16() * 2),
                Err(_) => visit(None, 2),
            }
        }
    }
}

fn printable(c: char) -> bool {
    !c.is_control() || matches!(c, '\t' | '\r' | '\n')
}

fn runs(data: &[u8], encoding: u32, shift: u32, emit: &mut dyn FnMut(TextRange)) -> Status {
    if data.len() > MAX_PAGE
        || !(1..=3).contains(&encoding)
        || shift > 1
        || (encoding == 1 && shift != 0)
    {
        return Err(ERR_INVALID_ARG);
    }
    let mut pos = shift as usize;
    let mut start = pos;
    let mut count = 0;
    let mut flush = |a: usize, b: usize, n: usize| {
        if n >= 4 {
            emit(TextRange {
                start: a as u32,
                end: b as u32,
            });
        }
    };
    if let Some(bytes) = data.get(pos..) {
        text_units(bytes, encoding, |c, width| {
            // utf8_chunks and decode_utf16 consume at most MAX_PAGE bytes.
            if c.is_some_and(printable) {
                count += 1;
                pos += width;
            } else {
                flush(start, pos, count);
                pos += width;
                start = pos;
                count = 0;
            }
        });
    }
    flush(start, pos, count);
    Ok(())
}

/// # Safety
/// Input, cap TextRange slots and one writable usize must be live and disjoint.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn fd_sqlite_printable_runs(
    data: *const u8,
    len: usize,
    encoding_id: u32,
    shift: u32,
    out: *mut TextRange,
    out_cap: usize,
    out_len: *mut usize,
) -> i32 {
    finish(catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: collect validates extents before borrowing the caller's allocations.
        unsafe {
            collect(data, len, out, out_cap, out_len, |buf, emit| {
                runs(buf, encoding_id, shift, emit)
            })
        }
    })))
}

fn number(bytes: &[u8], pos: &mut usize) -> Option<u64> {
    let mut value = 0u64;
    for i in 0..9 {
        let byte = *bytes.get(*pos)?;
        *pos = pos.checked_add(1)?;
        // Eight groups of seven bits leave a full byte for the ninth group.
        if i == 8 {
            value = (value << 8) | u64::from(byte);
        } else {
            value = (value << 7) | u64::from(byte & 127);
        }
        if byte < 128 || i == 8 {
            return (i == 0 || value >= (1u64 << (7 * i))).then_some(value);
        }
    }
    None
}

fn field_length(code: u64) -> Option<usize> {
    match code {
        0 | 8 | 9 => Some(0),
        1..=4 => Some(code as usize),
        5 => Some(6),
        6 | 7 => Some(8),
        10 | 11 => None,
        _ => usize::try_from((code - 12) / 2).ok(),
    }
}

// More permissive than str.strip/isprintable for unknown Unicode properties.
// All text columns must decode, but only one has to meet the readability test.
fn readable(data: &[u8], encoding: u32) -> Option<bool> {
    if encoding != 1 && data.len() % 2 != 0 {
        return None;
    }
    let mut valid = true;
    let mut visible = true;
    let mut length = 0;
    let mut trimmed = 0;
    text_units(data, encoding, |unit, _| {
        if let Some(c) = unit {
            visible &= printable(c);
            if !matches!(c, ' ' | '\r' | '\n' | '\t') {
                length += 1;
                trimmed = length;
            } else if length > 0 {
                length += 1;
            }
        } else {
            valid = false;
        }
    });
    valid.then_some(visible && trimmed >= 3)
}

// Mirror the three _Budget.carve debits even for a rejected position.
// Never use a candidate until Python's _cell has reconstructed it exactly.
fn probe(page: &[u8], mut pos: usize, usable: usize, encoding: u32, cost: &mut u32) -> Option<()> {
    if *page.get(pos)? < 2 {
        return None;
    }
    *cost = 8;
    let size = usize::try_from(number(page, &mut pos)?).ok()?;
    number(page, &mut pos)?; // rowid (including negative i64 encoded as nine bytes)
    // _local's spill branch returns at most usable - 35, strictly less than
    // size. Thus this condition is exactly _local(size, usable) == size.
    if !(2..=MAX_PAYLOAD).contains(&size) || size > usable.checked_sub(35)? {
        return None;
    }
    let payload = page.get(pos..pos.checked_add(size)?)?;
    let mut field = 0;
    let base = usize::try_from(number(payload, &mut field)?).ok()?;
    if !(2..=size.min(MAX_COLUMNS * 9 + 2)).contains(&base) || field >= base {
        return None;
    }
    *cost = cost.checked_add(base as u32)?;
    let header = payload.get(..base)?;
    let first = field;
    let mut body = base;
    let mut columns = 0;
    while field < base {
        if columns >= MAX_COLUMNS {
            return None;
        }
        let code = number(header, &mut field)?;
        columns += 1;
        body = body.checked_add(field_length(code)?)?;
        if body > size {
            return None;
        }
    }
    if body != size {
        return None;
    }
    *cost = cost.checked_add((size - base) as u32)?;
    // Decode only after charging the full payload. Re-read the header to
    // avoid allocating per-column state, even on a maliciously wide record.
    field = first;
    body = base;
    let mut has_text = false;
    while field < base {
        let code = number(header, &mut field)?;
        let end = body.checked_add(field_length(code)?)?;
        if code >= 13 && code % 2 == 1 {
            has_text |= readable(payload.get(body..end)?, encoding)?;
        }
        body = end;
    }
    has_text.then_some(())
}

const ERR_WORK_LIMIT: i32 = -5;
const MAX_PROBE_WORK: u32 = 4 * 1024 * 1024;

/// # Safety
/// Supply a readable page and disjoint writable arrays of cost_cap u32s, out_cap
/// u16s and one usize. costs[i] is the cumulative speculative charge for [a,a+i).
/// A short offsets array still receives the required count via out_len.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn fd_sqlite_probe_freeblock(
    data: *const u8,
    len: usize,
    a: u32,
    b: u32,
    usable: u32,
    encoding_id: u32,
    costs: *mut u32,
    cost_cap: usize,
    out_offsets: *mut u16,
    out_cap: usize,
    out_len: *mut usize,
) -> i32 {
    finish(catch_unwind(AssertUnwindSafe(|| {
        separate(&[
            span(data, len)?,
            span(costs, cost_cap)?,
            span(out_offsets, out_cap)?,
            span(out_len, 1)?,
        ])?;
        let (a, b, usable) = (a as usize, b as usize, usable as usize);
        if len > MAX_PAGE
            || !(480..=len).contains(&usable)
            || a > b
            || b > usable
            || !(1..=3).contains(&encoding_id)
        {
            return Err(ERR_INVALID_ARG);
        }
        let needed = b - a + 1;
        if cost_cap < needed {
            // SAFETY: out_len was validated above. The charge array length is
            // determined by the input interval, independent of the hit count.
            unsafe {
                out_len.write(0);
            }
            return Err(ERR_OVERFLOW);
        }
        // SAFETY: validated size, alignment and pairwise disjointness before any borrow.
        let charges =
            unsafe { slice::from_raw_parts_mut(costs.cast::<MaybeUninit<u32>>(), needed) };
        let mut total = 0u32;
        let scan = |page: &[u8], emit: &mut dyn FnMut(u16)| {
            let page = page.get(..b).ok_or(ERR_INVALID_ARG)?;
            let mut slots = charges.iter_mut();
            slots.next().ok_or(ERR_OVERFLOW)?.write(0);
            for (pos, slot) in (a..b).zip(slots) {
                if b - pos >= 4 {
                    let mut cost = 0;
                    if probe(page, pos, usable, encoding_id, &mut cost).is_some() {
                        emit(pos as u16);
                    }
                    total = total.checked_add(cost).ok_or(ERR_WORK_LIMIT)?;
                    if total > MAX_PROBE_WORK {
                        return Err(ERR_WORK_LIMIT);
                    }
                }
                slot.write(total);
            }
            Ok(())
        };
        // SAFETY: all four spans checked above, collect rechecks its three spans.
        unsafe { collect(data, len, out_offsets, out_cap, out_len, scan) }
    })))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checksum_vectors_and_continuation() {
        let data: Vec<u8> = (0..16).collect();
        for (big, expected) in [
            (true, (0x0c101418, 0x1c232a31)),
            (false, (0x1814100c, 0x312a231c)),
        ] {
            assert_eq!(checksum(&data, big, (0, 0)), Ok(expected));
            let result = data
                .chunks_exact(8)
                .try_fold((0, 0), |s, part| checksum(part, big, s));
            assert_eq!(result, Ok(expected));
        }
        assert_eq!(checksum(&[0; 7], false, (0, 0)), Err(ERR_INVALID_LEN));
        assert_eq!(checksum(&[0xff; 8], true, (1, 2)), Ok((2, 3)));
    }

    #[test]
    fn first_error_is_sticky_and_headers_survive() {
        for (pgno, salt, expected) in [(0_u32, 0_u32, 3), (5, 0, 2), (5, 1, 1)] {
            let mut bytes = Vec::new();
            for n in [pgno, 0, salt, 0, 0, 0] {
                bytes.extend(n.to_be_bytes());
            }
            bytes.extend([0; 512]);
            for n in [42_u32, 51, 1, 0, 0, 0] {
                bytes.extend(n.to_be_bytes());
            }
            bytes.extend([0; 512]);
            let mut rows = Vec::new();
            assert_eq!(
                scan_wal(&bytes, 512, 0, (0, 0), (0, 0), &mut |m| rows.push(m)),
                Ok(())
            );
            assert_eq!(
                rows.iter()
                    .map(|m| (m.pgno, m.db_size_after, m.status))
                    .collect::<Vec<_>>(),
                [(pgno, 0, expected), (42, 51, expected)]
            );
        }
    }

    #[test]
    fn canonical_numbers_and_payload_charges() {
        assert_eq!(number(&[0xff; 9], &mut 0), Some(u64::MAX));
        assert_eq!(number(&[0x80; 9], &mut 0), None);
        assert_eq!(number(&[0x81, 0], &mut 0), Some(128));
        assert_eq!(number(&[0x81], &mut 0), None);
        for (data, valid, charge) in [
            (&b"\x05\x01\x02\x13abc"[..], true, 13),
            (b"\x05\x80\x01\x02\x13abc", false, 8),
            (b"\x05\x01\x02\x0aabc", false, 10),
            (b"\x05\x01\x02\x0babc", false, 10),
            (b"\x05\x01\x02\x15abc", false, 10),
            (b"\x05\x01\x02\x13ab\xff", false, 13),
            (b"\x05\x01\x02\x13ab ", false, 13),
            (b"\x05\x01\x02\x12abc", false, 13),
            (b"\x05\x01\x02\x13ab", false, 8),
        ] {
            let mut cost = 0;
            assert_eq!(probe(data, 0, 512, 1, &mut cost).is_some(), valid);
            assert_eq!(cost, charge);
        }
    }

    #[test]
    fn shifted_utf16_and_malformed_text() {
        let mut data = vec![0];
        for unit in "A💬中文"
            .encode_utf16()
            .chain([0xd800])
            .chain("tail".encode_utf16())
        {
            data.extend(unit.to_be_bytes());
        }
        let mut result = Vec::new();
        assert_eq!(
            runs(&data, 3, 1, &mut |r| result.push((r.start, r.end))),
            Ok(())
        );
        assert_eq!(result, [(1, 11), (13, 21)]);
        assert_eq!(readable(&[0, 0xd8], 2), None);
        assert_eq!(readable(&[0], 3), None);
    }

    #[test]
    fn pointer_guards_and_short_output() {
        let input = b"abcd\0more";
        let mut output = [TextRange::default(); 2];
        let mut count = 0;
        // SAFETY: the live arrays are distinct. Null and aliased arguments must
        // be rejected by the numeric guards without dereferencing anything.
        unsafe {
            assert_eq!(
                fd_sqlite_printable_runs(
                    input.as_ptr(),
                    input.len(),
                    1,
                    0,
                    output.as_mut_ptr(),
                    1,
                    &mut count
                ),
                ERR_OVERFLOW
            );
            assert_eq!(
                fd_sqlite_printable_runs(
                    std::ptr::null(),
                    0,
                    1,
                    0,
                    output.as_mut_ptr(),
                    1,
                    &mut count
                ),
                ERR_POINTER
            );
            let mut seed = 0;
            let ptr = std::ptr::addr_of_mut!(seed);
            assert_eq!(
                fd_wal_checksum(input.as_ptr(), 8, 0, 0, 0, ptr, ptr),
                ERR_POINTER
            );
        }
        assert_eq!(count, 2);
        assert_eq!(
            output,
            [TextRange { start: 0, end: 4 }, TextRange::default()]
        );
    }
}
