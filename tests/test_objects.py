"""G22. Wire grammar is a hypothesis. Check physical offsets, partial prefixes and source identity."""
import hashlib
import json
import plistlib
import random
import sqlite3
import struct
from contextlib import closing
from unittest.mock import patch

from forendock.native.archives import pool_strings,manifest
from forendock.native.objects import MAX_BYTES,decode
from forendock.protocol import Fault,encode
from scripts.gen_fixtures import g22_storage
from tests.device_cases import DeviceCase
from tests.kv_cases import batch,log,var

WIRE = bytes.fromhex("089601")+b"\x11"+struct.pack("<Q",2**60+1)+bytes.fromhex("1a0208032203ff00ff")


def sample_axml(word,extra=True):
    def size(n):
        return bytes([n]) if n<128 else bytes([128+(n>>8),n&255])
    data=bytearray()
    positions = []
    for s in ("manifest","package","org.lesson",word):
        positions.append(len(data))
        raw=s.encode()
        data.extend(size(len(s.encode("utf-16le"))//2)+size(len(raw))+raw+b"\0")
    pool = struct.pack("<HH10I",1,28,44+len(data),4,0,256,44,0,*positions)+data
    node = (struct.pack("<HHIII",0x102,16,56,1,0xffffffff)+struct.pack("<II6H",0xffffffff,0,20,20,1,0,0,0)
             +struct.pack("<IIIHBBI",0xffffffff,1,2,8,0,3,2))
    end = struct.pack("<HHIIIII",0x103,16,24,2,0xffffffff,0xffffffff,0)
    body = pool+node+end+(struct.pack("<HHI",0x207,8,8) if extra else b"")
    return pool,struct.pack("<HHI",3,8,len(body)+8)+body


def bson(entries):
    return struct.pack("<i",5+len(entries))+entries+b"\0"


def utf(s):
    raw=s.encode()
    return struct.pack(">H",len(raw))+raw


class ObjectTests(DeviceCase):
    def test_protobuf_wire_nested_range_unknown_tag_prefix_and_limits(self):
        data = decode(WIRE,base=65)
        self.assertEqual((data["codec"],data["state"]),("protobuf","PARSED"))
        a,b,c,d,e = data["nodes"]
        self.assertEqual((a["value"],b["value"]),(150,2**60+1))
        self.assertEqual((d["offset"],d["end"]),(79,81))
        self.assertEqual(d["parent"],c["id"])
        self.assertTrue(d["candidate"])
        self.assertEqual(e["hex"],"ff00ff")
        truncated = decode(WIRE+b"\x3a\x10x","protobuf",base=10)
        self.assertEqual(truncated["state"],"PARTIAL")
        self.assertEqual(truncated["issue"]["unread_range"],[10+len(WIRE),13+len(WIRE)])
        self.assertEqual(decode(b"\x0f","protobuf")["state"],"UNPARSED")
        self.assertEqual(decode(b"\x08"+b"\xff"*12,"protobuf")["state"],"UNPARSED")
        nested=b"\x08\x01"
        for _ in range(37):
            nested=b"\x0a"+var(len(nested))+nested
        self.assertEqual(decode(nested,"protobuf")["state"],"PARTIAL")
        with self.assertRaises(Fault):
            decode(bytes(MAX_BYTES+1),"protobuf")

    def test_msgpack_cbor_ambiguity_and_unknown_extension(self):
        same = decode(b"\x80")
        self.assertEqual((same["state"],same["candidates"]),("REVIEW",["msgpack","cbor"]))
        payload = b"\x82\xa1X\x92\xcf"+struct.pack(">Q",2**63+199)+b"\xc3\xa1X\xd4\x7fZ"
        m = decode(payload,"msgpack")
        self.assertEqual(m["state"],"PARTIAL")
        self.assertEqual([r["text"] for r in m["nodes"] if r.get("role")=="key"],["X","X"])
        self.assertEqual(m["nodes"][3]["value"],2**63+199)
        self.assertEqual(m["nodes"][-1]["extension"],127)
        self.assertEqual(m["nodes"][-1]["hex"],"5a")
        c = decode(bytes.fromhex("bf6161 9f 01 21 f93c00 ff 6162 5f 4200ff 4102 ff ff"),"cbor")
        self.assertEqual((c["state"],c["nodes"][0]["count"]),("PARSED",2))
        self.assertEqual(c["nodes"][4]["value"],-2)
        self.assertEqual(c["nodes"][5]["value"],1.0)
        self.assertEqual(c["nodes"][-2]["hex"],"00ff")
        for codec,raw in (("msgpack",b"\xc1"),("msgpack",b"\xdb"+b"\xff"*4),
                          ("cbor",b"\x1f"),("cbor",b"\x7f\x01\xff"),("cbor",b"\x81"*65+b"x")):
            self.assertNotEqual(decode(raw,codec)["state"],"PARSED")
        self.assertEqual(decode(b"\x62\xff\xff","cbor")["unknown"],1)

    def test_bson_typed_repeated_keys_unknown_and_invalid_size(self):
        raw = bson(b"\x12id\0"+struct.pack("<q",2**60+77)+b"\x08id\0\x01\x03nested\0"+
                   bson(b"\x02title\0"+struct.pack("<i",7)+"春秋".encode()+b"\0")+
                   b"\x05blob\0\x03\0\0\0\0\xff\0\x01")
        doc = decode(raw,"bson")
        self.assertEqual(doc["state"],"PARSED")
        self.assertEqual([r["value"] for r in doc["nodes"] if r.get("key")=="id"],[2**60+77,True])
        self.assertEqual(doc["nodes"][-2]["text"],"春秋")
        self.assertEqual(doc["nodes"][-1]["hex"],"ff0001")
        self.assertEqual(decode(raw[:-1],"bson")["state"],"UNPARSED")
        part = decode(bson(b"\x10a\0\x01\x00\x00\x00\x42x\0"),"bson")
        self.assertEqual(part["state"],"PARTIAL")
        self.assertIn("66",part["issue"]["reason"])

    def test_static_serialization_references_reset_and_byte_array(self):
        stream = bytes.fromhex("aced0005")
        descriptor = b"\x72"+utf("Course")+struct.pack(">qBH",11,2,2)+b"I"+utf("year")+b"L"+utf("title")
        descriptor += b"\x74"+utf("Ljava/lang/String;")+b"\x78\x70"
        obj = stream+b"\x73"+descriptor+struct.pack(">I",2019)+b"\x74"+utf("课程")+bytes.fromhex("71007e0002")
        tree = decode(obj)
        self.assertEqual(tree["state"],"PARSED")
        self.assertEqual(tree["nodes"][-1]["target"],1)
        self.assertEqual(tree["nodes"][-2]["text"],"课程")
        self.assertEqual(tree["nodes"][-3]["value"],2019)
        sample = bytes.fromhex("aced0005757200025b42acf317f8060854e0020000787000000003010203")
        self.assertEqual(decode(sample)["nodes"][1]["hex"],"010203")
        self.assertEqual(decode(stream+bytes.fromhex("740002c080"))["nodes"][1]["text"],"\0")
        self.assertEqual(decode(stream+bytes.fromhex("740001417971007e0000"))["state"],"PARTIAL")
        self.assertEqual(decode(b"\xac\xed\0\6","java")["state"],"UNPARSED")
        self.assertEqual(decode(obj[:-1],"java")["state"],"PARTIAL")
        self.assertNotEqual(decode(stream+b"\x7c"+b"\xff"*8,"java")["state"],"PARSED")

    def test_axml_long_strings_references_unknown_chunk_and_truncation(self):
        word = "结构"*900
        pool,raw = sample_axml(word)
        self.assertEqual(pool_strings(pool)[3],word)
        self.assertEqual(manifest(raw)["package"],"org.lesson")
        doc = decode(raw)
        self.assertEqual((doc["state"],doc["unknown"]),("PARTIAL",1))
        item, = [i for i in doc["nodes"] if i.get("characters")==len(word)]
        self.assertFalse(item["text_complete"])
        a,b=item["payload_range"]
        self.assertEqual(raw[a:b].decode(),word)
        attr, = [i for i in doc["nodes"] if i["type"]=="attribute"]
        self.assertEqual((attr["name"],attr["string_value"]),("package","org.lesson"))
        self.assertEqual(doc["nodes"][-1]["type"],"unknown_chunk")
        self.assertEqual(decode(sample_axml("ok",False)[1])["state"],"PARSED")
        self.assertEqual(decode(raw[:-1])["state"],"UNPARSED")
        with self.assertRaises(Fault):
            pool_strings(pool[:-1])

    def test_layout_partial_length_byte_order_and_invalid_reference(self):
        layout = dict(version=1,order="little",fields=[dict(type="u16",name="长度"),
                 dict(name="标题",type="utf8",length_from="长度"),dict(name="日期",type="i32",order="big")])
        raw = b"\x03\0"+"书".encode()+b"\xff\xff\xff\xfd"
        items=decode(raw,"layout",layout=layout)["nodes"]
        self.assertEqual((items[0]["value"],items[1]["text"],items[2]["value"]),(3,"书",-3))
        self.assertEqual(decode(raw[:5],"layout",layout=layout)["state"],"PARTIAL")
        self.assertEqual(decode(raw+b"\0","layout",layout=layout)["issue"]["offset"],len(raw))
        for malformed in (dict(layout,version=2),dict(layout,fields=[layout["fields"][1]]),
                          dict(layout,fields=[dict(name="x",type="code")])):
            with self.assertRaises(Fault):
                decode(raw,"layout",layout=malformed)

    def test_paged_source_windows_raw_sqlite_blob_and_mobile_binary_locator(self):
        self.file("deviceB/android/document.bin",b"ABC"+WIRE+b"trailing")
        self.database("deviceB/android/unknown.sqlitedb",f"""
            CREATE TABLE things(k INTEGER PRIMARY KEY, title, payload);
            INSERT INTO things VALUES(81,'invalid text',X'{WIRE.hex()}');""")
        self.file("deviceB/android/leveldb/000001.log",log(batch(2,[(b"message",WIRE)])))
        self.file("deviceB/android/many.pb",b"\x08\x01"*301)
        self.submit()
        uri = {n["name"]:n["uri"] for n in self.ws.db.execute("SELECT * FROM nodes WHERE is_current=1")}
        method = "analysis.structure"
        selected = dict(uri=uri["document.bin"],offset=3,length=len(WIRE))
        source,*data = self.rows(method,**selected)
        self.assertEqual(source["selection_sha256"],hashlib.sha256(WIRE).hexdigest())
        self.assertEqual(data[0]["offset"],3)
        self.assertFalse(self.call(method,**selected)["whole_source"])
        cell = dict(uri=uri["unknown.sqlitedb"],table="things",line=1,column="payload")
        header,*items = self.rows(method,**cell)
        self.assertEqual(header["proof"]["key"],{"k":81})
        self.assertEqual(header["proof"]["snapshot"]["commit_index"],0)
        self.assertEqual((items[0]["offset"],items[0]["value"]),(0,150))
        event, = self.events("storage_put")
        blob = dict(uri=event["uri"],run_id=event["run_id"],obs_id=event["obs_id"],column="value")
        summary,*fields = self.rows(method,**blob)
        self.assertEqual(summary["blob_sha256"],header["blob_sha256"])
        self.assertEqual(items,fields)
        for args in (dict(cell,column="title"),dict(cell,line=0),dict(cell,commit=1),dict(blob,obs_id="not-there"),
                     dict(blob,uri=cell["uri"]),dict(selected,length=9000),dict(uri=uri["document.bin"],column="payload")):
            with self.assertRaises(Fault):
                self.call(method,**args)
        from forendock.structure import decode as real
        with patch("forendock.structure.decode",wraps=real) as capture:
            rows = self.rows(method,uri=uri["many.pb"],codec="protobuf")
            self.assertEqual(capture.call_count,1)
        self.assertEqual([r["offset"] for r in rows[1:]],list(range(0,602,2)))

    def test_import_signed_renamed_objects_with_unread_ranges_and_suffix_interference(self):
        self.file("deviceB/renamed.dat",b"\xac\xed\x00\x05\x74"+utf("值"))
        self.file("deviceB/truncated.ser",b"\xac\xed\x00\x04")
        self.file("deviceB/suffix.PB",WIRE+b"\0")
        self.file("deviceB/manifest.ser",sample_axml("清单")[1])
        self.file("deviceB/whole.bin",WIRE)
        self.file("deviceB/more.cbor",b"\x01"+bytes(MAX_BYTES))
        self.submit()
        events = {e["relative"].split("/")[-1]:e for e in self.events("binary_structure")}
        self.assertEqual(set(events),{"renamed.dat","truncated.ser","suffix.PB","manifest.ser","more.cbor"})
        for name,row in events.items():
            record = self.record(row)
            self.assertEqual(record["evidence_state"],"STRUCTURE_ONLY")
            self.assertIsNone(record.get("body_text"))
            fields = record["fields"]
            replay = self.call("analysis.structure",uri=row["uri"],codec=fields["codec"])
            for key in ("codec","state","range","node_count","unknown","issue"):
                self.assertEqual(fields[key],replay[key])
            self.assertEqual(bool(self.details(row,"unknowns")),name!="renamed.dat")
        self.assertEqual(self.record(events["manifest.ser"])["fields"]["codec"],"axml")
        self.assertEqual(self.record(events["more.cbor"])["fields"]["outside_selection"],[MAX_BYTES,MAX_BYTES+1])
        self.assertEqual(self.record(events["suffix.PB"])["fields"]["issue"]["offset"],len(WIRE))

    def test_snapshot_bound_blob_cache_rechecks_inputs_after_late_wal(self):
        writer = self.base/"live.sql"
        with closing(sqlite3.connect(writer)) as db:
            db.execute("CREATE TABLE storage(id INTEGER PRIMARY KEY,payload)")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            with db:
                db.execute("INSERT INTO storage VALUES(20,?)",(WIRE,))
            with db:
                db.execute("UPDATE storage SET payload=?",(b"\x08\x02",))
            data = self.file("deviceB/android/renamed",writer.read_bytes())
            wal = writer.with_name("live.sql-wal").read_bytes()
        self.submit()
        uri, = self.ws.db.execute("SELECT uri FROM nodes WHERE name='renamed'").fetchone()
        method = "analysis.structure"
        q = dict(uri=uri,table="storage",column="payload",line=1,codec="protobuf")
        with self.assertRaises(Fault):
            self.call(method,**q)
        log = self.file("deviceB/android/renamed-wal",wal)
        self.call("case.import",path=str(log),wait=True)
        current = self.rows(method,**q)
        self.assertEqual(current[1]["value"],2)
        old = self.rows(method,**q,commit=1)
        self.assertEqual(old[1]["value"],150)
        self.assertEqual(old[0]["proof"]["snapshot"]["commit_index"],1)
        self.assertNotEqual(current[0]["blob_sha256"],old[0]["blob_sha256"])
        self.assertEqual(self.ws.resolve(uri),data)

    def test_structural_prefix_and_size_sweep(self):
        rng=random.Random(20261215)
        samples = {"axml":sample_axml("ok",False)[1],"protobuf":WIRE,
                   "java":b"\xac\xed\x00\x05\x74"+utf("text"),"bson":bson(b"\x02k\0\x03\0\0\0xy\0"),
                   "msgpack":b"\x82\xa1a\x01\xa1b\x92\xc2\xc3","cbor":b"\x9f\x01\x02\xff"}
        for codec,raw in samples.items():
            for n in range(len(raw)+1):
                doc=decode(raw[:n],codec,base=119)
                for item in doc["nodes"]:
                    self.assertLessEqual(119,item["offset"])
                    self.assertLessEqual(item["offset"],item["end"])
                    self.assertLessEqual(item["end"],119+n)
                encode(doc)
            for n in (0,1,2,4,8,20,64,1024):
                encode(decode(rng.randbytes(n),codec))


class NestedObjectTests(DeviceCase):
    def test_keyed_archive_wire_xml_json_sqlite_and_observation_replay(self):
        fixture = g22_storage()
        self.database("android/docs.sqlite",f"""
            CREATE TABLE notes(id INTEGER PRIMARY KEY, data BLOB);
            INSERT INTO notes VALUES(41,X'{fixture["plist"].hex()}');""")
        self.file("android/files/demo.mmkv",fixture["main"])
        self.submit()
        uri, = self.ws.db.execute("SELECT uri FROM nodes WHERE name='docs.sqlite'").fetchone()
        source,*nodes = self.rows("analysis.structure",uri=uri,table="notes",line=1,column="data")
        self.assertEqual(source["proof"]["key"],{"id":41})
        self.assertEqual(source["blob_sha256"],hashlib.sha256(fixture["plist"]).hexdigest())
        event, = [e for e in self.events("storage_put") if e.get("preview")=="archive"]
        activity,*replay = self.rows("analysis.structure",uri=event["uri"],run_id=event["run_id"],
                                     obs_id=event["obs_id"],column="value")
        self.assertEqual(activity["blob_sha256"],source["blob_sha256"])
        self.assertEqual(nodes,replay)
        self.assertEqual(nodes,self.record(event)["fields"]["value_structure"]["nodes"])
        self.assertEqual(nodes[0]["archive"]["archiver"],"NSKeyedArchiver")
        self.assertTrue(nodes[0]["archive"]["complete"])
        self.assertEqual([r["format"] for r in nodes if "format" in r],["binary","xml","json"])
        self.assertEqual(next(r["classname"] for r in nodes if "classname" in r),"NSData")
        value, = [r for r in nodes if r.get("key_path")==["page"]]
        self.assertEqual(value["value"],"0007")
        lineage = []
        node = value
        while node is not None:
            lineage.append(node)
            node = nodes[node["parent"]] if node["parent"] is not None else None
        self.assertEqual([r["type"] for r in reversed(lineage) if r["type"] in ("plist","protobuf","json")],
                         ["plist","protobuf","plist","json"])
        wire_field, = [r for r in lineage if r.get("wire_type")==2]
        self.assertEqual(wire_field["coordinates"],"container")
        self.assertNotIn("payload_range",wire_field)
        begin,end = wire_field["decoded_payload_range"]
        self.assertEqual(fixture["wire"][begin:end],fixture["xml"])

    def test_physical_spans_and_invalid_nested_objects(self):
        fixture = g22_storage()
        raw = fixture["wire"]
        result = decode(raw,"protobuf",base=811)
        self.assertEqual(result["state"],"PARSED")
        plist, = [r for r in result["nodes"] if r["type"]=="plist"]
        self.assertEqual(raw[plist["offset"]-811:plist["end"]-811],fixture["xml"])
        bad_cases = [(b"bplist99", "版本"), (fixture["plist"][:-7],"plist"),
                     (fixture["xml"][:-9],"XML"),(b'{"v":7,',"JSON"),(b'{"a":1,"a":2}',"重复键"),
                     (b'['*90+b'0'+b']'*90,"预算"),(b'{"k":"\\ud800"}',"Unicode")]
        for blob,reason in bad_cases:
            with self.subTest(reason=reason,header=blob[:10]):
                wire = b"\x08\x01\x12"+var(len(blob))+blob+b"\x18\x02"
                doc = decode(wire,"protobuf",base=19)
                self.assertEqual(doc["state"],"PARTIAL")
                self.assertEqual((doc["nodes"][0]["value"],doc["nodes"][-1]["value"]),(1,2))
                failed = doc["nodes"][1]
                self.assertIn(reason,failed["issue"])
                self.assertEqual(failed["unread_payload_range"],failed["payload_range"])
                self.assertEqual(decode(blob)["state"],"UNPARSED")
        bad = decode(bytes.fromhex("c4050a0308010f"),"msgpack",base=80)["nodes"][-1]
        self.assertTrue(bad["candidate"])
        self.assertEqual(bad["rejected_wire"]["byte_range"],[84,87])
        self.assertEqual(bad["rejected_wire"]["unread_range"],[86,87])
        self.assertIn("wire",bad["rejected_wire"]["reason"])
        rejected = decode(b"\xc7\x04\x0f{bad","msgpack")["nodes"][0]
        self.assertIn("扩展号",rejected["issue"])
        self.assertIn("JSON",rejected["issue"])

    def test_shared_layer_budget_unknown_class_and_json_number_types(self):
        raw = b'{"x":3.14150,"y":"3.14150","a":-0,"b":1234567890123456789012}'
        doc = decode(raw)
        self.assertEqual([n["type"] for n in doc["nodes"][2:]],["number","str","number","number"])
        self.assertEqual([n["value"] for n in doc["nodes"][2:]],
                         ["3.14150","3.14150","-0","1234567890123456789012"])
        for _ in range(9):
            raw = encode({"child":raw.decode()})
        deep = decode(raw)
        self.assertEqual(deep["state"],"PARTIAL")
        self.assertTrue(any("层数" in n.get("issue","") for n in deep["nodes"]))
        graph = plistlib.loads(g22_storage()["plist"])
        graph["$version"] += 1
        graph["$objects"][2]["$classname"] = "未识别类"
        graph["$objects"][1]["NS.bytes"] = b"\x08\x01\x0f"
        unknown = decode(plistlib.dumps(graph,fmt=plistlib.FMT_BINARY))
        self.assertEqual(unknown["state"],"PARTIAL")
        self.assertEqual({e["code"] for e in unknown["nodes"][0]["archive"]["unknowns"]},
                         {"unknown_version","unknown_class"})
        field, = [r for r in unknown["nodes"] if r.get("key")=="NS.bytes"]
        self.assertEqual(field["rejected_wire"]["unread_range"],[2,3])
        self.assertEqual(field["value"],"08010f")

    def test_json_prefix_wire_ambiguity_and_bounded_reassembly(self):
        for length in (91,123):
            wire = b"\x0a"+bytes([length])+b"x"*length
            self.assertEqual(decode(wire)["codec"],"protobuf")
            parent = decode(b"\xc4"+bytes([len(wire)])+wire,"msgpack",base=3)
            self.assertEqual(parent["nodes"][-1]["payload_range"],[7,7+length])
        text = "数据"*1800
        self.file("deviceA/android/sample.dat",json.dumps({"root":text},ensure_ascii=False))
        self.submit()
        uri, = self.ws.db.execute("SELECT uri FROM nodes WHERE name='sample.dat'").fetchone()
        self.assertIsNotNone(self.call("analysis.structure",uri=uri)["next"])
        rows = self.rows("analysis.structure",uri=uri,codec="json")
        self.assertEqual(rows[-1]["value"],text)

    def test_nested_prefix_and_single_byte_mutation_sweep(self):
        fixtures = g22_storage()
        rng = random.Random(20261215)
        for k,codec in (("plist","plist"),("xml","plist"),("wire","protobuf"),("json","json")):
            data = fixtures[k]
            for p in range(len(data)+1):
                for sample in (data[:p],data[:p]+rng.randbytes(1)+data[p+1:]):
                    doc = decode(sample,codec,base=101)
                    encode(doc)
                    for node in doc["nodes"]:
                        self.assertLessEqual(101,node["offset"])
                        self.assertLessEqual(node["offset"],node["end"])
                        self.assertLessEqual(node["end"],101+len(sample))
