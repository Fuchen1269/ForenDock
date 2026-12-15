#!/usr/bin/env python3
"""Deterministic miniature offline case. Only uses the Python standard library."""
import base64
import hashlib
import io
import json
import os
import sqlite3
import struct
import tarfile
import tempfile
import zipfile
import zlib
from pathlib import Path
from struct import pack

if __package__:
    from .fixture_audio import files as audio_files
    from .fixture_blf import files as blf_files
    from .fixture_disks import fat_image
    from .fixture_tracks import media_samples, tracks
    from .fixture_windows import files as windows_files
else:
    from fixture_audio import files as audio_files
    from fixture_blf import files as blf_files
    from fixture_disks import fat_image
    from fixture_tracks import media_samples, tracks
    from fixture_windows import files as windows_files

OUTPUT = Path(__file__).resolve().parents[1] / "tests/fixtures"
EPOCH = 1_704_067_200
# Fixed synthetic ZipCrypto vector. The lab input is public and never stored in a case.
DEMO_ZIP_PASSWORD = "FD-Lab-17"
SEALED = base64.b64decode(
    "UEsDBBQAAQAIAAAAIQCWSyS8bwAAAJcAAAAKAAAAbGVkZ2VyLmNzdouENEdoA3OyMzUdwufId7V5UUmo"
    "jq7feaLRT+Xi4iTJcz+6MlbhpkSsbPhoY9/2+MM3ldTXTjt4/wl/QgiMIYrXg5uL6/z4rXc5k4MAIfrJ"
    "+fcK0bkYwrT+aRJvK3iQ9uimAEQb2g09AeEOtgSi01BLAQIUAxQAAQAIAAAAIQCWSyS8bwAAAJcAAAAK"
    "AAAAAAAAAAAAAACAgQAAAABsZWRnZXIuY3N2UEsFBgAAAAABAAEAOAAAAJcAAAAAAA=="
)


def abx() -> bytes:
    def utf(text):
        value = text.encode()
        return pack(">H", len(value)) + value

    def intern(text):
        return b"\xff\xff" + utf(text)

    return (b"ABX\x00\x10\x32" + intern("map")
            + b"\x32" + intern("string") + b"\x2f" + intern("name") + utf("site")
            + b"\x24" + utf("西湖 & 西溪") + b"\x33\x00\x01"
            + b"\x32" + intern("int") + b"\x2f\x00\x02" + utf("count")
            + b"\x6f" + intern("value") + pack(">i", 17)
            + b"\x33\x00\x03\x32\x00\x01\x2f\x00\x02" + utf("server_ip")
            + b"\x24" + utf("192.0.2.17") + b"\x33\x00\x01\x33\x00\x00\x11")


def exif() -> bytes:
    """Little-endian TIFF. IFD0 has model, local date and a GPS subdirectory."""
    def tag(number, typ, count, value):
        return pack("<HHI", number, typ, count) + (
            pack("<I", value) if isinstance(value, int) else value.ljust(4, b"\0"))

    model = b"FD-CAM\0"
    date = b"2024:01:01 08:00:00\0"
    start = 8 + 2 + 3 * 12 + 4
    gps = start + len(model) + len(date) + 1
    rat = gps + 2 + 4 * 12 + 4
    return (b"Exif\0\0II" + pack("<HIH", 42, 8, 3)
            + tag(0x110, 2, len(model), start)
            + tag(0x132, 2, len(date), start + len(model))
            + tag(0x8825, 4, 1, gps) + bytes(4) + model + date + b"\0"
            + pack("<H", 4) + tag(1, 2, 2, b"N") + tag(2, 5, 3, rat)
            + tag(3, 2, 2, b"E") + tag(4, 5, 3, rat + 24) + bytes(4)
            + pack("<12I", 30, 1, 15, 1, 0, 1, 120, 1, 9, 1, 0, 1))


