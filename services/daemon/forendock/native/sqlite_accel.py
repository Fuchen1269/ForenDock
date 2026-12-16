"""Optional std-only SQLite kernels. All allocations and file access stay with Python."""
from __future__ import annotations

import ctypes as ct
import os
import struct
import sys
from pathlib import Path

BATCH_FRAMES = 128
MAX_PAGE = 65536
MAX_FFI_BYTES = 64 * 1024 * 1024
ERR_WORK_LIMIT = -5
_ENCODINGS = {"utf8": 1, "utf-8": 1, "utf-16le": 2, "utf-16be": 3}
_Byte, _Offset, _Word, _Size = ct.c_ubyte, ct.c_uint16, ct.c_uint32, ct.c_size_t
_Bytes, _Words, _Count = ct.POINTER(_Byte), ct.POINTER(_Word), ct.POINTER(_Size)


class FrameMeta(ct.Structure):
    _fields_ = [(name, _Word) for name in ("pgno", "db_size_after", "status", "s0", "s1")]


class TextRange(ct.Structure):
    _fields_ = [("start", _Word), ("end", _Word)]


def _bind(lib):
    if (ct.sizeof(FrameMeta), ct.alignment(FrameMeta), ct.sizeof(TextRange), ct.alignment(TextRange)) != (20, 4, 8, 4):
        raise ValueError("SQLite ABI layout mismatch")
    signatures = {
        "fd_wal_checksum": [_Bytes, _Size, _Word, _Word, _Word, _Words, _Words],
        "fd_wal_scan_batch": [_Bytes, _Size, _Word, _Word, _Word, _Word, _Word, _Word,
                              ct.POINTER(FrameMeta), _Size, _Count],
        "fd_sqlite_probe_freeblock": [_Bytes, _Size, _Word, _Word, _Word, _Word, _Words, _Size,
                                      ct.POINTER(_Offset), _Size, _Count],
        "fd_sqlite_printable_runs": [_Bytes, _Size, _Word, _Word, ct.POINTER(TextRange), _Size, _Count],
    }
    for name, args in signatures.items():
        fn = getattr(lib, name)
        fn.argtypes = args
        fn.restype = ct.c_int32


def _pin(source, limit):
    # A bounded copy also isolates mutable exporters while CDLL releases the GIL.
    view = memoryview(source)
    if view.ndim != 1 or view.itemsize != 1 or not view.c_contiguous or view.nbytes > limit:
        raise ValueError("invalid SQLite byte buffer")
    return (_Byte * view.nbytes).from_buffer_copy(view)


def _words(*args):
    if not all(isinstance(x, int) and 0 <= x <= 0xffffffff for x in args):
        raise ValueError("SQLite parameter outside u32")


def _check(code):
    if code:
        raise ValueError(f"SQLite kernel returned {code}")


def _checksum(lib, data, big, s0, s1):
    _words(big, s0, s1)
    buf = _pin(data, MAX_FFI_BYTES)
    a, b = _Word(), _Word()
    _check(lib.fd_wal_checksum(buf, len(buf), big, s0, s1, ct.byref(a), ct.byref(b)))
    return a.value, b.value


def _batch(lib, data, width, big, salt1, salt2, s0, s1):
    _words(width, big, salt1, salt2, s0, s1)
    if not 512 <= width <= MAX_PAGE or width & (width - 1):
        raise ValueError("invalid WAL page size")
    stride = width + 24
    buf = _pin(data, BATCH_FRAMES * stride)
    frames, tail = divmod(len(buf), stride)
    if tail:
        raise ValueError("incomplete WAL frame")
    out, count = (FrameMeta * frames)(), _Size()
    _check(lib.fd_wal_scan_batch(buf, len(buf), width, big, salt1, salt2, s0, s1, out, frames, ct.byref(count)))
    if count.value != frames or any(meta.status > 3 for meta in out):
        raise ValueError("invalid WAL batch result")
    return out


def _probe(lib, page, a, b, usable, codec):
    _words(a, b, usable)
    if isinstance(page, ct.Array) and page._type_ is _Byte:
        buf = page  # private copy shared by all freeblocks on this page
    else:
        buf = _pin(page, MAX_PAGE)
    if not (0 <= a <= b <= usable <= len(buf) <= MAX_PAGE and usable >= 480):
        raise ValueError("invalid SQLite freeblock range")
    span = b - a
    costs = (_Word * (span + 1))()
    out, count = (_Offset * span)(), _Size()
    code = lib.fd_sqlite_probe_freeblock(buf, len(buf), a, b, usable, _ENCODINGS[codec],
                                         costs, len(costs), out, span, ct.byref(count))
    if code == ERR_WORK_LIMIT:
        return None  # overlapping speculative records, use the original budgeted walk
    _check(code)
    if count.value > span:
        raise ValueError("invalid SQLite offset count")
    offsets = out[:count.value]
    prev = a - 1
    for pos in offsets:
        if not prev < pos <= b - 4:
            raise ValueError("invalid SQLite record offset")
        prev = pos
    return offsets, costs


