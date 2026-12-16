"""Full hashes and half-open reads of synthetic segment sets. Never mount a volume."""
from __future__ import annotations

from forendock.disk.source import describe,open_image
from forendock.protocol import Fault
from tests.device_cases import DeviceCase
from tests.image_cases import classic,extended,sha

BLOCKS = bytes(range(256))*22+b"abcdef12"*512+bytes(reversed(range(256)))*12


class LogicalStream(DeviceCase):
    def register(self,prefix,files,fmt="ewf"):
        return [self.ws.register(self.file(prefix+f"{i+1:02}",part),kind=fmt)
                for i,part in enumerate(files)]

    def test_whole_image_and_random_windows_on_all_formats(self):
        self.assertEqual(len(BLOCKS)%512,0)
        for prefix,parts in (("a.raw.0",[BLOCKS[:75],BLOCKS[75:6000],BLOCKS[6000:]]),
                             ("b.E",classic(BLOCKS)),("c.E",classic(BLOCKS,base=False)),
                             ("d.Ex",extended(BLOCKS)),("e.Ex",extended(BLOCKS,method=2))):
            group = self.register(prefix,parts,"raw" if prefix.startswith("a") else "ewf")
            spec = describe(self.ws,group[-1]["uri"])
            self.assertEqual([p["uri"] for p in spec["parts"]],[p["uri"] for p in group])
            with open_image(self.ws,spec,lambda:None) as disk:
                self.assertEqual(disk.verify(lambda a,b:None),sha(BLOCKS))
                self.assertEqual(disk.size,len(BLOCKS))
                for i in range(0,disk.size,291):
                    self.assertEqual(disk.at(i,min(3192,disk.size-i)),BLOCKS[i:i+3192])
                disk.seek(-11,2)
                self.assertEqual(disk.read(24),BLOCKS[-11:])
                self.assertEqual(disk.read(1),b"")
                for start,n in ((-1,1),(0,disk.size+1),(disk.size,1),(1,-1)):
                    with self.assertRaises(Fault):
                        disk.at(start,n)

    def test_truncated_split_corrupt_sector_tables_digest_and_set_id(self):
        original = classic(BLOCKS)
        invalid = [original[:1],[original[0],original[1][:-7]],original[::-1]]
        invalid.extend(classic(BLOCKS,broken=broken) for broken in ("digest","duplicate","content","set"))
        invalid.extend(extended(BLOCKS,broken=broken) for broken in ("flags","offset","checksum"))
        for index,parts in enumerate(invalid):
            with self.subTest(index=index):
                nodes = self.register(f"case{index}.E",parts)
                with self.assertRaises(Fault):
                    spec = describe(self.ws,nodes[0]["uri"])
                    with open_image(self.ws,spec,lambda:None) as disk:
                        disk.verify(lambda a,b:None)

    def test_explicit_renaming_and_path_scope(self):
        nodes = self.register("case/renamed",classic(BLOCKS))
        uris = [n["uri"] for n in nodes]
        spec = describe(self.ws,uris[1],uris)
        with open_image(self.ws,spec,lambda:None) as disk:
            self.assertEqual(disk.verify(lambda a,b:None),sha(BLOCKS))
        other = self.ws.register(self.file("another/renamed02",b"wrong"))["uri"]
        for args in ([],uris*2,[uris[0],other],[uris[1]],["../"],[True]):
            with self.assertRaises(Fault):
                describe(self.ws,uris[0],args)
        for name in ("x.001","x.003"):
            node = self.ws.register(self.file(name,b"part"))
        with self.assertRaises(Fault):
            describe(self.ws,node["uri"])
