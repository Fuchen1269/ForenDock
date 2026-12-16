"""G20/G22. Verify local storage records against independent builders and original byte ranges."""
import io
import struct
import zipfile
from unittest.mock import patch

from forendock.native import kvstore
from forendock.protocol import encode
from scripts.gen_fixtures import abx, g22_storage
from tests.device_cases import DeviceCase
from tests.kv_cases import batch,fragment,log,sst,string,var

DIR = "deviceA/data/app/el2/100/base/com.course.reader/kvstore/"


class KVStorageTests(DeviceCase):
    def test_renamed_cross_block_batch_deletion_and_json_not_active_read(self):
        seq = 2**54+11
        value = encode({"event":"open","title":"课堂记录","zero":"0001","pad":"A"*34000})
        raw = log(batch(seq,[(b"article/44",value),(b"article/44",None),(b"\x00\xff",b"\xff\x00")]))
        self.file(DIR+"no.suffix",raw)
        self.file("deviceB/android/leveldb/notes.log",b"regular text\n")
        self.submit()
        first,last = self.events("storage_put")
        gone, = self.events("storage_delete")
        self.assertEqual(self.events("verified_read_event"),[])
        self.assertEqual((first["platform"],first["user_space"],first["package"]),("harmony","ohos/100","com.course.reader"))
        decoded = self.record(first)
        self.assertEqual(bytes.fromhex(decoded["raw_fields"]["value"]["hex"]),value)
        self.assertEqual(decoded["fields"]["value_json"]["zero"],"0001")
        self.assertEqual(decoded["fields"]["declared_action"],"open")
        self.assertEqual(decoded["fields"]["sequence"],seq)
        self.assertEqual(decoded["fields"]["fragments"],2)
        self.assertFalse(decoded["fields"]["current_state_known"])
        self.assertEqual(b"".join(raw[a:b] for a,b in first["locator"]["value_ranges"]),value)
        self.assertEqual(len(first["locator"]["value_ranges"]),2)
        self.assertEqual(self.record(gone)["fields"]["sequence"],seq+1)
        self.assertIsNone(self.record(gone)["raw_fields"]["value"])
        self.assertEqual(self.record(last)["raw_fields"]["key"]["hex"],"00ff")
        self.assertEqual(self.submit()["cached"],2)

    def test_corrupt_fragment_truncated_data_or_unknown_operation_preserve_neighbors(self):
        bad = bytearray(log(batch(3,[(b"wrong",b"xx")])))
        bad[0]^=0x55
        incomplete = struct.pack("<QI",12,2)+b"\x01"+string(b"one")+string(b"known")+b"\x07Z"
        short = log(batch(6,[(b"last",b"ok")]))[:-1]
        self.file(DIR+"000001.log",bytes(bad)+log(batch(5,[(b"next",b"fine")]))+log(incomplete)+short)
        self.file(DIR+"000002.log",fragment(4,b"out of order"))
        self.file(DIR+"000003.log",fragment(2,b"missing end"))
        self.file(DIR+"000004.log",log(struct.pack("<QI",18,2**32-1)))
        self.file(DIR+"000005.log",b"")
        self.submit()
        entries = self.events("storage_put")
        self.assertEqual([r["preview"] for r in entries],["next","one"])
        self.assertEqual([r["status"] for r in entries],["present","partial"])
        issues = self.events("storage_unparsed")
        self.assertEqual(len(issues),7)
        self.assertTrue(all("byte_range" in r["locator"] for r in issues))
        reasons = [self.details(e,"unknowns")[0]["reason"] for e in issues]
        self.assertTrue(any("CRC32C" in s for s in reasons))
        self.assertTrue(any("标签 7" in s for s in reasons))
        self.assertEqual(len(self.events("storage_delete")),0)

    def test_block_table_prefix_keys_decompression_internal_sequence_and_bad_restart(self):
        groups = [[(b"article/1",300,1,b"one"),(b"article/2",301,0,b"")],[(b"next",400,1,b"val")]]
        payload = sst(groups)
        self.file("deviceB/android/storage.unknown",payload)
        self.file(DIR+"000002.sst",sst(groups,version=2,compression=1))
        self.file(DIR+"000003.ldb",sst(groups,corrupt=0))
        self.file(DIR+"000004.ldb",sst([groups[0]],bad_restart=True))
        self.file(DIR+"000005.sst",sst([groups[0]],compression=9))
        self.file(DIR+"000006.sst",sst([groups[0]],compression=1,oversized=True))
        self.file(DIR+"000007.sst",sst(groups,version=9))
        self.file(DIR+"000008.sst",payload[:-8])
        self.submit()
        a,b = self.events("storage_put",platform="android")
        self.assertEqual([a["preview"],b["preview"]],["article/1","next"])
        lo,hi = a["locator"]["value_ranges"][0]
        self.assertEqual(payload[lo:hi],b"one")
        gone, = self.events("storage_delete",platform="android")
        self.assertEqual(gone["locator"]["shared_prefix"],8)
        self.assertEqual(self.record(gone)["fields"]["sequence"],301)
        self.assertEqual(gone["evidence_state"],"PHYSICAL_ONLY")
        puts = self.events("storage_put",platform="harmony")
        self.assertEqual([r["preview"] for r in puts],["article/1","next","next"])
        fields = self.record(puts[0])["fields"]
        self.assertEqual((fields["format"],fields["version"],fields["compression"]),("rocksdb",2,"snappy"))
        self.assertNotIn("byte_range",puts[0]["locator"])
        self.assertEqual(puts[0]["locator"]["coordinates"],"decoded_block")
        issues = [self.details(e,"unknowns")[0]["reason"] for e in self.events("storage_unparsed")]
        for word in ("CRC32C","重启点","压缩类型","预算","版本 9","页脚"):
            self.assertTrue(any(word in x for x in issues),issues)

    def test_level_manifest_version_edits_are_not_file_recovery(self):
        meta = (var(1)+string(b"leveldb.BytewiseComparator")+var(2)+var(17)+var(3)+var(18)+var(4)+var(250)+
                var(7)+var(0)+var(5)+var(2048)+string(b"a")+string(b"b")+var(6)+var(0)+var(4)+var(83))
        self.file(DIR+"MANIFEST-000019",log(meta))
        self.submit()
        self.assertEqual(len(self.events("storage_version_edit")),4)
        added, = self.events("storage_file_added")
        self.assertEqual(self.record(added)["fields"]["file_size"],2048)
        gone, = self.events("storage_file_removed")
        self.assertEqual(self.record(gone)["fields"]["file_number"],4)
        self.assertEqual(gone["evidence_state"],"PHYSICAL_ONLY")
        self.assertEqual(len(self.events("storage_unparsed")),1)

    def test_crc_varint_range_and_snappy_overlap(self):
        self.assertEqual(kvstore.crc32c(b"123456789"),0xe3069283)
        self.assertEqual(kvstore._snappy(b"\x06\x04ab\x01\x02",lambda:None),b"ababab")
        for b in (b"\x06\x04ab\x01\x00",b"\x01\xfc",b"\xff\xff\xff\xff\xff",b"\x03\0z"):
            with self.assertRaises(kvstore.Problem):
                kvstore._snappy(b,lambda:None)
        for b in (b"",b"\x80",b"\x80"*11,bytes.fromhex("ffffffff7f")):
            with self.assertRaises(kvstore.Problem):
                kvstore.varint(b,0,len(b))
        empty = list(kvstore.log_records(io.BytesIO(log(batch(15,[]))),lambda:None))
        self.assertEqual(empty[0]["fields"]["operation"],"empty_batch")


