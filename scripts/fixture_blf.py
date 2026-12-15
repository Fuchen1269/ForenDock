"""Small deterministic local recordings. No interface, driver or hardware is involved."""
from struct import pack
import zlib

MATRIX = b"""VERSION "Synthetic data recorder"
NS_ :
BS_:
BU_: Bench
BO_ 528 Travel: 8 Bench
 SG_ Speed : 0|16@1+ (0.01,0) [0|220] "km/h" Bench
 SG_ Brake : 16|1@1+ (1,0) [0|1] "bool" Bench
 SG_ Steering : 31|16@0- (0.1,0) [-180|180] "deg" Bench
 SG_ Impact : 40|1@1+ (1,0) [0|1] "bool" Bench
"""
NS = 1_000_000_000
TRIGGER = 6 * NS + 123_456_789


def record(ticks, payload=bytes(8), *, unit=2, version=1, kind=1, ident=528, dlc=8, flags=0):
    timestamp = pack("<IHHQ", unit, 0, 0, ticks) + (bytes(8) if version == 2 else b"")
    data = pack("<HBBI8s", 2, flags, dlc, ident, payload) + (bytes(8) if kind == 86 else b"")
    header = 16 + len(timestamp)
    return pack("<4sHHII", b"LOBJ", header, version, header + len(data), kind) + timestamp + data


def container(records, method=0):
    data = zlib.compress(records, level=6) if method == 2 else records
    length = 32 + len(data)
    return (pack("<4sHHIIH6xI4x", b"LOBJ", 16, 1, length, 10, method, len(records))
            + data + bytes(length % 4))


def recording(content, objects=1, expanded=0):
    start = (2024, 1, 1, 1, 8, 0, 0, 0)
    end = (2024, 1, 1, 1, 8, 0, 12, 0)
    header = pack("<4sI8BQQII8H8H", b"LOGG", 144, 5, 0, 1, 0, 2, 6, 8, 1,
                  144 + len(content), 144 + (expanded or len(content)), objects, 0, *start, *end)
    return header.ljust(144, b"\0") + content


def sample():
    rows = [record(0, pack("<H", 7400), unit=1)]
    for t, speed in enumerate((72, 68, 61, 46, 24, 5, 0, 0, 0, 0, 0), 1):
        data = pack("<HB", speed * 100, int(t >= 3)) + pack(">h", (t-6)*15)
        data += bytes([int(t == 6), 0, 0])
        rows.append(record(TRIGGER + (t-6)*NS, data, version=2 if t == 4 else 1,
                           kind=86 if t == 6 else 1))
    rows.append(record(TRIGGER + 5*NS + 1))
    raw = b"".join(rows)
    split = 4 * 48 + 14  # Split a v2 object header between plain and zlib containers.
    body = container(raw[:split]) + container(raw[split:], 2)
    return recording(body, len(rows), len(raw) + 64)


def files():
    return {"vehicle/zvector/trace.blf": sample(), "vehicle/zvector/trace.dbc": MATRIX}
