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


def fat12_image(*, cycle=False):
    """1.44 MiB bare FAT12. Cluster 2730's packed entry straddles a 4 KiB read boundary."""
    image = bytearray(2880*SECTOR)
    image[:11] = b"\xeb\x3c\x90FDLAB12 "
    struct.pack_into("<HBHBHHBHHH", image, 11, SECTOR, 1, 1, 2, 224, 2880, 0xf0, 9, 18, 2)
    image[54:62] = b"FAT12   "
    image[510:512] = b"\x55\xaa"
    table = bytearray(9*SECTOR)
    table[:3] = b"\xf0\xff\xff"
    table[4095:4098] = b"\x07\x00\x00"  # even cluster 2730 points to odd cluster 7
    table[9:12] = ((2730 if cycle else 0xfff) << 12).to_bytes(3, "little")
    image[SECTOR:19*SECTOR] = table*2
    alias = b"REPORT~1CSV"
    entries = long_slots(TITLE, alias)+entry(alias, 2730, len(REPORT))
    image[19*SECTOR:19*SECTOR+len(entries)] = entries
    for index, cluster in enumerate((2730, 7)):
        start = (33+cluster-2)*SECTOR
        fragment = REPORT[index*SECTOR:(index+1)*SECTOR]
        image[start:start+len(fragment)] = fragment
    return bytes(image)


def directory_image(*, extra=0, split=False, gbk=False):
    """Place directory continuations at cluster 9, away from both report fragments."""
    image = bytearray(fat_image())
    table = (8+1)*SECTOR
    data = table+(17+2)*SECTOR
    start = data+SECTOR
    length = next(i for i in range(0, SECTOR, 32) if not image[start+i])
    rows = image[start:start+length]
    if split:
        rows[64:64] = (b"\xe5"+bytes(31))*13
    if gbk:
        rows.extend(entry("报告".encode("gbk").ljust(8, b" ")+b"CSV", 0))
    for i in range(extra):
        rows.extend(entry(f"{i:08d}TXT".encode(), 0))
    chain = [3]+list(range(9, 9+(len(rows)-1)//SECTOR))
    for i, cluster in enumerate(chain):
        next_cluster = chain[i+1] if i < len(chain)-1 else 0xffff
        struct.pack_into("<H", image, table+2*cluster, next_cluster)
        offset = data+(cluster-2)*SECTOR
        image[offset:offset+SECTOR] = rows[i*SECTOR:(i+1)*SECTOR].ljust(SECTOR, b"\0")
    return bytes(image)


def extended_image(flaw=""):
    """Three logical FAT16 volumes distinguish EBR-relative data from base-relative links."""
    volume = fat_image(bare=True)
    base = 8
    span = base+len(volume)//SECTOR
    image = bytearray((base+3*span)*SECTOR)

    def record(sector, slot, code, relative, count):
        pos = sector*SECTOR
        image[pos+510:pos+512] = b"\x55\xaa"
        struct.pack_into("<B3xII", image, pos+450+slot*16, code, relative, count)

    record(0, 0, 0x0f, base, 3*span)
    for i in range(3):
        cursor = base+i*span
        length = span-base
        if (i == 0 and flaw == "overlap") or (i == 2 and flaw == "outside"):
            length += 1
        record(cursor, 0, 0x06, base, length)
        if i < 2:
            record(cursor, 1, 0x05, (i+1)*span, span*(2-i)+int(flaw == "link"))
        elif flaw == "cycle":
            record(cursor, 1, 0x05, span, span)
        start = (cursor+base)*SECTOR
        image[start:start+len(volume)] = volume
    if flaw == "signature":
        image[base*SECTOR+510] = 0
    return bytes(image)
