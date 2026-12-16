"""V12 and G30. Physical directory entries, repeated attachment events and image content are independent units."""
from __future__ import annotations

import json
import struct
import zlib

from forendock.protocol import Fault
from scripts.gen_fixtures import jpeg,png
from tests.test_ios_system import SMS_SCHEMA
from tests.test_media_records import MediaCase


def chart(scale=1,invert=False):
    def block(tag,payload):
        return struct.pack(">I",len(payload))+tag+payload+struct.pack(">I",zlib.crc32(tag+payload))
    w,h=36*scale,32*scale
    def level(x,y):
        value=(x//(4*scale)*27+14*(y//(4*scale)))%252
        return 255-value if invert else value
    body=b"".join(b"\x00"+bytes(level(x,y) for x in range(w)) for y in range(h))
    return (b"\x89PNG\r\n\x1a\n"+block(b"IHDR",struct.pack(">IIBBBBB",w,h,8,0,0,0,0))
            +block(b"IDAT",zlib.compress(body))+block(b"IEND",b""))


def dated():
    # Little-endian TIFF. The date, explicit zone and GPS UTC intentionally describe distinct instants.
    def entry(tag,typ,n,value):
        data=value.ljust(4,b"\x00") if isinstance(value,bytes) else struct.pack("<I",value)
        return struct.pack("<HHI",tag,typ,n)+data
    def rats(*parts):
        return b"".join(struct.pack("<II",*v) for v in parts)
    root=struct.pack("<H",2)+entry(34665,4,1,38)+entry(34853,4,1,80)+bytes(4)
    exif=(struct.pack("<H",3)+entry(36867,2,20,158)+entry(36881,2,7,178)+entry(37521,2,10,185)+bytes(4))
    gps=(struct.pack("<H",6)+entry(1,2,2,b"S")+entry(2,5,3,196)+entry(3,2,2,b"W")+entry(4,5,3,220)
         +entry(7,5,3,244)+entry(29,2,11,268)+bytes(4))
    raw=(b"II*\x00\x08\0\0\0"+root+exif+gps+b"2024:01:01 08:00:00\0+08:00\0"+b"000000025\0\0"
         +rats((30,1),(1,1),(11,1))+rats((120,1),(30,1),(1,3))+rats((0,1),(0,1),(1,8))+b"2024:01:01\0")
    assert len(raw)==279
    return raw


class CorrelationTests(MediaCase):
    def test_v12_separate_paths_thumbnail_retries_and_distinct_content(self):
        base="deviceZ/android/data/user/0/org.example.album/"
        full=chart(4)
        tiny=chart(1)
        a=self.file(base+"Images/one.png",full)
        b=self.file(base+"Other/two.dat",full)
        thumb=self.file(base+"thumbnails/one.png",tiny)
        inv=self.file(base+"Images/inv.png",chart(invert=True))
        self.file(base+"Images/solid.png",png())
        sql="""CREATE TABLE files(_id INTEGER PRIMARY KEY,_display_name,_data,date_added,_size,is_trashed);
        INSERT INTO files VALUES(1,'one.png','Images/one.png',1704067200,{full},0),
           (2,'one.png','Images/one.png',1704067201,{full},0),
           (3,'two.dat','Other/two.dat',1704067202,{full},1),
           (4,'one.png','thumbnails/one.png',1704067203,{tiny},0);"""
        self.database(base+"provider",sql.format(full=len(full),tiny=len(tiny)))
        self.submit()
        args=dict(uri=self.uri(a),distance=0)
        rows=self.rows("media.similar",**args)
        self.assertEqual({r["uri"] for r in rows if r["state"]=="IDENTICAL"},{self.uri(a),self.uri(b)})
        match,=[r for r in rows if r["state"]=="CANDIDATE"]
        self.assertEqual((match["uri"],match["rendition"],match["distance"]),(self.uri(thumb),"thumbnail_path",0))
        self.assertNotIn(self.uri(inv),[r["uri"] for r in rows])
        info=self.call("media.similar",**args)
        self.assertEqual((info["paths"],info["distinct_digests"],info["exact_paths"],info["matches"]),(5,4,2,3))
        events=self.call("media.inspect",uri=self.uri(a),section="events")
        self.assertEqual((events["references"],events["paths"],events["distinct_digests"],events["observations"]),(3,2,1,3))
        self.assertEqual({r["locator"]["rowid"] for r in events["items"]},{1,2,3})
        self.assertEqual(self.call("media.inspect",uri=self.uri(thumb),section="events")["references"],1)
        with self.assertRaises(Fault):
            self.call("media.similar",uri=self.uri(a),distance=-1)

    def test_explicit_time_zones_mobile_nanos_and_untimed_coordinates(self):
        path=self.file("Exif.dat",dated())
        nozone=self.file("unknown-name.bin",jpeg())
        self.database("deviceA/ios/HomeDomain/Library/SMS/replaced",SMS_SCHEMA)
        self.database("deviceA/android/data/user/0/app.example/internal","""
            CREATE TABLE locations(id,latitude,longitude,timestamp_ms,crs);
            INSERT INTO locations VALUES(8,'30.250','120.0',1704067200044,'WGS84'),(9,'300',0,1704067200000,'X');""")
        self.database("deviceB/ios/Media/PhotoData/Photos.sqlite","""
            CREATE TABLE ZASSET(Z_PK,ZFILENAME,ZDIRECTORY,ZDATECREATED,ZLATITUDE,ZLONGITUDE);
            INSERT INTO ZASSET VALUES(7,'foo.png','DCIM',725760000.5,'31.094','121.031');""")
        self.submit()
        points=self.rows("media.places")
        self.assertEqual(len(points),5,points)
        self.assertIn("issue",points[0])
        self.assertEqual(points[1]["coordinate_system"],"WGS84")
        self.assertEqual(points[1]["latitude"],"30.250")
        self.assertEqual(points[2]["uri"],self.uri(path))
        self.assertEqual((points[2]["raw"][0]["direction"],points[2]["nano"]),("S",125000000))
        self.assertEqual(points[3]["kind"],"photo_asset")
        self.assertEqual(points[-1]["uri"],self.uri(nozone))
        self.assertNotIn("utc",points[-1])
        self.assertEqual(self.rows("media.places",since="1704067200.04",until="1704067200.05"),points[1:2])
        items=self.rows("analysis.timeline",scope="all",since="1704067200.000000001",until="1704067200.150")
        exact=[r["data"] for r in items]
        self.assertEqual([r["nano"] for r in exact],[25,27,44_000_000,125_000_000])
        self.assertEqual(exact[0]["local"],"2024-01-01T08:00:00.000000025+08:00")
        self.assertEqual(json.loads(exact[0]["raw"])["original_subsecond"],"000000025")
        self.assertEqual(exact[1]["raw"],"725760000000000027")
        self.call("questions.import",text="Q1 [mobile] 消息时间原值")
        ref=dict(kind="mobile",run_id=exact[1]["run_id"],obs_id=exact[1]["obs_id"],path=exact[1]["path"])
        self.assertEqual(self.call("answer.verify",qid="Q1",uri=items[1]["uri"],value=exact[1]["raw"],
                                   evidence=ref)["verification"],"SOURCE_MATCH")
        self.assertEqual(self.record(exact[1])["raw_fields"]["text"],"一起看展")
        self.assertEqual(self.rows("analysis.timeline",scope="all",filter="一起看展"),items[1:2])
        self.assertEqual(len(self.rows("analysis.timeline",scope="mobile",track="server")),0)
        with self.assertRaises(Fault):
            self.call("analysis.timeline",scope="invalid")

    def test_current_rows_merged_at_identical_timestamps_across_pages(self):
        path=self.database("device1/android/data/user/0/app.x/history","""
            CREATE TABLE locations(id,latitude,longitude,timestamp_ms);
            WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<80)
            INSERT INTO locations SELECT i,20,40,1704067200125 FROM n;""")
        self.file("exif.tiff",dated())
        self.submit()
        args=dict(scope="all",since="1704067200.125",until="1704067200.125")
        rows=self.rows("analysis.timeline",**args)
        self.assertEqual(len(rows),81)
        self.assertEqual(rows[0]["data"]["field"],"gps_utc")
        self.assertEqual({r["data"]["locator"]["rowid"] for r in rows[1:]},set(range(1,81)))
        self.assertEqual(len(self.rows("analysis.timeline",scope="mobile",uri=self.uri(path))),80)
        self.assertEqual(self.rows("analysis.timeline",**args),rows)
        self.unchanged()
        self.file("device1/android/data/user/0/app.x/history","independent")
        self.call("case.import",path=str(path),wait=True)
        self.assertEqual(self.rows("analysis.timeline",**args),rows[:1])