def jpeg() -> bytes:
    """A decodable grayscale baseline JPEG. Constant 8x8 blocks spell A17."""
    def seg(marker, data):
        return bytes([255, marker]) + pack(">H", len(data) + 2) + data

    glyphs = ["010 010 111", "101 110 001", "111 010 010", "101 010 010", "101 111 010"]
    grid = ["0" * 17] * 3 + ["000" + row.replace(" ", "0") + "000" for row in glyphs]
    grid += ["0" * 17] * 3
    sof = pack(">BHHBBBB", 8, len(grid) * 16, 17 * 16, 1, 1, 0x11, 0)
    dc = bytes([0, 0, 0, 0, 9]) + bytes(12) + bytes(range(9))
    ac = bytes([16, 1]) + bytes(16)
    bits, prev = "", 0
    for row in grid:
        for _ in range(2):
            for color in row:
                for _ in range(2):
                    value = -96 if color == "1" else 96
                    delta = value - prev
                    category = abs(delta).bit_length()
                    bits += f"{category:04b}"
                    if category:
                        bits += format(delta if delta > 0 else (1 << category) + delta - 1,
                                       f"0{category}b")
                    bits += "0"
                    prev = value
    bits += "1" * (-len(bits) % 8)
    scan = int(bits, 2).to_bytes(len(bits) // 8).replace(b"\xff", b"\xff\x00")
    return (b"\xff\xd8" + seg(225, exif()) + seg(219, b"\0" + bytes([8]) * 64)
            + seg(192, sof) + seg(196, dc + ac) + seg(218, b"\x01\x01\0\0\x3f\0")
            + scan + b"\xff\xd9")


def png() -> bytes:
    def chunk(tag, body):
        return pack(">I", len(body)) + tag + body + pack(">I", zlib.crc32(tag + body))
    line = b"\0" + b"\x16\x83\x81" * 96
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", 96, 48, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(line * 48)) + chunk(b"IEND", b""))


def ledger() -> bytes:
    db = sqlite3.connect(":memory:")
    try:
        db.executescript("""
            CREATE TABLE chat(id INTEGER PRIMARY KEY, sender TEXT, message TEXT, sent_utc INTEGER);
            INSERT INTO chat VALUES (1,'小河','请复核照片上的编号',1704067200),(2,'小林','已登记',1704067204);
            CREATE TABLE transfers(id INTEGER PRIMARY KEY, reference TEXT, amount_cents INTEGER,
                                   status TEXT, booked_utc INTEGER, amount TEXT);
            INSERT INTO transfers VALUES
              (1,'A17',10000,'posted',1704067200,'100.00'),
              (2,'A17',135,'posted',1704067201,'1.35'),
              (3,'A17',-10,'posted',1704067202,'-0.10'),
              (4,'B02',5000,'void',1704067203,'50.00');
            CREATE INDEX txn_status ON transfers(status);
        """)
        return db.serialize()
    finally:
        db.close()


def metrics() -> bytes:
    db = sqlite3.connect(":memory:")
    try:
        db.execute('CREATE TABLE session_stats(file_hash TEXT, token_count INTEGER, "分词 ""结果""" TEXT)')
        db.execute("INSERT INTO session_stats VALUES (?,?,?)",
                   (hashlib.sha256(b"fixture").hexdigest(), 900, "文"*899+"末尾校验 🧭"))
        db.commit()
        return db.serialize()
    finally:
        db.close()


def server_tar() -> bytes:
    files = {
        "etc/timezone": "Asia/Shanghai\n",
        "etc/nginx/conf.d/shop.conf": "server {\n listen 8080;\n server_name shop.example.test;\n root /srv/shop;\n}\n",
        "etc/apache2/sites-enabled/demo.conf": "<VirtualHost *:8090>\nServerName docs.example.test\nDocumentRoot /srv/docs\n</VirtualHost>\n",
        "etc/crontab": "0 3 * * * root /opt/run-report\n",
        "root/.bash_history": "#1704067200\npwd\nls /srv\n",
        "www/server/panel/data/port.pl": "8888\n",
        "www/server/panel/data/domain.conf": "panel.example.test\n",
        "var/lib/docker/containers/a01/config.v2.json": json.dumps({
            "Name": "/shop", "Config": {"Image": "shop:v1", "Env": ["MODE=fixture"]},
            "Mounts": [{"Type": "bind", "Source": "/srv/reports", "Destination": "/data", "RW": False}],
            "NetworkSettings": {"Networks": {"backend": {"IPAddress": "192.0.2.23"}}},
        }),
        "var/lib/docker/containers/a01/hostconfig.json": json.dumps({
            "PortBindings": {"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8080"}]}}),
        "srv/demo/.env.production": 'APP_NAME="演示站点"\nAPP_PORT=8181\nAPP_PORT=8282\n',
    }
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            body = text.encode()
            info.size, info.mtime = len(body), EPOCH
            archive.addfile(info, io.BytesIO(body))
    return data.getvalue()


