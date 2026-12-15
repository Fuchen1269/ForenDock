"""Additional synthetic, inert competition artifacts. No external tools or downloads."""
import hashlib
import io
import json
import sqlite3
import zipfile
from struct import pack


def archive(entries):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, body in entries.items():
            z.writestr(zipfile.ZipInfo(name), body)
    return out.getvalue()


def sqlite(sql):
    db = sqlite3.connect(":memory:")
    try:
        db.executescript(sql)
        return db.serialize()
    finally:
        db.close()


def gguf():
    def utf(value):
        buf = value.encode()
        return pack("<Q", len(buf)) + buf
    return (b"GGUF" + pack("<IQQ", 3, 0, 3) +
            utf("general.name") + pack("<I", 8) + utf("Westlake Mini") +
            utf("general.architecture") + pack("<I", 8) + utf("llama") +
            utf("llama.context_length") + pack("<II", 4, 8192))


def link(epoch):
    instant = (epoch + 11644473600) * 10**7
    name = r"..\Reports\ledger.xlsx"
    return (pack("<I", 76) + bytes.fromhex("0114020000000000c000000000000046")
            + pack("<IIQQQI", 136, 32, instant, instant, instant, 4096) + bytes(20)
            + pack("<H", len(name)) + name.encode("utf-16le") + bytes(4))


def computers(epoch, png):
    props = ('<core xmlns:dc="http://purl.org/dc/elements/1.1/">'
             '<dc:creator>顾林</dc:creator><revision>7</revision>'
             '<modified>2024-01-01T00:00:00Z</modified></core>')
    tensor = json.dumps({"__metadata__": {"format": "pt"},
                         "one": {"dtype": "F32", "shape": [1], "data_offsets": [0, 4]}}).encode()
    return {
        "computer/Windows/Recent/ledger.lnk": link(epoch),
        "computer/Windows/os.reg": ('Windows Registry Editor Version 5.00\r\n'
                                     '[HKEY_LOCAL_MACHINE\\SOFTWARE\\ForenDock]\r\n'
                                     '"ProductName"="Windows Sample"\r\n').encode("utf-16"),
        "computer/UOS/etc/os-release": 'NAME="UnionTech OS"\nID=uos\nVERSION_ID="20"\n'.encode(),
        "computer/Kylin/etc/os-release": 'NAME="银河麒麟"\nID=kylin\nVERSION_ID="V10"\n'.encode(),
        "computer/Kylin/var/log/syslog": b"Jan 1 00:00:00 kylin kernel: Linux version 5.4\n",
        "computer/ops/demo.xsh": (b"[CONNECTION]\nHost=192.0.2.10\nPort=2201\nProtocol=SSH\n"
                                  b"[CONNECTION:AUTHENTICATION]\nUserName=lab\nAuthMethod=PublicKey\n"),
        "computer/ops/demo_connect_config.json": b'{"host":"files.example.test","port":2202,"user":"reader"}',
        "computer/ops/demo.ncx": b'<Connections><Connection Host="db.example.test" Port="3306" UserName="dev"/></Connections>',
        "computer/ops/data-sources.json": b'{"connections":{"sample":{"user":"demo","configuration":{"host":"ds.example.test","port":"5432"}}}}',
        "computer/office/memo.docx": archive({
            "[Content_Types].xml": "<Types/>", "docProps/core.xml": props,
            "word/document.xml": '<document><body>Fixture</body></document>',
            "word/comments.xml": '<comments><comment author="叶青">核对 A17</comment></comments>',
            "word/media/label.png": png}),
        "computer/office/draft.pdf": b"%PDF-1.4\n1 0 obj << /Author (Lin) /Title (Draft) >> endobj\n%%EOF\n",
        "computer/AI/fixture.gguf": gguf(),
        "computer/AI/demo.safetensors": pack("<Q", len(tensor)) + tensor + pack("<f", 1.0),
        "computer/AI/Modelfile": b"FROM westlake-mini\nPARAMETER temperature 0.2\n",
        "computer/AI/manifests/example.test/library/westlake/latest": json.dumps({
            "schemaVersion": 2, "layers": [{"digest": "sha256:"+hashlib.sha256(gguf()).hexdigest(),
                                            "size": len(gguf())}]}).encode(),
        "computer/AI/conversations.sqlite": sqlite("""
            CREATE TABLE messages(id INTEGER PRIMARY KEY, role TEXT, content TEXT);
            INSERT INTO messages VALUES(1, 'user', '演示账单编号是什么？'), (2, 'assistant', 'A17');
        """),
        "computer/media/appended.png": png + archive({"readme.txt": "archive footer"}),
    }


