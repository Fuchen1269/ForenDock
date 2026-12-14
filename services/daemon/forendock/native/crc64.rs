//! CRC-64/ECMA-182. Input stays in a borrowed buffer in the daemon process.
const POLY: u64 = 0x42f0_e1eb_a9ea_3693;

const fn tables() -> [[u64; 256]; 8] {
    let mut t = [[0; 256]; 8];
    let mut i = 0;
    while i < 256 {
        let mut v = (i as u64) << 56;
        let mut j = 0;
        while j < 8 {
            v = (v << 1) ^ if v >> 63 == 1 { POLY } else { 0 };
            j += 1;
        }
        t[0][i] = v;
        i += 1;
    }
    let mut j = 1;
    while j < 8 {
        let mut i = 0;
        while i < 256 {
            let v = t[j - 1][i];
            t[j][i] = (v << 8) ^ t[0][(v >> 56) as usize];
            i += 1;
        }
        j += 1;
    }
    t
}

static TABLES: [[u64; 256]; 8] = tables();

fn update(mut state: u64, bytes: &[u8]) -> u64 {
    let mut chunks = bytes.chunks_exact(8);
    for part in &mut chunks {
        let data = (u64::from_be_bytes(part.try_into().unwrap()) ^ state).to_be_bytes();
        state = TABLES[7][data[0] as usize]
            ^ TABLES[6][data[1] as usize]
            ^ TABLES[5][data[2] as usize]
            ^ TABLES[4][data[3] as usize]
            ^ TABLES[3][data[4] as usize]
            ^ TABLES[2][data[5] as usize]
            ^ TABLES[1][data[6] as usize]
            ^ TABLES[0][data[7] as usize];
    }
    for &byte in chunks.remainder() {
        state = (state << 8) ^ TABLES[0][((state >> 56) as u8 ^ byte) as usize];
    }
    state
}

/// # Safety
/// For nonzero length the caller must supply a valid, immutable byte array of that size
/// for this call. The array is neither retained nor freed.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn fd_crc64(seed: u64, data: *const u8, len: usize) -> u64 {
    if len == 0 || data.is_null() {
        return seed;
    }
    // SAFETY: the Python bridge holds a strong reference to the bytes object until return.
    update(seed, unsafe { std::slice::from_raw_parts(data, len) })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ecma_and_embedded_nuls() {
        assert_eq!(update(0, b"123456789"), 0x6c40_df5f_0b49_7347);
        assert_eq!(update(99, b""), 99);
        let bytes: Vec<_> = (0..=255u8).cycle().take(1031).collect();
        let reference = bytes.iter().fold(0, |s, b| update(s, &[*b]));
        assert_eq!(update(0, &bytes), reference);
        for mid in 0..bytes.len() {
            assert_eq!(update(update(0, &bytes[..mid]), &bytes[mid..]), reference);
        }
    }
}
