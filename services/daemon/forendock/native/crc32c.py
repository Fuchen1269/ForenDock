"""Castagnoli CRC. ext metadata stores the running state, LevelDB and VHDX finalize it."""
MASK = 0xffffffff


def _crc_entry(n):
    for _ in range(8):
        n = (n>>1) ^ (0x82f63b78 if n&1 else 0)
    return n


CRC = tuple(_crc_entry(n) for n in range(256))


def update(crc,data):
    for x in data:
        crc = CRC[(crc^x)&255]^(crc>>8)
    return crc


def crc32c(data):
    return update(MASK,data)^MASK
