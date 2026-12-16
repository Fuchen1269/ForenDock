"""Synthetic, independent partition and guest files. Never launch an external hypervisor."""
import json
import struct
import zlib
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from forendock.disk import preflight, source
from forendock.protocol import BUDGET, FRAME, Fault, encode
from scripts.fixture_disks import entry, fat_image, long_slots
from scripts.gen_fixtures import android_sparse, boot_hive, boot_pe, disk
from tests import test_ext as ext, test_ntfs as ntfs
from tests.image_cases import ImageCase, classic
from tests.virtual_cases import dmg, qcow, vhd, vhdx, vmdk


def fat(tree, scheme="GPT"):
    image = bytearray(fat_image(bare=scheme == "bare", gpt=scheme == "GPT"))
    if scheme == "GPT":
        image[1024:1040] = UUID("c12a7328-f81f-11d2-ba4b-00a0c93ec93b").bytes_le
        struct.pack_into("<I", image, 600, zlib.crc32(image[1024:34*512]))
        struct.pack_into("<I", image, 528, 0)
        struct.pack_into("<I", image, 528, zlib.crc32(image[512:604]))
    if scheme == "MBR":
        image[446] = 0x80
    start = {"GPT": 34, "MBR": 8, "bare": 0}[scheme]*512
    table, root, data = start+512, start+18*512, start+20*512
    image[table+4:] = bytes(len(image)-table-4)
    free = 2

    def write(entries, at):
        nonlocal free
        rows = bytearray()
        for name, value in entries:
            first = free
            folder = isinstance(value, list)
            count = 1 if folder else (len(value)+511)//512
            free += count
            for n in range(first, free):
                struct.pack_into("<H", image, table+2*n, 0xffff if n == free-1 else n+1)
            alias = f"F{first:07d}DAT".encode()
            rows.extend(long_slots(name, alias)+entry(alias, first, 0 if folder else len(value), folder))
            target = data+(first-2)*512
            if folder:
                write(value, target)
            else:
                image[target:target+len(value)] = value
        assert len(rows) < (1024 if at == root else 512)
        image[at:at+len(rows)] = rows
    write(tree, root)
    return bytes(image)


def esp(name, machine, scheme="GPT"):
    return fat([("EFI", [("BOOT", [(name, boot_pe(machine))])])], scheme)


