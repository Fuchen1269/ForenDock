"""Small FAT images built entirely from fixed data. No mounting or local volume access."""
import struct
import zlib

SECTOR = 512
REPORT = ("reference,amount_cents,status,booked_utc\r\n" + "".join(
    f"R{i:02},125,posted,{1704067200+i}\r\n" for i in range(24))).encode()
TITLE = "西区 2024 年度报表.csv"


def long_slots(title, alias):
    checksum = 0
    for byte in alias:
        checksum = (((checksum & 1) << 7) + (checksum >> 1) + byte) & 255
    raw = title.encode("utf-16le")+bytes(2)
    raw += b"\xff"*(-len(raw) % 26)
    output = []
    for i in range(0, len(raw), 26):
        row = bytearray(32)
        row[0] = 1+i//26
        row[11] = 15
        row[13] = checksum
        row[1:11], row[14:26], row[28:32] = raw[i:i+10], raw[i+10:i+22], raw[i+22:i+26]
        output.append(row)
    output[-1][0] |= 64
    return b"".join(reversed(output))


def entry(alias, cluster, size=0, directory=False):
    data = bytearray(32)
    data[:11] = alias
    data[11] = 16 if directory else 32
    struct.pack_into("<HI", data, 26, cluster, size)
    return bytes(data)


def fat_image(*, wide=False, gpt=False, bare=False, flaw=""):
    clusters = 65530 if wide else 4096
    reserved, fat_sectors, root_sectors = (32, 512, 0) if wide else (1, 17, 2)
    sectors = reserved+fat_sectors+root_sectors+clusters
    start = 0 if bare else 34 if gpt else 8
    image = bytearray((start+sectors+(34 if gpt else 0))*SECTOR)
    if not bare:
        image[510:512] = b"\x55\xaa"
        image[450] = 0xee if gpt else 0x0c if wide else 0x06
        struct.pack_into("<II", image, 454, 1 if gpt else start, len(image)//512-1 if gpt else sectors)
    if gpt:
        image[512:520] = b"EFI PART"
        struct.pack_into("<II", image, 520, 0x10000, 92)
        struct.pack_into("<4Q", image, 536, 1, len(image)//512-1, start, start+sectors-1)
        image[568:584] = bytes(range(16))
        image[1024:1040] = bytes.fromhex("a2a0d0ebe5b9334487c068b6b72699c7")
        image[1040:1056] = bytes(range(16, 32))
        struct.pack_into("<QQ", image, 1056, start, start+sectors-1)
        image[1080:1086] = "LAB".encode("utf-16le")
        struct.pack_into("<QIII", image, 584, 2, 128, 128, zlib.crc32(image[1024:34*512]))
        struct.pack_into("<I", image, 528, zlib.crc32(image[512:604]))
        if flaw == "gpt":
            image[528] ^= 1
    begin = start*512
    boot = memoryview(image)[begin:begin+512]
    boot[:11] = b"\xeb\x58\x90FDOCKLAB"
    struct.pack_into("<HBHBHHBH", boot, 11, 512, 1, reserved, 1, 0 if wide else 32,
                     0 if wide else sectors, 0xf8, 0 if wide else fat_sectors)
    if wide:
        struct.pack_into("<4I", boot, 32, sectors, fat_sectors, 0, 2)
        boot[82:90] = b"FAT32   "
    else:
        boot[54:62] = b"FAT16   "
    boot[510:] = b"\x55\xaa"
    if flaw == "geometry":
        boot[13] = 3
    fat = begin+reserved*512
    root = fat+fat_sectors*512
    data = root+root_sectors*512
    eoc = 0x0fffffff if wide else 0xffff
    links = {0: eoc-7, 1: eoc, 2: eoc, 3: eoc, 4: 8, 5: eoc, 8: eoc}
    if flaw == "cycle":
        links[8] = 4
    if flaw == "short":
        links[4] = eoc
    if flaw == "outside":
        links[4] = eoc-8
    if flaw == "directory":
        links[3] = 3
    for n, link in links.items():
        struct.pack_into("<I" if wide else "<H", image, fat+n*(4 if wide else 2), link)
    image[root:root+32] = entry(b"CASE       ", 3, directory=True)
    directory = data+512
    alias = b"REPORT~1CSV"
    title = "../escape" if flaw == "path" else TITLE
    slots = long_slots(title, alias)
    if flaw == "checksum":
        slots = slots[:13]+bytes([slots[13] ^ 1])+slots[14:]
    entries = (entry(b".          ", 3, directory=True)+entry(b"..         ", 0, directory=True)
               + slots + entry(alias, 4, len(REPORT)) + entry(b"\xe5ONE    TXT", 5, 12)
               + entry(b"NOFILE  TXT", 0))
    image[directory:directory+len(entries)] = entries
    image[data+2*512:data+3*512] = REPORT[:512]
    image[data+6*512:data+5*512+len(REPORT)] = REPORT[512:]
    return bytes(image)