def apk() -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as out:
        for name, body in [
            ("AndroidManifest.xml", b'<manifest package="test.example.ledger"/>'),
            ("classes.dex", b"dex\n035\x00" + bytes(104) + b"https://billing.example.test/v1\0"),
            ("lib/arm64-v8a/libdemo.so", b"\x7fELF\x02\x01" + bytes(32) + b"192.0.2.12\0"),
        ]:
            out.writestr(zipfile.ZipInfo(name), body)
    return data.getvalue()


def checksum(data):
    data += bytes(len(data) % 2)
    total = sum(x for (x,) in struct.iter_unpack(">H", data))
    while total > 65535:
        total = (total & 65535) + (total >> 16)
    return 65535 - total


def tcp_frame(body, seq, reply=False, source=43100, destination=80):
    a, b = bytes([192, 0, 2, 10]), bytes([198, 51, 100, 2])
    pair = b + a if reply else a + b
    ports = (destination, source) if reply else (source, destination)
    tcp = pack(">HHIIBBHHH", *ports, seq, 1, 80, 24, 32768, 0, 0) + body
    check = checksum(pair + pack(">HH", 6, len(tcp)) + tcp)
    ip = pack(">BBHHHBBH", 69, 0, len(tcp) + 20, 1, 0x4000, 64, 6, 0) + pair
    return (bytes.fromhex("0200000000010200000000020800")
            + ip[:10] + pack(">H", checksum(ip)) + pair + tcp[:16] + pack(">H", check) + tcp[18:])


