"""Small, standalone known-input educational transforms. No file or credential-store access.

This code is not constant time and must not be used to protect new data.
"""
from ..protocol import Fault


def xtime(x):
    return (x << 1) ^ (0x11b if x & 128 else 0)


def mul(x, y):
    z = 0
    while y:
        if y & 1:
            z ^= x
        x, y = xtime(x), y >> 1
    return z


def sbox(x):
    # Multiplicative inverse in GF(2^8), followed by the AES affine transform.
    inv, power = 1, x
    for _ in range(7):
        power = mul(power, power)
        inv = mul(inv, power)
    y = inv ^ 0x63
    for shift in range(1, 5):
        y ^= (inv << shift | inv >> (8-shift)) & 255
    return y


S = bytes(sbox(x) for x in range(256))
INV = bytes(S.index(i) for i in range(256))


def aes_schedule(key):
    if len(key) not in (16, 24, 32):
        raise Fault("AES 测试向量需要 16、24 或 32 字节输入密钥")
    out = bytearray(key)
    rcon = 1
    rounds = len(key)//4 + 6
    while len(out) < (rounds+1)*16:
        word = out[-4:]
        if len(out) % len(key) == 0:
            word = (word[1:] + word[:1]).translate(S)
            word[0] ^= rcon
            rcon = xtime(rcon)
        elif len(key) == 32 and len(out) % len(key) == 16:
            word = word.translate(S)
        for value in word:
            out.append(out[-len(key)] ^ value)
    return [out[i:i+16] for i in range(0, len(out), 16)]


def xor(a, b):
    return bytes(x ^ y for x, y in zip(a, b, strict=True))


def aes_inverse(block, keys):
    state = xor(block, keys[-1])
    for i in range(len(keys)-2, -1, -1):
        state = bytes(INV[state[(j - (j % 4)*4) % 16]] for j in range(16))
        state = xor(state, keys[i])
        if i:
            out = bytearray()
            for start in range(0, 16, 4):
                col = state[start:start+4]
                for j in range(4):
                    a, b, c, d = col[j:] + col[:j]
                    out.append(mul(a, 14) ^ mul(b, 11) ^ mul(c, 13) ^ mul(d, 9))
            state = bytes(out)
    return state


def rc4(data, key):
    state = list(range(256))
    j = 0
    for i in range(256):
        j = (j + state[i] + key[i % len(key)]) % 256
        state[i], state[j] = state[j], state[i]
    i = j = 0
    out = bytearray()
    for value in data:
        i = (i+1) % 256
        j = (j+state[i]) % 256
        state[i], state[j] = state[j], state[i]
        out.append(value ^ state[(state[i]+state[j]) % 256])
    return bytes(out)


# DES bit positions are one-based, numbered from the most significant bit.
PC1 = (57,49,41,33,25,17,9,1,58,50,42,34,26,18,10,2,59,51,43,35,27,19,11,3,60,52,44,36,
       63,55,47,39,31,23,15,7,62,54,46,38,30,22,14,6,61,53,45,37,29,21,13,5,28,20,12,4)
PC2 = (14,17,11,24,1,5,3,28,15,6,21,10,23,19,12,4,26,8,16,7,27,20,13,2,
       41,52,31,37,47,55,30,40,51,45,33,48,44,49,39,56,34,53,46,42,50,36,29,32)