def tracks(epoch, png):
    items = {**computers(epoch, png), **mobile_files(), **servers(), **programs(epoch), **vehicle()}
    return {name: data.encode() if isinstance(data, str) else data for name, data in items.items()}


def mobile_files():
    import plistlib
    domain, path = "AppDomain-test.example.ledger", "Documents/receipt.txt"
    id = hashlib.sha1(f"{domain}-{path}".encode(), usedforsecurity=False).hexdigest()
    manifest = sqlite(f"""
        CREATE TABLE Files(fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB);
        INSERT INTO Files VALUES ('{id}', '{domain}', '{path}', 1, NULL);
    """)
    rdb = sqlite("CREATE TABLE notes(id INTEGER PRIMARY KEY, note TEXT); INSERT INTO notes VALUES(1,'鸿蒙记录');")
    messages = sqlite("""
        PRAGMA page_size=1024;
        PRAGMA secure_delete=OFF;
        CREATE TABLE messages(id INTEGER PRIMARY KEY, sender TEXT, message TEXT, sent INTEGER);
        WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i<90)
          INSERT INTO messages SELECT i, '小林', printf('撤回记录-A17-%03d  星期一复核归档资料',i),1704067200+i FROM seq;
        DELETE FROM messages WHERE id<90;
        UPDATE messages SET message='仅留存一条活动消息' WHERE id=90;
    """)
    return {
        "mobile/android/build.prop": b"ro.product.model=MiniLab\nro.build.version.release=13\npersist.sys.timezone=Asia/Shanghai\n",
        "mobile/android/system/packages.xml": b'<packages><package name="test.example.ledger" userId="10001" version="21"/></packages>',
        "mobile/android/dropbox/SYSTEM_BOOT@1704067200000.txt": b"Synthetic boot",
        "mobile/android/chat.sqlite": messages,
        "mobile/ios/Info.plist": plistlib.dumps({"Device Name": "Sample Phone", "Product Version": "17.0"}),
        "mobile/ios/Manifest.plist": plistlib.dumps({"IsEncrypted": False}, fmt=plistlib.FMT_BINARY),
        "mobile/ios/Manifest.db": manifest, f"mobile/ios/{id[:2]}/{id}": b"A17",
        "mobile/harmony/entry.hap": archive({
            "module.json5": "{// demo\n module:{name:'entry',type:'entry',deviceTypes:['phone'],mainElement:'MainAbility',},}",
            "pack.info": '{"summary":{"app":{"bundleName":"test.example.harmony"}}}',
            "el1/base/preferences/main.xml": '<preferences><string name="theme">light</string></preferences>',
            "el2/database/ArkData.rdb": rdb,
        }),
    }


