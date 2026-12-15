"""Deterministic dual-channel tones, a frequency change and a quieter stepped sweep."""
from struct import pack


def files():
    # Integer lookup avoids platform-dependent rounding in signal generation.
    sine = (0, 6270, 11585, 15137, 16384, 15137, 11585, 6270,
            0, -6270, -11585, -15137, -16384, -15137, -11585, -6270)
    samples = bytearray()
    for i in range(32000):
        left, right = (2, 1) if i < 16000 else (4, 3)
        step = (i // 1000) % 8
        sweep = sine[(i * (step + 22) // 4) % 16] // 16 if i % 1000 < 840 else 0
        samples += pack("<hh", sine[i*left % 16] + sweep, sine[i*right % 16])
    # A padded odd-length chunk forces seeking to the next RIFF chunk beyond 4 KiB.
    wave = (b"WAVEJUNK" + pack("<I", 4097) + bytes(4098)
            + b"fmt " + pack("<IHHIIHH", 16, 1, 2, 8000, 32000, 4, 16)
            + b"data" + pack("<I", len(samples)) + samples)
    return {"media/bands.wav": b"RIFF" + pack("<I", len(wave)) + wave}
