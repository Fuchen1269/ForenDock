"""Physical container differences must not change the guest's logical SHA, byte ranges or file hashes."""
from __future__ import annotations

from forendock.protocol import Fault
from scripts.fixture_disks import fat_image,REPORT,TITLE
from tests.image_cases import ImageCase,sha
from tests.virtual_cases import qcow,vhd,vhdx,vmdk


class VirtualTests(ImageCase):
    def test_standalone_virtual_guests_use_identical_logical_content(self):
        raw = fat_image(gpt=True).ljust(270*8192,b"\0")
        inputs = [vhd(raw),vhd(raw,True),vhdx(raw),qcow(raw,2),qcow(raw),qcow(raw,extended=True),
                  vmdk(raw),vmdk(raw,True),vmdk(raw,True,extra=True)]
        files = [self.file(f"guest-{k}.bin",f) for k,f in enumerate(inputs)]
        self.submit()
        for k,main in enumerate(files):
            with self.subTest(index=k):
                job = self.scan(main)
                self.assertFalse(job["partial"],self.items(job,"issues"))
                self.assertEqual(job["value"],sha(raw))
                self.assertEqual(job["format"],["VHD","VHD","VHDX","QCOW2","QCOW2","QCOW2","VMDK","VMDK","VMDK"][k])
                entry, = self.items(job,path=TITLE)
                self.assertEqual(entry["sha256"],sha(REPORT))
                _,file,proof = self.output(job,entry=entry["entry"])
                self.assertEqual(file.read_bytes(),REPORT)
                self.assertEqual(proof["segments"][0]["sha256"],sha(inputs[k]))
                self.assertEqual(self.output(job,offset=13779,length=14000)[1].read_bytes(),raw[13779:27779])
                self.assertEqual(self.output(job,offset=len(raw)-300,length=300)[1].read_bytes(),raw[-300:])
                if k in (7,8):
                    first = proof["physical_mapping"]["head"][0]
                    self.assertEqual(first["codec"],"zlib")
                    self.assertGreater(first["stored_bytes"],0)

    def test_inconsistent_allocations_parent_disks_and_unreplayed_logs_fail_closed(self):
        raw = fat_image(bare=True)
        versions = [(f"vhd-{k}",vhd(raw,True,k)) for k in ("header","footer","parent","metadata")]
        versions.extend((f"qcow-{k}",qcow(raw,invalid=k,extended=k=="subcluster")) for k in
                        ("dirty","backing","ref","overlap","deflate","subcluster"))
        versions.extend((f"vm-{k}",vmdk(raw,k=="lba",k)) for k in ("dirty","parent","lba","mirror","overlap"))
        versions.extend((f"x-{k}",vhdx(raw,k)) for k in
                        ("parent","log","headers","tie","missing","overlap","undefined","partial"))
        paths = [(name,self.file(name,data)) for name,data in versions]
        self.submit(warnings=None)
        for name,p in paths:
            with self.subTest(name=name):
                job = self.call("disk.scan",uri=self.uri(p),wait=True)
                self.assertEqual((job["state"],job["verified"]),("FAILED",False))
                self.assertNotIn("诊断",job["error"])
                with self.assertRaises(Fault):
                    self.items(job,"summary")

    def test_one_bad_vhdx_header_and_unallocated_state_are_disclosed(self):
        raw = fat_image(bare=True)
        files = [self.file(reason,vhdx(raw,reason)) for reason in ("header","absent")]
        self.submit()
        for p in files:
            job = self.scan(p)
            self.assertTrue(job["partial"])
            self.assertEqual((job["value"],len(self.items(job,"issues"))),(sha(raw),1))

    def test_vmdk_descriptor_explicit_flat_siblings_and_zero_extent(self):
        raw = fat_image(gpt=True)
        head = b"# Disk DescriptorFile\nversion=1\nparentCID=ffffffff\n"
        count = len(raw)//512
        rows = f'RW 64 FLAT "a-flat.raw" 1\nRW 20 ZERO\nRW {count-84} FLAT "b-flat.bin" 0\n'.encode()
        self.assertEqual(raw[64*512:84*512],bytes(20*512))
        label = self.file("desk.vmdk",head+rows)
        bad = self.file("wrong.vmdk",head+rows.replace(b"a-flat.raw",b"../a-flat.raw"))
        a = self.file("a-flat.raw",bytes(512)+raw[:64*512])
        b = self.file("b-flat.bin",raw[84*512:])
        other = self.file("else/a-flat.raw",raw[:64*512])
        self.submit(warnings=None)
        refs = [self.uri(p) for p in (label,a,b)]
        scan = self.scan(label,segments=refs)
        self.assertEqual(scan["value"],sha(raw))
        row, = self.items(scan,path=TITLE)
        self.assertEqual(self.output(scan,entry=row["entry"])[1].read_bytes(),REPORT)
        for inputs in (refs[:1],[refs[0],refs[2],refs[1]],[self.uri(bad),*refs[1:]]):
            job = self.call("disk.scan",uri=inputs[0],segments=inputs,wait=True)
            self.assertEqual(job["state"],"FAILED")
        with self.assertRaises(Fault):
            self.call("disk.scan",uri=refs[0],segments=[refs[0],self.uri(other),refs[2]])

    def test_dmg_two_tables_and_codec_checks(self):
        from tests.virtual_cases import dmg
        raw = bytearray(fat_image(gpt=True))
        raw[100*512:100*512+512]=bytes(range(256))*2
        raw = bytes(raw)
        files = {variant:self.file(variant+".bin",dmg(raw,method,variant))
                 for variant,method in (("zlib",5),("bzip2",6),("xz",8),("order",5))}
        bad = [self.file(key+".dmg",dmg(raw,5,key)) for key in ("data","master","logical","xml","gap","codec")]
        self.submit(warnings=None)
        for name,path in files.items():
            with self.subTest(name=name):
                job = self.scan(path)
                self.assertEqual((job["format"],job["value"]),("UDIF",sha(raw)))
                self.assertEqual(self.items(job,path=TITLE)[0]["sha256"],sha(REPORT))
                self.assertEqual(self.output(job,offset=63*1024,length=8000)[1].read_bytes(),raw[63*1024:63*1024+8000])
        for p in bad:
            result = self.call("disk.scan",uri=self.uri(p),wait=True)
            self.assertEqual(result["state"],"FAILED")
            self.assertNotIn("诊断",result["error"])