def servers():
    return {
        "server/www/server/panel/data/default.db": sqlite("""
           CREATE TABLE sites(id INTEGER PRIMARY KEY, name TEXT, path TEXT);
           INSERT INTO sites VALUES(1, 'shop.example.test','/srv/shop');
        """),
        "server/etc/nginx/conf.d/inference.conf": b"server {\n listen 8088;\n server_name lab.example.test;\n location /chat { proxy_pass http://api.example.test:8001/v1; }\n}",
        "server/etc/systemd/system/inference.service": b"[Service]\nExecStart=/srv/apps/run-model --offline\nRestart=always\n[Install]\nWantedBy=multi-user.target\n",
        "server/dify/.env": b"VECTOR_STORE=qdrant\nQDRANT_URL=http://vectors.example.test:6333\nOLLAMA_BASE_URL=http://models.example.test:11434\nMODEL_NAME=westlake-mini\n",
        "server/dify/docker-compose.yml": b"services:\n  api:\n    image: lab/dify:1\n    depends_on: [vectors, model]\n    networks: [backend]\n    ports:\n      - '8001:5001'\n  model:\n    image: ollama/ollama:latest\n    networks: [backend]\n  vectors:\n    image: qdrant/qdrant:latest\n    networks: [backend]\n",
        "server/dify/prompt.txt": "只回答演示手册中的设备编号。".encode(),
        "server/notes/prompt.md": ("  设备编号核对手册\n"+"西区水位档案 🧭\n"*180+"请核对观测站尾号 086。  ").encode(),
        "server/vLLM/.env": b'SERVED_MODEL_NAME=westlake-mini\nPORT=8000\nMODE="test #1"\nMODE=offline\n',
        "server/lab/.zsh_history": b": 1704067205:2;ls -la /srv\n: 1704067210:0;docker ps --all\n",
        "server/FastGPT/.env": b"API_BASE_URL=http://models.example.test:8000/v1\nDB_HOST=data.example.test\n",
        "server/chroma/chroma.sqlite3": sqlite("""
            CREATE TABLE embedding_metadata(id INTEGER, key TEXT, string_value TEXT,
                                         int_value INTEGER, float_value REAL, PRIMARY KEY(id,key));
            INSERT INTO embedding_metadata VALUES(1,'chroma:document','仓库 A17 在西侧。',NULL,NULL),
                   (1,'source','manual.pdf',NULL,NULL),(2,'chroma:document','出库需要双人复核。',NULL,NULL);
        """),
        "server/faiss/index.faiss": pack("<4siqqq?i", b"IxF2", 2, 1, 1<<20, 1<<20, True, 1) + pack("<Qff", 2, 0.25, 0.75),
        "server/faiss/docstore.json": json.dumps({"doc-a": {"page_content": "设备 A17"}}),
        "server/qdrant/payload.jsonl": '{"id":7,"payload":{"text":"西门取件"}}\n',
        "server/milvus/documents.jsonl": '{"id":"d1","document":"库存记录"}\n',
        "server/database/dm.ini": b"INSTANCE_NAME = DMDEMO\nPORT_NUM = 5236\n",
        "server/database/kingbase.conf": b"port=54321\ndata_directory='/srv/kingbase'\n",
        "server/database/observer.conf": b"mysql_port=2881\nrpc_port=2882\n",
        "server/database/my.cnf": b"[mysqld]\nport=3306\ndatadir=/srv/mysql",
        "server/database/data.sql": b"-- PostgreSQL database dump\nCREATE TABLE orders(id INT);\nINSERT INTO orders VALUES(1);\n",
    }


def pe_sample(epoch):
    """Inert PE32 metadata fixture. No code section, no entry point, no executable flags."""
    from struct import pack_into
    data = bytearray(0xe00)
    data[:2] = b"MZ"
    pack_into("<I", data, 60, 128)
    pack_into("<4sHHIIIHH", data, 128, b"PE\0\0", 0x14c, 3, epoch, 0, 0, 224, 0x100)
    opt = 152
    pack_into("<H", data, opt, 0x10b)
    pack_into("<III", data, opt+28, 0x400000, 0x1000, 0x200)
    pack_into("<II", data, opt+56, 0x4000, 0x200)
    pack_into("<H", data, opt+68, 3)
    pack_into("<I", data, opt+92, 16)
    pack_into("<II", data, opt+104, 0x1000, 60)
    for i, (label, pos, length) in enumerate(((b".idata", 512, 512), (b".rsrc", 1024, 512),
                                               (b".sample", 1536, 2048))):
        pack_into("<8sIIIIIIHHI", data, opt+224+i*40, label, length, (i+1)*4096, length, pos,
                  0, 0, 0, 0, 0x40000040)
    def write(at, value):
        data[at:at+len(value)] = value
    for i, (lib, labels) in enumerate(((b"KERNEL32.dll", (b"VirtualAllocEx", b"CreateRemoteThread")),
                                       (b"WS2_32.dll", (b"connect",)))):
        start = 0x1080 + i*0x80
        pack_into("<5I", data, 512+i*20, start, 0, 0, start+24, start)
        base = start-4096 + 512
        write(base+24, lib+b"\0")
        for j, label in enumerate(labels):
            pack_into("<I", data, base+4*j, start+48+32*j)
            write(base+48+32*j, bytes(2)+label+b"\0")
    write(1024, pack("<6I", 0xfeef04bd, 0x10000, 0x10002, 0x30004, 0x10002, 0x30004))
    write(1104, "CompanyName\0".encode("utf-16le"))
    write(1128, "ForenDock Lab\0".encode("utf-16le"))
    write(1536, hashlib.shake_256(b"synthetic histogram").digest(2048))
    return bytes(data)