IP = tuple(i - 8*j for i in (58,60,62,64,57,59,61,63) for j in range(8))
FP = tuple(IP.index(i)+1 for i in range(1, 65))
EXPAND = tuple((4*i + j - 1) % 32 + 1 for i in range(8) for j in range(6))
P = (16,7,20,21,29,12,28,17,1,15,23,26,5,18,31,10,2,8,24,14,32,27,3,9,19,13,30,6,22,11,4,25)
BOXES = (
    "e4d12fb83a6c5907" "0f74e2d1a6cb9538" "41e8d62bfc973a50" "fc8249175b3ea06d",
    "f18e6b34972dc05a" "3d47f28ec01a69b5" "0e7ba4d158c6932f" "d8a13f42b67c05e9",
    "a09e63f51dc7b428" "d709346a285ecbf1" "d6498f30b12c5ae7" "1ad069874fe3b52c",
    "7de3069a1285bc4f" "d8b56f03472c1ae9" "a690cb7df13e5284" "3f06a1d8945bc72e",
    "2c417ab6853fd0e9" "eb2c47d150fa3986" "421bad78f9c5630e" "b8c71e2d6f09a453",
    "c1af92680d34e75b" "af427c9561de0b38" "9ef528c3704a1db6" "432c95fabe17608d",
    "4b2ef08d3c975a61" "d0b7491ae35c2f86" "14bdc37eaf680592" "6bd814a7950fe23c",
    "d2846fb1a93e50c7" "1fd8a374c56b0e92" "7b419ce206adf358" "21e74a8dfc90356b",
)


def perm(x, width, table):
    out = 0
    for pos in table:
        out = out * 2 + ((x >> (width-pos)) & 1)
    return out


def des_schedule(key):
    if len(key) != 8:
        raise Fault("DES 测试向量需要 8 字节输入密钥")
    k = perm(int.from_bytes(key, "big"), 64, PC1)
    c, d = k >> 28, k & 0xfffffff
    keys = []
    for n in (1,1,2,2,2,2,2,2,1,2,2,2,2,2,2,1):
        c, d = [((half << n) | (half >> (28-n))) & 0xfffffff for half in (c, d)]
        keys.append(perm(c << 28 | d, 56, PC2))
    return keys


def des_inverse(block, keys):
    value = perm(int.from_bytes(block, "big"), 64, IP)
    a, b = value >> 32, value & 0xffffffff
    for key in reversed(keys):
        mixed = perm(b, 32, EXPAND) ^ key
        out = 0
        for j, box in enumerate(BOXES):
            x = (mixed >> (42-j*6)) & 63
            idx = (x & 32) + (x & 1)*16 + ((x >> 1) & 15)
            out = out * 16 + int(box[idx], 16)
        a, b = b, a ^ perm(out, 32, P)
    return perm(b << 32 | a, 64, FP).to_bytes(8, "big")


def vector(op, value, *, key_hex, iv_hex="", unpad=False):
    if not all(isinstance(s, str) for s in (value, key_hex, iv_hex)):
        raise Fault("输入须为十六进制文本")
    try:
        data, key, iv = map(bytes.fromhex, (value, key_hex, iv_hex))
    except ValueError as exc:
        raise Fault("请检查十六进制测试向量") from exc
    if not 1 <= len(key) <= 256 or not 1 <= len(data) <= 1600 or type(unpad) is not bool:
        raise Fault("请输入有效的十六进制密文与密钥（最多 1,600 字节）")
    if op == "xor":
        return bytes(x ^ key[i % len(key)] for i, x in enumerate(data))
    if op == "rc4":
        return rc4(data, key)
    if op not in ("aes-cbc", "aes-ecb", "des-cbc", "des-ecb"):
        raise Fault("未知变换")
    size, inverse, keys = ((16, aes_inverse, aes_schedule(key)) if op.startswith("aes")
                           else (8, des_inverse, des_schedule(key)))
    if len(data) % size or len(iv) != (size if op.endswith("cbc") else 0):
        raise Fault("请核对分组长度和 IV 长度")
    out = bytearray()
    for start in range(0, len(data), size):
        block = data[start:start+size]
        transformed = inverse(block, keys)
        if iv:
            transformed, iv = xor(transformed, iv), block
        out.extend(transformed)
    if unpad:
        n = out[-1]
        if not 1 <= n <= size or out[-n:] != bytes([n])*n:
            raise Fault("PKCS#7 填充无效")
        del out[-n:]
    return bytes(out)