def _runs(lib, data, codec, shift):
    _words(shift)
    encoding = _ENCODINGS[codec]
    buf = _pin(data, MAX_PAGE)
    # Each emitted run contains at least four scalar values.
    cap = len(buf) // (4 if encoding == 1 else 8)
    out, count = (TextRange * cap)(), _Size()
    _check(lib.fd_sqlite_printable_runs(buf, len(buf), encoding, shift, out, cap, ct.byref(count)))
    if count.value > cap:
        raise ValueError("invalid SQLite text count")
    ranges = []
    prev = shift
    for i in range(count.value):
        start, end = out[i].start, out[i].end
        if not prev <= start < end <= len(buf) or encoding != 1 and ((start - shift) | (end - shift)) & 1:
            raise ValueError("invalid SQLite text offset")
        ranges.append((start, end))
        prev = end
    return ranges


def _selftest(lib):
    # Independent arithmetic and fixed seeds. Exercise both word orders and a
    # salt change following a valid continuation, then another untrusted header.
    for big in (False, True):
        state = (0xfedcba98, 0x12345678)
        block = bytearray()
        expected = []
        for pgno in (2, 3, 4, 5):
            header = struct.pack(">II", pgno, pgno + 1)
            page = bytes(range(256)) * 2
            if pgno < 4:
                a, b = state
                for x, y in struct.iter_unpack(">II" if big else "<II", header + page):
                    a = (a + x + b) & 0xffffffff
                    b = (b + y + a) & 0xffffffff
                if _checksum(lib, header + page, big, *state) != (a, b):
                    raise ValueError("WAL checksum self-test")
                state = a, b
            expected.append((pgno, pgno + 1, int(pgno >= 4), *state))
            block.extend(header + struct.pack(">4I", 7, 99 if pgno == 4 else 8, *state) + page)
        result = _batch(lib, block, 512, big, 7, 8, 0xfedcba98, 0x12345678)
        if [(r.pgno, r.db_size_after, r.status, r.s0, r.s1) for r in result] != expected:
            raise ValueError("WAL frame self-test")

    for rowid, valid in ((b"\xff" * 9, True), (b"\x80\x01", False), (b"\x80" * 9, False)):
        cell = b"\x05" + rowid + b"\x02\x13abc"
        hits, costs = _probe(lib, bytes(9) + cell + bytes(512 - 9 - len(cell)), 9, 9 + len(cell), 512, "utf-8")
        if (9 in hits) != valid or costs[1] != (13 if valid else 8):
            raise ValueError("SQLite record/varint self-test")
    for codec in ("utf-8", "utf-16le", "utf-16be"):
        text = "中文💬A".encode(codec)
        padding = "\0".encode(codec)
        if _runs(lib, padding + text, codec, 0) != [(len(padding), len(padding) + len(text))]:
            raise ValueError("SQLite text self-test")


def _load():
    name = {"win32": "fd_sqlite_kernels.dll", "darwin": "libfd_sqlite_kernels.dylib"}.get(
        sys.platform, "libfd_sqlite_kernels.so")
    path = Path(__file__).resolve().parent / "target" / name
    try:
        if not path.is_file() or path.resolve() != path:
            return None
        lib = ct.CDLL(str(path))
        _bind(lib)
        _selftest(lib)
        return lib
    except Exception:
        # Optional library. Never publish a handle that failed even one vector.
        return None


_LIB = _load()
AVAILABLE = _LIB is not None


def _mode(backend):
    mode = os.environ.get("FDOCK_SQLITE_BACKEND", "auto") if backend is None else backend
    if mode not in ("auto", "python", "rust"):
        raise ValueError("backend must be auto, python or rust")
    if mode == "rust" and not AVAILABLE:
        raise RuntimeError("SQLite Rust kernels unavailable or failed self-test")
    return mode if AVAILABLE else "python"


def enabled(backend=None):
    return _mode(backend) != "python"


def _invoke(backend, kernel, *args):
    mode = _mode(backend)
    if mode == "python":
        return None
    try:
        return kernel(_LIB, *args)
    except (ct.ArgumentError, BufferError, LookupError, TypeError, ValueError, OverflowError, OSError) as exc:
        if mode == "rust":
            raise RuntimeError("SQLite Rust kernel failed") from exc
        return None


def wal_checksum(data, big_endian, s0=0, s1=0, *, backend=None):
    return _invoke(backend, _checksum, data, big_endian, s0, s1)


def wal_scan_batch(data, page_size, big_endian, salt1, salt2, s0, s1, *, backend=None):
    return _invoke(backend, _batch, data, page_size, big_endian, salt1, salt2, s0, s1)


def pin_page(page):
    """Return one caller-owned byte copy for all probes on a live leaf."""
    return _pin(page, MAX_PAGE)


def probe_freeblock(page, a, b, usable, encoding, *, backend=None):
    return _invoke(backend, _probe, page, a, b, usable, encoding)


def printable_runs(raw, codec, shift, *, backend=None):
    return _invoke(backend, _runs, raw, codec, shift)