def elf_sample():
    from struct import pack_into
    names = b"\0.shstrtab\0.dynstr\0.dynamic\0.dynsym\0"
    strings = b"\0libc.so.6\0puts\0"
    data = bytearray(256+64*5)
    data[:16] = b"\x7fELF\x02\x01\x01" + bytes(9)
    pack_into("<HHIQQQIHHHHHH", data, 16, 1, 62, 1, 0, 0, 256, 0, 64, 0, 0, 64, 5, 1)
    sections = [(b".shstrtab", 3, 64, names, 0, 0), (b".dynstr", 3, 112, strings, 0, 0),
                (b".dynamic", 6, 144, pack("<QQQQ", 1, 1, 0, 0), 2, 16),
                (b".dynsym", 11, 176, bytes(24)+pack("<IBBHQQ", 11, 0, 0, 0, 0, 0), 2, 24)]
    for i, (name, typ, offset, raw, link, stride) in enumerate(sections, 1):
        data[offset:offset+len(raw)] = raw
        pack_into("<IIQQQQIIQQ", data, 256+64*i, names.index(name), typ, 0, 0, offset,
                  len(raw), link, 0, 1, stride)
    return bytes(data)


def dex_sample():
    from struct import pack_into
    import zlib
    text = b"https://billing.example.test/v1"
    raw = bytearray(116) + bytes([len(text)]) + text + b"\0"
    raw[:8] = b"dex\n035\0"
    pack_into("<III", raw, 32, len(raw), 112, 0x12345678)
    pack_into("<II", raw, 56, 1, 112)
    pack_into("<III", raw, 104, len(raw)-116, 116, 116)
    raw[12:32] = hashlib.sha1(raw[32:], usedforsecurity=False).digest()
    pack_into("<I", raw, 8, zlib.adler32(raw[12:]))
    return bytes(raw)


def programs(epoch):
    return {"program/sample.exe": pe_sample(epoch), "program/sample.elf": elf_sample(),
            "program/classes.dex": dex_sample()}


def vehicle():
    matrix = """VERSION "Synthetic offline vehicle"
NS_ :
BS_:
BU_: Lab
BO_ 256 Motion: 8 Lab
 SG_ Speed : 0|16@1+ (0.01,0) [0|200] "km/h" Lab
 SG_ Brake : 16|1@1+ (1,0) [0|1] "bool" Lab
 SG_ Steering : 31|16@0- (0.1,0) [-180|180] "deg" Lab
 SG_ Impact : 40|1@1+ (1,0) [0|1] "bool" Lab
"""
    rows = []
    for sec, speed in enumerate((65, 62, 57, 44, 20, 3, 0, 0)):
        data = pack("<HB", speed*100, int(sec >= 2)) + pack(">h", (sec-3)*25)
        data += bytes([int(sec == 5), 0, 0])
        rows.append((sec, "100", data))
        if sec == 4:
            rows.append((4.001, "100", pack("<H", 19000)+data[2:]))
            rows.append((4.002, "777", bytes(8)))
    asc, dump, csv = ["base hex timestamps absolute"], [], ["time,channel,id,data"]
    for ts, id, data in rows:
        asc.append(f"{ts:.3f} 1 {id} Rx d 8 {data.hex(' ').upper()}")
        dump.append(f"({ts:.3f}) can0 {id}#{data.hex().upper()}")
        csv.append(f"{ts:.3f},can0,{id},{data.hex()}")
    return {"vehicle/tbox.json": json.dumps({"vin": "LFDTESTA0RA000017",
                                            "tsp": "https://tsp.example.test:8443",
                                            "proxy": "http://relay.example.test:8080"}),
            "vehicle/lab.dbc": matrix, "vehicle/drive.asc": "\n".join(asc)+"\n",
            "vehicle/drive.candump": "\n".join(dump)+"\n", "vehicle/drive.csv": "\n".join(csv)+"\n"}