def captures():
    def block(kind, data):
        size = len(data) + 12
        return pack("<II", kind, size) + data + pack("<I", size)

    def pad(data):
        return data + bytes(-len(data) % 4)

    def opt(key, data):
        return pack("<HH", key, len(data)) + pad(data)

    request = b"GET /ledger HTTP/1.1\r\nHost: shop.example.test\r\n\r\n"
    packets = [(0, tcp_frame(request[:8], 1)), (250_000, tcp_frame(request[8:], 9)),
               (2_750_000, tcp_frame(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n", 1, True))]
    classic = pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 65535, 1)
    ng = block(0x0a0d0d0a, pack("<IHHq", 0x1a2b3c4d, 1, 0, -1)
               + opt(3, b"Fixture OS Build 24") + opt(1, b"offline sample") + bytes(4))
    ng += block(1, pack("<HHI", 1, 0, 65535) + opt(9, b"\x09") + opt(1, "  镜像端口 17  ".encode()) + bytes(4))
    for us, frame in packets:
        stamp = (EPOCH * 1_000_000 + us) * 1000
        classic += pack("<IIII", EPOCH + us // 10**6, us % 10**6, len(frame), len(frame)) + frame
        note = opt(1, "  二次核对\r\n西区  ".encode()) + bytes(4) if us == 250_000 else b""
        ng += block(6, pack("<IIIII", 0, stamp >> 32, stamp & 0xffffffff,
                            len(frame), len(frame)) + pad(frame) + note)
    return classic, ng


def network_sample():
    """Inert offline PCAPNG bytes. No socket, live traffic, commands or executable payloads."""
    def block(typ, data):
        padded = data + bytes(-len(data) % 4)
        return pack("<II", typ, len(padded)+12) + padded + pack("<I", len(padded)+12)

    def tls(name):
        ext = pack(">HHHBH", 0, 5+len(name), 3+len(name), 0, len(name)) + name
        hello = b"\x03\x03" + bytes(32) + b"\0\0\2\x13\x01\1\0" + pack(">H", len(ext)) + ext
        hs = b"\1"+len(hello).to_bytes(3, "big")+hello
        return b"\x16\x03\x01"+pack(">H", len(hs))+hs

    def dns():
        body = (pack(">6H", 11, 256, 1, 0, 0, 0) +
                b"\x07archive\x07example\x04test\0\0\1\0\1")
        udp = pack(">4H", 52001, 53, 8+len(body), 0) + body
        ip = (pack(">BBHHHBBH", 69, 0, len(udp)+20, 22, 0, 64, 17, 0)
              + bytes([192, 0, 2, 10, 198, 51, 100, 2]))
        return bytes.fromhex("0200000000010200000000020800") + ip[:10] + pack(">H", checksum(ip)) + ip[12:] + udp

    capture = block(0x0a0d0d0a, pack("<IHHq", 0x1a2b3c4d, 1, 0, -1))
    capture += block(1, pack("<HHI", 1, 0, 65535))
    parts = (b'--fd\r\nContent-Disposition: form-data; name="document"; filename="fixture.png"\r\n'
             b"Content-Type: image/png\r\n\r\n" + png() + b"\r\n--fd--\r\n")
    header = (b"POST /upload HTTP/1.1\r\nHost: archive.example.test\r\n"
              b"Content-Type: multipart/form-data; boundary=fd\r\nContent-Length: "
              + str(len(parts)).encode() + b"\r\n\r\n")
    upload = header+parts
    packets = [dns(), tcp_frame(tls(b"archive.example.test"), 1, destination=443),
               tcp_frame(upload[:60], 1), tcp_frame(upload[60:230], 61), tcp_frame(upload[230:], 231)]
    for i, section in enumerate((b"east", b"west", b"north", b"south")):
        packets += [tcp_frame(b"GET /"+section+b" HTTP/1.1\r\nHost: example.test\r\n\r\n", 1, source=43101+i),
                    tcp_frame(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n", 1, True, source=43101+i)]
    packets.append(tcp_frame(b"POST /sync HTTP/1.1\r\nContent-Length: 100\r\n\r\n" + b"Z"*100, 1, source=43201))
    packets.append(tcp_frame(b"Demo transcript: uid=fixture gid=fixture", 1, destination=62010))
    for i in range(8):
        packets.append(tcp_frame(b"", 1, destination=62020+i))
    for i, frame in enumerate(packets):
        ts = (EPOCH+i)*10**6
        capture += block(6, pack("<IIIII", 0, ts >> 32, ts & 0xffffffff, len(frame), len(frame)) + frame)
    return capture


def keepalive(conflict=False):
    """Two responses in one TCP direction, out-of-order delivery and a retransmission."""
    first = (b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nTransfer-Encoding: chunked\r\n\r\n"
             b"4\r\nDesk\r\n3;id=1\r\n-17\r\n0\r\nX-Note: synthetic\r\n\r\n")
    compressed = zlib.compress(b"category,count\nsample,2\n", wbits=31)
    second = (b"HTTP/1.1 200 OK\r\nContent-Type: text/csv\r\nContent-Encoding: gzip\r\n"
              b"Content-Length: "+str(len(compressed)).encode()+b"\r\n\r\n")
    sequence = [(len(first), second), (0, first[:50]), (50, first[50:]),
                (0, (b"X" if conflict else first[:1])+first[1:50]), (len(first+second), compressed)]
    output = bytearray(pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 65535, 1))
    for tick, (offset, data) in enumerate(sequence):
        frame = tcp_frame(data, offset+1, reply=True)
        output += pack("<IIII", EPOCH, tick*2000, len(frame), len(frame)) + frame
    return bytes(output)


def disk():
    mbr = bytearray(512 * 4096)
    mbr[446:462] = pack("<B3sB3sII", 0, b"", 0x83, b"", 2048, 2048)
    mbr[510:512] = b"\x55\xaa"
    mbr[2048 * 512:2048 * 512 + 8] = b"FD-SYNTH"
    return bytes(mbr)


def fixture_hash(path):
    if path.is_symlink():
        raise ValueError("fixture target must not be a symlink")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > 64*1024**2:
        raise ValueError("unexpected fixture target")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def publish(path, body, previous):
    if path.is_symlink() or path.parent.is_symlink() or fixture_hash(path) != previous:
        raise ValueError("fixture changed while generating")
    if previous == hashlib.sha256(body).hexdigest():
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(body)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def generate(root=OUTPUT):
    if root.is_symlink() or (root/"sample").is_symlink():
        raise ValueError("fixture directory must not be a symlink")
    root = root.resolve()
    target = root / "sample"
    target.mkdir(exist_ok=True, parents=True)
    manifest = root / "expected.json"
    previous = fixture_hash(manifest)
    old = json.loads(manifest.read_bytes())["sha256"] if previous else {}
    if not isinstance(old, dict):
        raise ValueError("invalid fixture manifest")
    classic, ng = captures()
    files = {"label.jpg": jpeg(), "damaged.dat": b"BROKEN!!" + png()[8:],
             "settings.abx": abx(), "ledger.sqlite": ledger(), "sealed.zip": SEALED,
             "server.tar": server_tar(), "trace.pcap": classic, "trace.pcapng": ng,
             "mobile.apk": apk(), "disk.raw": disk(), "metrics.sqlite": metrics()}
    files.update(tracks(EPOCH, png()))
    files["computer/volumes/campus.raw"] = fat_image()
    files.update(windows_files())
    files.update(blf_files())
    files.update(media_samples(exif(), jpeg()))
    files.update(audio_files())
    files["network/events.pcapng"] = network_sample()
    files["network/keepalive.pcap"] = keepalive()
    expected = {"label": "A17", "gps": [30.25, 120.15], "duration": "2.75",
                "server_ip": "192.0.2.17", "posted": "101.25", "epoch": EPOCH, "beijing": "2024-01-01 08:00:00",
                "png_sha256": hashlib.sha256(png()).hexdigest(),
                "sha256": {n: hashlib.sha256(b).hexdigest() for n, b in files.items()}}
    # Preflight the full set before publishing. Preserve locally modified or unrelated files.
    existing = {}
    spellings = {}
    for name in files:
        # Keep the same canonical spellings on case-sensitive and case-preserving volumes.
        for part in (Path(name), *Path(name).parents):
            if spellings.setdefault(str(part).casefold(), part) != part:
                raise ValueError(f"样本路径大小写不一致 {part}")
        path = target / name
        if path.resolve() != path or not path.is_relative_to(target):
            raise ValueError("fixture path outside sample")
        existing[name] = fixture_hash(path)
        if existing[name] not in (None, old.get(name), expected["sha256"][name]):
            raise ValueError(f"已保留与生成清单不符的文件，请核对 {name}")
    for name, body in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        publish(path, body, existing[name])
    publish(manifest, json.dumps(expected, indent=2).encode() + b"\n", previous)
    return expected


if __name__ == "__main__":
    print(f"Generated {len(generate()['sha256'])} synthetic artifacts in {OUTPUT / 'sample'}")