def windows(drivers, machine=0x8664, bad_hive=False):
    """NTFS root and nested $I30 entries, a resident kernel and a two-run SYSTEM."""
    image = bytearray(ntfs.disk())
    system = bytes(12288) if bad_hive else boot_hive(drivers)
    assert len(system) == 24*512
    image[160*512:172*512], image[210*512:222*512] = system[:6144], system[6144:]
    names = {n: ntfs.filename(n, parent, name) for n, parent, name in (
        (0, 5, "$MFT"), (6, 5, "$Bitmap"), (16, 5, "Windows"), (17, 16, "System32"),
        (18, 17, "config"), (19, 18, "SYSTEM"), (20, 17, "ntoskrnl.exe"))}
    bitmap = sum(1 << n for n in (5, *names)).to_bytes(8, "little")
    mft = ntfs.attr(128, pairs=bytes([17, 20, 4, 17, 28, 76, 0]), blocks=48, size=24*1024)
    records = {0: ntfs.pack_record(0, [names[0]], [mft, ntfs.attr(176, bitmap)]),
               19: ntfs.pack_record(19, [names[19]], [ntfs.attr(128, size=len(system), blocks=24,
                   pairs=bytes([33, 12, 160, 0, 17, 12, 50, 0]))]),
               20: ntfs.pack_record(20, [names[20]], [ntfs.attr(128, boot_pe(machine))])}
    for n, children in ((5, [0, 6, 16]), (16, [17]), (17, [18, 20]), (18, [19])):
        folder = names[n] if n != 5 else ntfs.filename(5, 5, ".")
        records[n] = ntfs.pack_record(n, [folder], [ntfs.index([(i, names[i]) for i in children])], folder=True)
    for n in (21, 22):
        records[n] = bytes(1024)
    for n, record in records.items():
        at = (4 if n < 10 else 60)*512+n*1024
        image[at:at+1024] = record
    for n in (*range(160, 172), *range(210, 222)):
        image[150*512+n//8] |= 1 << (n % 8)
    return bytes(image)


def linux(machine, fstab, folder="bin"):
    image = bytearray(ext.volume(fmt=2))
    body = b"\x7fELF\x02\x01\x01"+bytes(11)+struct.pack("<H", machine)+bytes(44)

    def member(n, block, data, mode):
        offset = 5*1024+(n-1)*256
        struct.pack_into("<H", image, offset, mode)
        struct.pack_into("<I", image, offset+4, len(data))
        image[offset+40:offset+100] = struct.pack("<I56x", block)
        image[block*1024:(block+1)*1024] = data.ljust(1024, b"\0")

    def entries(*items):
        rows = b"".join(ext.entry(*item) for item in items)
        return rows+ext.entry(0, "", 0, 1024-len(rows))

    member(2, 13, entries((11, folder, 2), (13, "etc", 2)), 0o40755)
    member(11, 14, entries((12, "sh")), 0o40755)
    member(12, 24, body, 0o100755)
    member(13, 30, entries((15, "fstab")), 0o40755)
    member(15, 29, fstab, 0o100644)
    return bytes(image)


class PreflightTests(ImageCase):
    def plan(self, path, label="test"):
        with patch.object(self.s.tools, "which", return_value=None):
            reply = self.s.call("vm.plan", {"uri": self.uri(path), "node": label})
        doc = reply["data"]
        detail = self.s.call("vm.detail", {"node": label})
        plan = detail["data"]
        for result in (reply, detail):
            self.assertLess(len(encode(result["data"])), BUDGET)
            self.assertLess(len(encode(result)), FRAME)
        self.assertEqual(doc["preflight"], plan["preflight"])
        self.assertEqual(Path(doc["plan"]).read_bytes(), encode(plan))
        self.assertFalse(Path(doc["overlay"]).exists())
        self.assertNotIn(str(path), str(plan["boot"]))
        return plan, doc

    def test_esp_arm_hvf_candidate_only_on_apple_silicon_and_explicit_read_only(self):
        path = self.file("盘.img", esp("BOOTAA64.EFI", 0xaa64))
        self.submit()
        for host, expected in (("arm64", "hvf"), ("x86_64", "tcg")):
            with patch("platform.machine", return_value=host), patch("platform.system", return_value="Darwin"):
                plan, doc = self.plan(path, host)
            info, args = plan["preflight"], plan["boot"]
            self.assertEqual((info["scheme"], info["esp_partitions"], info["mbr_active"]), ("GPT", [1], []))
            self.assertEqual(info["efi_loaders"], ["p1/EFI/BOOT/BOOTAA64.EFI"])
            self.assertEqual((info["arch"], info["arch_basis"], info["accelerator"]), ("aarch64", "efi_pe", expected))
            self.assertEqual(args[:5], ["qemu-system-aarch64", "-nodefaults", "-no-user-config", "-nic", "none"])
            block = json.loads(args[args.index("-blockdev")+1])
            self.assertTrue(block["backing"]["read-only"])
            self.assertTrue(block["backing"]["file"]["read-only"])
            self.assertEqual(block["backing"]["file"]["filename"], plan["vmware_prepare"][-1])
            self.assertEqual(block["file"]["filename"], doc["overlay"])
            vmx = Path(doc["vmx"]).read_text()
            self.assertIn('ethernet0.present = "FALSE"', vmx)
            self.assertIn('sharedFolder.maxNum = "0"', vmx)
            self.assertNotIn(str(path), vmx)
        self.assertEqual(len(self.rows("vm.list")), 2)

    def test_mbr_active_grub_and_microsoft_loaders_arch_comes_from_pe(self):
        tree = [("EFI", [("Microsoft", [("Boot", [("bootmgfw.efi", boot_pe(0x8664))])]),
                         ("debian", [("grubx64.efi", boot_pe(0x8664))])])]
        a = self.file("mbr.raw", fat(tree, "MBR"))
        b = self.file("name.raw", esp("BOOTX64.EFI", 0x014c, "bare"))
        self.submit()
        plan, _ = self.plan(a)
        info = plan["preflight"]
        self.assertEqual((info["scheme"], info["mbr_active"], info["arch"]), ("MBR", [1], "x86_64"))
        self.assertEqual(len(info["efi_loaders"]), 2)
        self.assertEqual(plan["boot"][0], "qemu-system-x86_64")
        self.assertEqual(self.plan(b, "pe32")[0]["preflight"]["arch"], "i386")

    def test_ntfs_active_control_set_driver_routes_and_unknown(self):
        cases = [({"stornvme": 0}, "nvme"), ({"viostor": 3, "storahci": 0}, "ahci"),
                 ({"iaStorV": 0}, "ahci"), ({"LSI_SAS": 0}, "mptsas1068"),
                 ({"vioscsi": 0}, "virtio-scsi-pci"), ({"intelide": 0}, "ide-hd"),
                 ({"pciide": 0}, "ide-hd"), ({"viostor": 0}, "virtio-blk-pci"),
                 ({"viostor": 4}, "unresolved")]
        paths = [self.file(f"guest{i}.raw", windows(drivers)) for i, (drivers, _) in enumerate(cases)]
        self.submit()
        for i, ((drivers, device), path) in enumerate(zip(cases, paths)):
            with self.subTest(drivers=drivers):
                plan, _ = self.plan(path, f"guest{i}")
                info = plan["preflight"]
                self.assertEqual((info["scheme"], info["arch_basis"], info["arch"]),
                                 ("superfloppy", "ntoskrnl_pe", "x86_64"))
                self.assertEqual(info["current_control_set"], 2)
                self.assertEqual(info["storage_drivers"], {k.lower(): v for k, v in drivers.items()})
                self.assertEqual(info["recommended_storage"], device)
                self.assertEqual("virtio_driver_not_boot_enabled" in info["boot_blockers"], drivers.get("viostor") != 0)
                if device == "unresolved":
                    self.assertNotIn("-device", plan["boot"])
                else:
                    self.assertIn(device, str(plan["boot"]))

    def test_bad_system_without_guessing_and_conflicting_efi(self):
        bad = self.file("bad.raw", windows({}, 0xaa64, bad_hive=True))
        tree = [("EFI", [("BOOT", [("BOOTX64.EFI", boot_pe(0x8664)), ("BOOTAA64.EFI", boot_pe(0xaa64))])])]
        mixed = self.file("mixed.raw", fat(tree))
        self.submit()
        info = self.plan(bad)[0]["preflight"]
        self.assertEqual(info["arch"], "aarch64")
        self.assertTrue(info["system_review"])
        self.assertNotIn("storage_drivers", info)
        info = self.plan(mixed, "mixed")[0]["preflight"]
        self.assertEqual(info["arch_basis"], "fallback_default")
        self.assertTrue(info["arch_conflict"])

    def test_linux_elf_and_fixed_device_only_in_fstab_source_column(self):
        a = self.file("linux.raw", linux(183, b"# /dev/vda1 /\n/dev/sda2 / ext4 ro\n/dev/vda1 /home ext4 ro\n"))
        b = self.file("other.raw", linux(62, b"UUID=B / ext4 ro\nPARTUUID=D /dev/sda6 ext4 rw\n"))
        c = self.file("decoy.raw", linux(183, b"", "BIN"))
        self.submit()
        info = self.plan(a)[0]["preflight"]
        self.assertEqual((info["arch"], info["arch_basis"]), ("aarch64", "linux_elf"))
        self.assertEqual(info["fstab_devices"], ["/dev/sda2", "/dev/vda1"])
        self.assertEqual(info["recommended_storage"], "ahci")
        second = self.plan(b, "other")[0]["preflight"]
        self.assertEqual(second["arch"], "x86_64")
        self.assertNotIn("fstab_devices", second)
        self.assertEqual(self.plan(c, "decoy")[0]["preflight"]["arch_basis"], "fallback_default")

    def test_encrypted_partition_and_luks_volume_never_direct_boot(self):
        data = bytearray(disk())
        data[1048579:1048587] = b"-FVE-FS-"
        bitlocker = self.file("locked.raw", data)
        luks = self.file("luks", b"LUKS\xba\xbe"+bytes(4090))
        self.submit()
        for name, path in (("BitLocker", bitlocker), ("LUKS", luks)):
            plan, _ = self.plan(path, name)
            info = plan["preflight"]
            self.assertIn(name, info["boot_blockers"])
            self.assertIn("解锁", info["unlock_required"])
            self.assertEqual(info["arch_basis"], "fallback_default")
            self.assertTrue(plan["dry_run"])

    def test_container_independence_and_numbered_segments_pinned(self):
        raw = esp("BOOTX64.EFI", 0x8664).ljust(270*8192, b"\0")
        containers = {kind: self.file(kind+".img", writer(raw)) for kind, writer in (
            ("vhd", vhd), ("vhdx", vhdx), ("vmdk", vmdk), ("qcow2", qcow),
            ("dmg", dmg), ("android_sparse", android_sparse))}
        first, second = classic(raw, sectors=64)
        containers["ewf"] = self.file("test.E01", first)
        self.file("test.E02", second)
        containers["raw"] = self.file("image.001", raw[:20480])
        self.file("image.002", raw[20480:])
        self.submit(warnings=None)
        for kind, path in containers.items():
            with self.subTest(kind=kind):
                plan, _ = self.plan(path, kind)
                info = plan["preflight"]
                self.assertEqual((info["arch_basis"], info["scheme"]), ("efi_pe", "GPT"))
                if kind in ("ewf", "dmg", "android_sparse", "raw"):
                    self.assertTrue(info["requires_logical_export"])
                    self.assertEqual(plan["vmware_prepare"], [])
        extra = self.file("image.003", bytes(512))
        self.ws.register(extra)
        with self.assertRaises(Fault):
            self.call("vm.detail", node="raw")

    def test_explicit_vmdk_extents_only_from_completed_disk_scan(self):
        data = esp("BOOTAA64.EFI", 0xaa64)
        desc = self.file("guest.vmdk", b"# Disk DescriptorFile\nversion=1\nparentCID=ffffffff\n"
                         + f'RW {len(data)//512} FLAT "area.bin" 0\n'.encode())
        flat = self.file("area.bin", data)
        self.submit()
        with self.assertRaises(Fault):
            self.plan(desc)
        self.scan(desc, segments=[self.uri(desc), self.uri(flat)])
        plan, _ = self.plan(desc)
        self.assertEqual(plan["preflight"]["arch"], "aarch64")
        self.assertTrue(plan["preflight"]["requires_logical_export"])

    def test_invalid_sources_and_failed_post_read_hash_do_not_publish(self):
        text = self.file("notes.txt", "notes"*200)
        renamed = self.file("notes.img", "notes"*200)
        archive = self.file("pack.zip", b"PK\x05\x06"+bytes(18))
        invalid = self.file("bad-gpt.img", fat_image(gpt=True, flaw="gpt"))
        raw = self.file("clean.img", disk())
        self.submit(warnings=None)
        for i, path in enumerate((text, renamed, archive, invalid)):
            with self.assertRaises(Fault):
                self.plan(path, f"bad{i}")
        verify = source.Sources.verify
        calls = []
        def fail(sources):
            verify(sources)
            calls.append(True)
            if len(calls) == 2:
                raise Fault("changed after preflight")
        with patch.object(source.Sources, "verify", fail), self.assertRaisesRegex(Fault, "changed after"):
            self.plan(raw)
        self.assertEqual(len(calls), 2)
        self.assertFalse(self.call("vm.list")["items"])
        self.assertFalse((self.ws.overlays/"test/plan.json").exists())

    def test_multibyte_loader_and_full_snapshot_log_stay_in_budget(self):
        path = self.file("启动.raw", esp("grub"+"检"*142+".efi", 0xaa64))
        self.submit()
        plan, doc = self.plan(path, "v"*40)
        info = plan["preflight"]
        self.assertEqual(info["arch"], "aarch64")
        self.assertIsNone(info["arch_source"])
        self.assertTrue(info["partial"])
        for i in range(12):
            params = dict(node=doc["node"], action="snapshot", actor="agent", name=f"s{i:039}")
            out = self.s.call("vm.control", params)
            self.assertLess(len(encode(out["data"])), BUDGET)
            self.assertLess(len(encode(out)), FRAME)
        self.assertEqual(len(self.call("vm.list")["items"][0]["snapshots"]), 12)

    def test_duplicate_parent_incomplete_pe_and_exhausted_budget(self):
        efi = ("EFI", [("BOOT", [("BOOTX64.EFI", boot_pe(0x8664))])])
        duplicate = self.file("dup.raw", fat([efi, ("efi", [])]))
        invalid = self.file("invalid.raw", fat([("EFI", [("BOOT", [("BOOTAA64.EFI", b"MZ"+bytes(62))])])]))
        valid = self.file("ok.raw", fat([efi]))
        self.submit(warnings=None)
        for i, path in enumerate((duplicate, invalid)):
            info = self.plan(path, f"p{i}")[0]["preflight"]
            self.assertEqual(info["arch_basis"], "fallback_default")
            self.assertTrue(info["partial"])
        with patch.object(preflight, "MAX_READ", 128):
            info = self.plan(valid, "limit")[0]["preflight"]
            self.assertTrue(info["budget_exhausted"])
            self.assertEqual(info["arch_basis"], "fallback_default")