class MMKVMobileTests(DeviceCase):
    def test_verified_writes_padding_raw_paths_and_nested_values(self):
        samples = g22_storage()
        name = "deviceA/android/mmkv/course"
        raw = samples["main"]
        self.file(name,raw)
        self.file(name+".crc",samples["crc"])
        self.submit()
        header, = self.events("storage_header")
        fields = self.record(header)["fields"]
        self.assertEqual((fields["crc_status"], fields["sequence"],fields["version"]),("verified",23,3))
        self.assertEqual(fields["sidecar_header_range"],[0,32])
        self.assertEqual(self.ws.node(fields["sidecar_uri"])["sha256"],fields["sidecar_sha256"])
        self.assertEqual(fields["padding_range"],[len(raw)-32,len(raw)])
        self.assertEqual(fields["computed_crc32"],fields["recorded_crc32"])
        writes = sorted(self.events("storage_put")+self.events("storage_delete"),
                        key=lambda r:r["locator"]["write_index"])
        self.assertEqual(len(writes),len(samples["writes"]))
        rows = []
        for i,(event,(key,value)) in enumerate(zip(writes,samples["writes"],strict=True)):
            record = self.record(event)
            fields = record["fields"]
            rows.append(fields)
            self.assertFalse(fields["current_state_known"])
            self.assertEqual(fields["write_index"],i)
            self.assertEqual(event["evidence_state"],"PHYSICAL_ONLY")
            self.assertEqual(event["kind"],"mmkv")
            for k,b in (("key",key),("value",value)):
                self.assertEqual(record["raw_fields"][k],{"blob_bytes":len(b),"hex":b.hex()})
                a,z = event["locator"][k+"_range"]
                self.assertEqual(raw[a:z],b)
        self.assertEqual([r["previous_write_index"] for r in rows[:3]],[None,0,1])
        self.assertEqual([r["operation"] for r in rows[:3]],["put","put","delete"])
        self.assertEqual(rows[0]["value_json"]["page"],"0007")
        self.assertEqual(rows[1]["value_text"],"复核")
        self.assertEqual(rows[2]["value_len"],0)
        self.assertEqual(rows[3]["value_structure"]["codec"],"protobuf")
        self.assertEqual(rows[4]["value_structure"]["nodes"][0]["archive"]["version"],100000)
        for key in ("key_text","value_text","value_structure"):
            self.assertNotIn(key,rows[-1])
        self.assertEqual(self.submit()["cached"],2)

    def test_late_companion_only_registered_sibling_and_reopen(self):
        samples = g22_storage()
        main = self.file("a/notes.mmkv",samples["main"])
        side = self.file("a/notes.mmkv.crc",samples["crc"])
        unrelated = self.file("b/notes.mmkv.crc",samples["crc"])
        for path in (unrelated,main):
            self.assertEqual(self.call("case.import",path=str(path),wait=True)["state"],"SUCCEEDED")
        old, = self.events("storage_header")
        self.assertEqual(self.record(old)["fields"]["crc_status"],"no_crc_sidecar")
        job = self.call("case.import",path=str(side),wait=True)
        self.assertEqual((job["related"],job["dependencies"]),(1,1))
        header, = self.events("storage_header")
        self.assertNotEqual(old["run_id"],header["run_id"])
        self.assertEqual(self.record(header)["fields"]["crc_status"],"verified")
        self.s.close()
        self.open()
        self.assertEqual(self.events("storage_header"),[header])
        self.assertEqual(self.ws.resolve(self.record(header)["fields"]["sidecar_uri"]),side)

    def test_crc_disagreements_truncation_overrun_and_budget_keep_prefix(self):
        samples = g22_storage()
        body = string(b"first")+string(b"ok")
        def main(body,extra=0):
            return struct.pack("<I",len(body)+extra)+body
        folder = "android/mmkv/"
        self.file(folder+"short",main(body+b"\x80")+b"nonzero padding")
        self.file(folder+"over",main(body,100))
        self.file(folder+"limit",main(body*3))
        for label,sidecar in (("crc",b"\x01\x02\x03\x04"+samples["crc"][4:]),
                              ("size",samples["crc"][:28]+bytes(4))):
            self.file(folder+label,samples["main"])
            self.file(folder+label+".crc",sidecar)
        with patch("forendock.native.mmkv.MAX_ITEMS",2):
            self.submit()
        fields = {r["relative"]:self.record(r)["fields"] for r in self.events("storage_header")}
        self.assertEqual(fields[folder+"crc"]["crc_status"],"crc_mismatch")
        self.assertEqual(fields[folder+"size"]["crc_status"],"size_mismatch")
        self.assertTrue(fields[folder+"over"]["header_out_of_bounds"])
        self.assertEqual(len(self.events("storage_put")),8)
        issues = {r["relative"]:r for r in self.events("storage_unparsed")}
        self.assertEqual(issues[folder+"over"]["locator"]["missing_range"],[4+len(body),104+len(body)])
        self.assertEqual(issues[folder+"short"]["locator"]["byte_range"],[4+len(body),5+len(body)])
        self.assertIn("varint 截断",self.details(issues[folder+"short"],"unknowns")[0]["reason"])
        self.assertIn("预算",self.details(issues[folder+"limit"],"unknowns")[0]["reason"])

    def test_registered_pair_without_suffix_and_container_scope(self):
        samples = g22_storage()
        self.file("android/other/values",samples["main"])
        self.file("android/other/values.crc",samples["crc"])
        archive = io.BytesIO()
        with zipfile.ZipFile(archive,"w") as out:
            out.writestr("a/values",samples["main"])
            out.writestr("a/values.crc",samples["crc"])
            out.writestr("b/values",samples["main"])
        self.file("android/copy.zip",archive.getvalue())
        self.submit()
        refs = self.events("storage_header")
        self.assertCountEqual([r["relative"] for r in refs],["android/other/values","a/values"])
        for event in refs:
            parent = self.ws.node(event["uri"])["source"]
            side = self.record(event)["fields"]["sidecar_uri"]
            self.assertEqual(self.ws.node(side)["source"],parent)

    def test_ordinary_text_other_formats_and_unframed_binary(self):
        folder = "deviceA/android/mmkv/"
        self.file(folder+"file.mmkv","plain text\n")
        self.file(folder+"note.txt","图"*22000)
        self.file(folder+"readme","说明\n一段文字\n".encode("utf-16"))
        self.file(folder+"empty.txt",b"")
        self.file(folder+"plain","说明\n一段文字\n".encode("gbk"))
        self.file(folder+"lesson","simple note".encode("utf-16-le"))
        self.file(folder+"settings.abx",abx())
        self.database(folder+"notes.mmkv","CREATE TABLE notes(a);")
        self.file(folder+"log.mmkv",log(batch(5,[(b"level",b"ok")])))
        self.file("deviceA/android/regular",g22_storage()["main"])
        self.submit()
        self.assertEqual(self.events("storage_header"),[])
        self.assertEqual(self.events("storage_unparsed"),[])
        event, = self.events("storage_put")
        self.assertEqual(event["kind"],"write_batch")

    def test_length_bytes_colliding_with_short_signatures(self):
        for i,magic in enumerate((b"BM",b"MZ",b"\x1f\x8b")):
            size = int.from_bytes(magic,"little")
            body = string(b"x")+string(b"A"*(size-5))
            self.assertEqual(len(body),size)
            self.file(f"android/mmkv/{i}",struct.pack("<I",size)+body)
        self.submit()
        self.assertEqual([row["preview"] for row in self.events("storage_put")],["x"]*3)

    def test_mmkv_value_candidates_keep_opaque_and_rejected_views_separate(self):
        inner = g22_storage()["json"]
        payloads = [b"hello",string(inner),b"\x08\x01\x0f",b'{"invalid":',b"\xff\xfb",b"\0",
                    b"\x0a\x5b"+b"x"*91]
        body = b"".join(string(bytes([65+i]))+string(value) for i,value in enumerate(payloads))
        self.file("android/ambiguity.mmkv",struct.pack("<I",len(body))+body)
        self.submit()
        writes = self.events("storage_put")
        self.assertEqual(len(writes),len(payloads))
        records = [self.record(e) for e in writes]
        self.assertEqual([bytes.fromhex(r["raw_fields"]["value"]["hex"]) for r in records],payloads)
        fields = [r["fields"] for r in records]
        self.assertEqual((fields[0]["value_text"],writes[0]["status"]),("hello","present"))
        self.assertEqual(fields[1]["value_payload_range"],[1,1+len(inner)])
        self.assertEqual(fields[1]["value_json"]["page"],"0007")
        self.assertEqual(fields[2]["value_issue"]["unread_range"],[2,3])
        self.assertIn("JSON",fields[3]["value_issue"]["reason"])
        for field in fields[2:6]:
            self.assertNotIn("value_structure",field)
        for field in fields[4:6]:
            self.assertNotIn("value_text",field)
        self.assertEqual(fields[6]["value_structure"]["codec"],"protobuf")
