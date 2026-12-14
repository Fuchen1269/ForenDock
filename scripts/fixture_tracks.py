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
        "computer/ops/demo.xsh": b"[CONNECTION]\nHost=192.0.2.10\nPort=2201\nProtocol=SSH\n",
        "computer/ops/demo_connect_config.json": b'{"host":"files.example.test","port":2202}',
        "computer/ops/demo.ncx": b'<Connections><Connection Host="db.example.test" Port="3306"/></Connections>',
        "computer/ops/data-sources.json": b'{"connections":{"sample":{"configuration":{"host":"ds.example.test","port":"5432"}}}}',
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
    items = {**computers(epoch, png), **mobile_files(), **servers()}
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
        "server/vLLM/.env": b"SERVED_MODEL_NAME=westlake-mini\nPORT=8000\n",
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
