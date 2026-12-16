"""Exercise the real desktop server against Python IPC, without relying on a browser profile."""
import http.client
import json
import secrets
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from forendock.ipc import LocalServer
from forendock.project_hub import ProjectHub
from forendock.protocol import encode
from forendock.workspace import digest
from scripts.build_native import PREVIEW
from scripts.gen_fixtures import OUTPUT


class DesktopNative(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.hub = ProjectHub(self.tmp/"cases", watch=False)
        self.addCleanup(self.hub.close)
        self.server = LocalServer(self.hub).start()
        self.worker = threading.Thread(target=self.server.serve)
        self.worker.start()
        self.addCleanup(self.stop)
        self.project = self.hub.active
        dist = self.tmp/"dist"
        dist.mkdir()
        (dist/"index.html").write_text("ForenDock")
        self.proc = subprocess.Popen([PREVIEW, self.hub.root, dist, "0"], shell=False,
                                     stdout=subprocess.PIPE, stdin=subprocess.PIPE)
        self.addCleanup(self.exit)
        self.token = secrets.token_hex(32)
        self.proc.stdin.write((self.token+"\n").encode())
        self.proc.stdin.flush()
        self.origin = self.proc.stdout.readline().decode().rstrip("\n/")
        self.host = urlsplit(self.origin).netloc
        self.ws = self.hub.services[self.project].ws

    def stop(self):
        self.server.stop()
        self.worker.join(timeout=3)
        self.server.close()

    def exit(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
            self.fail("preview remained running after EOF")
        finally:
            self.proc.stdout.close()

    def request(self, path, data=None, status=200, headers=None):
        conn = http.client.HTTPConnection(self.host, timeout=6)
        try:
            options = {"Origin": self.origin, "X-ForenDock": self.token,
                       "Content-Type": "application/json", **(headers or {})}
            conn.request("POST" if data is not None else "GET", path, encode(data) if data is not None else None,
                         headers=options)
            with conn.getresponse() as response:
                raw = response.read()
            self.assertEqual(response.status, status, raw[:240])
            self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            if response.getheader("Content-Type").startswith("application/json"):
                return json.loads(raw)
            return raw
        finally:
            conn.close()

    def test_auth_session_and_stale_project(self):
        self.assertEqual(self.request("/"), b"ForenDock")
        self.request("/../cases/projects.json", status=400)
        req = {"method": "case.status", "params": {}}
        for headers in ({"Origin": "https://other.invalid"}, {"X-ForenDock": "incorrect"}, {"Host": "localhost"}):
            self.request("/rpc", req, 403, headers)
        self.assertEqual(self.request("/rpc", req)["data"]["project"], self.project)
        self.request("/rpc", {"method": "project.create", "params": {"name": "未绑定"}}, 400)
        self.hub.create("第二案")
        self.request("/rpc", {**req, "project": self.project}, 400)

    def test_rejected_requests_keep_response(self):
        data = {"method": "case.status", "params": {"note": "x"*8192}}
        for _ in range(16):
            reply = self.request("/rpc", data, 403, {"X-ForenDock": "invalid"})
            self.assertIn("本机工作台连接无效", reply["message"])

    def test_locate_line(self):
        path = self.tmp/"rows.txt"
        path.write_bytes(b"first\r\n"+b"x"*67000+b"\nlast")
        req = {"project": self.project, "uri": self.ws.register(path, kind="text")["uri"], "line": 3}
        pos = self.request("/locate", req)
        self.assertEqual(pos, {"offset": 67008, "encoding": "utf-8"})
        self.assertEqual(self.request("/window", {**req, **pos}), b"last")
        self.request("/locate", {**req, "line": 4}, 400)
        self.request("/locate", {**req, "project": ""}, 400)

    def test_type_and_byte_windows_survive_malformed_text(self):
        import sqlite3
        path = self.tmp/"cells"
        db = sqlite3.connect(path)
        value = b"\0\xff"*30000
        with db:
            db.execute('CREATE TABLE "session"("token", "ñ", "n", "var", "null")')
            db.execute("INSERT INTO session VALUES(?,CAST(x'80ff' AS TEXT),?,?,NULL)",
                       (value, 2**63-1, "案"*2000))
        db.close()
        sha = digest(path)
        req = {"project": self.project, "uri": self.ws.register(path, kind="sqlite")["uri"],
               "table": "session"}
        data = self.request("/table", req)
        self.assertEqual(data["types"][0], ["BLOB", "TEXT_INVALID", "INTEGER", "TEXT", "NULL"])
        self.assertEqual(data["rows"][0][2], str(2**63-1))
        for column, expected in ((0, value), (1, bytes.fromhex("80ff")), (3, ("案"*2000).encode())):
            chunks, start = [], 0
            while start is not None:
                part = self.request("/table", dict(req, column=column, start=start))
                self.assertEqual(part["size"], len(expected))
                chunks.append(bytes.fromhex(part["hex"]))
                start = part["next"]
            self.assertEqual(b"".join(chunks), expected)
        for opts in ({"column": 5}, {"column": 1, "start": 3}, {"column": 2}, {"column": 3, "offset": 1}):
            self.request("/table", {**req, **opts}, 400)
        self.assertEqual(digest(path), sha)

    def test_read_committed_wal_image_from_native_table(self):
        from tests.test_sql_snapshots import four
        from tests.s15_cases import identity
        path = four(self.tmp)
        wal = path.with_suffix(".db-wal")
        refs = identity(path), identity(wal)
        service = self.hub.services[self.project]
        service.engine.submit(self.tmp/"src", wait=True)
        uri = next(row["uri"] for row in self.ws.nodes()["data"]["items"] if row["name"] == path.name)
        args = dict(project=self.project, uri=uri, table="messages_v2")
        self.assertEqual(self.request("/table", args)["rows"][0][2], "修改版")
        selected = self.request("/table", dict(args, commit=2))
        self.assertEqual((selected["rows"][0][2], len(selected["rows"])), ("初稿", 2))
        self.request("/table", dict(args, commit=5), 400)
        self.assertEqual((identity(path), identity(wal)), refs)

    def test_direct_window_image_and_table(self):
        metrics = self.ws.register(OUTPUT/"sample/metrics.sqlite", kind="sqlite")["uri"]
        page = self.request("/table", {"project": self.project, "uri": metrics, "table": "session_stats"})
        self.assertEqual(page["columns"], ["file_hash", "token_count", '分词 "结果"'])
        self.assertEqual(page["rows"][0][2], "文"*899+"末尾校验 🧭")
        image = OUTPUT/"sample/label.jpg"
        uri = self.ws.register(image, kind="jpeg")["uri"]
        req = {"project": self.project, "uri": uri}
        self.assertEqual(self.request("/window", {**req, "offset": 8}), image.read_bytes()[8:4104])
        self.assertEqual(self.request("/image", req), image.read_bytes())
        self.request("/window", {**req, "length": 65537}, 400)
        self.request("/window", {"project": self.project, "path": str(image)}, 400)
        path = self.tmp/"流水 ?#%.db"
        shutil.copyfile(OUTPUT/"sample/ledger.sqlite", path)
        sha = digest(path)
        req = {**req, "uri": self.ws.register(path, kind="sqlite")["uri"], "table": "transfers",
               "limit": 1, "offset": 2}
        page = self.request("/table", req)
        self.assertEqual(page["next"], 3)
        self.assertEqual(page["rows"][0][2], "-10")
        self.assertEqual(len(page["columns"]), 6)
        self.assertEqual(digest(path), sha)
        self.request("/image", req, 400)
        self.request("/table", {**req, "table": "sqlite_schema"}, 400)
        self.assertFalse(Path(str(path)+"-shm").exists())
        Path(str(path)+"-wal").write_bytes(b"active")
        self.request("/table", req, 400)
        path.write_bytes(b"changed fixture")
        self.request("/window", req, 400)

    def test_native_wide_table_and_long_quoted_name(self):
        import sqlite3
        from tests.s15_cases import identity
        from tests.test_sql_shape import shape
        with sqlite3.connect(":memory:") as db:
            count=db.getlimit(sqlite3.SQLITE_LIMIT_COLUMN)
        db.close()
        path=self.tmp/"shape"
        name='展"示 '+("表"*430)
        shape(path,count,name)
        before=identity(path)
        req=dict(project=self.project,uri=self.ws.register(path,kind="sqlite")["uri"],table=name)
        data=self.request("/table",req)
        self.assertEqual(len(data["columns"]),count)
        self.assertEqual(data["columns"][-1],'末尾 "内容')
        self.assertEqual((data["rows"][0][0],data["rows"][0][-1]),("-2","尾端原文"))
        window=self.request("/table",dict(req,column=count-1,start=0))
        self.assertEqual(bytes.fromhex(window["hex"]),"尾端原文".encode())
        self.assertEqual(identity(path),before)

    def test_native_projection_by_snapshot_table_index(self):
        import sqlite3
        from contextlib import closing
        from tests.s15_cases import identity
        path=self.tmp/"table-index"
        names=["", '长"\n'*2761, "普通表"]
        with closing(sqlite3.connect(path)) as db,db:
            for name in names:
                quote='"'+name.replace('"','""')+'"'
                db.execute(f'CREATE TABLE {quote}("" TEXT, tag)')
                db.execute(f"INSERT INTO {quote} VALUES(?,?)",("首列",name))
        before=identity(path)
        req=dict(project=self.project,uri=self.ws.register(path,kind="sqlite")["uri"])
        for index,name in enumerate(sorted(names)):
            data=self.request("/table",dict(req,table_index=index))
            self.assertEqual(data["columns"],["","tag"])
            self.assertEqual(data["rows"][0][0],"首列")
            first=self.request("/table",dict(req,table_index=index,column=1,start=0))
            self.assertEqual(first["size"],len(name.encode()))
            self.assertTrue(name.encode().startswith(bytes.fromhex(first["hex"])))
        self.request("/table",dict(req,table_index=3),400)
        self.request("/table",dict(req,table_index=0,table="普通表"),400)
        self.assertEqual(identity(path),before)

    def test_native_incremental_blobs_keep_other_fields_and_following_rows(self):
        import sqlite3
        from contextlib import closing
        from tests.s15_cases import identity
        path=self.tmp/"giant"
        length=65*1024**2+17
        with closing(sqlite3.connect(path)) as db,db:
            db.execute('CREATE TABLE "表""号"(rowid TEXT, k INTEGER PRIMARY KEY, "大字段" BLOB, note, z, r)')
            db.execute('INSERT INTO "表""号" VALUES("号一",-20,?,NULL,"串",2.5)',(b"hi",))
            db.execute('INSERT INTO "表""号" VALUES("号二",?,zeroblob(?),"注二",NULL,1.25)',(-15,length))
            db.execute('INSERT INTO "表""号" VALUES("号三",1,x\'00\',NULL,"尾行",3)')
            with db.blobopen('表"号',"大字段",-15) as blob:
                blob.seek(length-7)
                blob.write(b"abcdefg")
        before=identity(path)
        req=dict(project=self.project,uri=self.ws.register(path,kind="sqlite")["uri"],table_index=0)
        page=self.request("/table",req)
        self.assertEqual([x[0] for x in page["rows"]],["号一","号二","号三"])
        self.assertEqual(page["rows"][1],["号二","-15",f"BLOB · {length} B","注二",None,"1.25"])
        self.assertEqual(page["types"][1],["TEXT","INTEGER","BLOB","TEXT","NULL","REAL"])
        self.assertEqual(page["rows"][-1][4],"尾行")
        self.assertIn(dict(row=1,column=2,size=length),page["fields"])
        tail=self.request("/table",dict(req,offset=1,column=2,start=length-7))
        self.assertEqual((tail["hex"],tail["size"],tail["next"]),("61626364656667",length,None))
        self.request("/table",dict(req,offset=1,column=2,start=length+1),400)
        self.assertEqual(identity(path),before)

    def test_native_incremental_text_in_database_encoding(self):
        import sqlite3
        from contextlib import closing
        from tests.s15_cases import identity
        path=self.tmp/"word"
        text=("核"*2047+"😀")*1290+"边界复核"
        raw=text.encode("utf-16le")
        with closing(sqlite3.connect(path)) as db,db:
            db.execute("PRAGMA encoding='UTF-16le'")
            db.execute("CREATE TABLE t(body, extra)")
            db.execute("INSERT INTO t VALUES(?,?)",(text,"随附内容"))
        before=identity(path)
        req=dict(project=self.project,uri=self.ws.register(path,kind="sqlite")["uri"],table_index=0)
        page=self.request("/table",req)
        self.assertEqual(page["rows"][0], [f"TEXT · {len(raw)} B","随附内容"])
        first=self.request("/table",dict(req,column=0,start=0))
        self.assertEqual((first["next"],first["text"],first["encoding"]),(4094,"核"*2047,"UTF-16le"))
        next_part=self.request("/table",dict(req,column=0,start=first["next"]))
        self.assertTrue(next_part["text"].startswith("😀"))
        self.assertEqual(bytes.fromhex(first["hex"]+next_part["hex"]),raw[:next_part["next"]])
        tail=self.request("/table",dict(req,column=0,start=len(raw)-8))
        self.assertEqual((tail["text"],tail["next"]),("边界复核",None))
        self.assertEqual(identity(path),before)

    def test_native_index_btree_order_and_deferred_window(self):
        from tests.test_sql_index_cells import create
        from tests.s15_cases import identity
        path=self.tmp/"index-record"
        body,payload=create(path)
        before=identity(path)
        req=dict(project=self.project,uri=self.ws.register(path,kind="sqlite")["uri"],table_index=0)
        page=self.request("/table",dict(req,limit=3))
        self.assertEqual([r[1] for r in page["rows"]],["10","-3","21"])
        self.assertEqual(page["rows"][1][3:],["Y","同一行","450"])
        self.assertEqual(page["next"],3)
        for index,expected in [(0,body.encode()),(2,payload)]:
            window=self.request("/table",dict(req,offset=1,column=index,start=0))
            self.assertTrue(window["requires_extraction"])
            self.assertNotIn("hex",window)
            receipt=self.hub.services[self.project].call("sql.extract",dict(
                uri=req["uri"],table_index=0,line=2,column_index=index))["data"]
            self.assertEqual(self.ws.resolve(receipt["uri"]).read_bytes(),expected)
        self.assertEqual(identity(path),before)