def c2pa_sample():
    """Unsigned, structural JUMBF with claim and action data. Never a trust fixture."""
    def box(typ, body):
        return pack(">I", len(body)+8)+typ+body

    def superbox(code, label, content):
        uid = code + bytes.fromhex("00110010800000aa00389b71")
        return box(b"jumb", box(b"jumd", uid + b"\x03" + label.encode() + b"\0") + content)

    def cbor_text(value):
        data = value.encode()
        return (bytes([0x60+len(data)]) if len(data) < 24 else bytes([0x78, len(data)])) + data

    claim = (b"\xa2" + cbor_text("claim_generator")+cbor_text("ForenDock Fixture")
             + cbor_text("dc:title")+cbor_text("Unsigned sample"))
    actions = {"actions": [{"action": "c2pa.created", "softwareAgent": "ComfyUI",
                            "digitalSourceType": "trainedAlgorithmicMedia", "when": "2099-01-01T00:00:00Z"},
                           {"action": "c2pa.edited", "softwareAgent": "Local fixture writer"}]}
    assertions = superbox(b"c2as", "c2pa.assertions",
                          superbox(b"json", "c2pa.actions", box(b"json", json.dumps(actions).encode())))
    content = assertions + superbox(b"c2cl", "c2pa.claim", box(b"cbor", claim))
    return superbox(b"c2pa", "c2pa", superbox(b"c2ma", "urn:uuid:00000000-0000-4000-8000-000000000017", content))


def media_samples(exif, jpeg):
    import zlib

    def chunk(typ, data):
        return pack(">I", len(data))+typ+data+pack(">I", zlib.crc32(typ+data))

    xmp = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
           b'xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:demo="urn:fd:demo">'
           b'<rdf:RDF><rdf:Description xmp:CreatorTool="ComfyUI" xmp:CreateDate="2099-01-01T00:00:00Z" '
           b'demo:AIGC="synthetic"/></rdf:RDF></x:xmpmeta>')
    pixels = bytearray()
    for y in range(64):
        pixels.append(0)
        for x in range(64):
            special = 32 <= x < 40 and 24 <= y < 32
            pixels.append((255 if (x+y)%2 else 0) if special else (x+y)//2)
    workflow = json.dumps({"7": {"class_type": "KSampler", "inputs": {"steps": 18}}}).encode()
    tagged = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", 64, 64, 8, 0, 0, 0, 0))
              + chunk(b"eXIf", exif[6:].replace(b"2024:01:01", b"2099:01:01"))
              + chunk(b"iTXt", b"XML:com.adobe.xmp" + bytes(5) + xmp)
              + chunk(b"iTXt", b"Description\0\0\0zh-CN\0" + "说明\0  西区观测站\r\n留样 17  ".encode())
              + chunk(b"zTXt", b"Description\0\0" + zlib.compress(b"  Station 17  "))
              + chunk(b"tEXt", b"parameters\0Fixture\nSteps: 18, Sampler: Euler, CFG scale: 6, Seed: 17")
              + chunk(b"iTXt", b"workflow\0\x01\0\0\0" + zlib.compress(workflow))
              + chunk(b"caBX", c2pa_sample()) + chunk(b"IDAT", zlib.compress(pixels))
              + chunk(b"IEND", b""))
    iptc = b"Photoshop 3.0\0" + b"8BIM\x04\x04\0\0" + pack(">I", 10) + b"\x1c\x02\x50\0\x05FDLab"
    labeled = jpeg[:2] + b"\xff\xed" + pack(">H", len(iptc)+2) + iptc + jpeg[2:]
    pcm = b"".join(pack("<h", (i%32-16)*700) for i in range(8000))
    body = (b"WAVEfmt " + pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16)
            + b"data" + pack("<I", len(pcm))+pcm)
    return {"media/declared-photo.jpg": tagged, "media/iptc.jpg": labeled,
            "media/voice.wav": b"RIFF" + pack("<I", len(body)) + body + b"NOTE"}
