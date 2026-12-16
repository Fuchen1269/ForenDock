"""Boot observations from registered logical volumes. Never mount or run guest files."""
from __future__ import annotations

import json
import platform
import re
import struct
from contextlib import closing

from ..native import headers, hive
from ..protocol import Fault, encode
from . import source, volumes
from .catalog import Catalog, contiguous
from .ntfs import Map

ESP = {"c12a7328-f81f-11d2-ba4b-00a0c93ec93b", "0xef"}
EFI = re.compile(r"efi/(?:microsoft/boot/bootmgfw|boot/boot(?:x64|aa64|ia32)|(?:[^/]+/)*grub[^/]*)\.efi")
KERNEL = "windows/system32/ntoskrnl.exe"
SYSTEM = "windows/system32/config/system"
LINUX = {"sbin/init", "bin/sh", "usr/lib/systemd/systemd"}
PE_MACHINE = {0x8664: "x86_64", 0xaa64: "aarch64", 0x014c: "i386"}
ELF_MACHINE = {62: "x86_64", 183: "aarch64", 3: "i386"}
DEVICE = re.compile(rb"/dev/(?:[sv]d[a-z]{1,3}\d*|nvme\d+n\d+(?:p\d+)?)")
MAX_READ = 512 * source.WINDOW
MAX_STEPS = 2_000_000


class Limit(Exception):
    """Escape even a filesystem walker that handles local Faults and continues."""


class AmbiguousVolume(Exception):
    """A duplicate directory or conflicting allocation prevents reliable path resolution."""


class Window(source.Image):
    """Budget directory metadata and selected file reads separately from physical identity checks."""
    def __init__(self, image):
        super().__init__(image.source, image.size, image.meta["format"])
        self.image = image
        self.steps = self.used = self.path_bytes = 0

    def check(self):
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise Limit

    def at(self, offset, length):
        self.check()
        self.used += length
        if self.used > MAX_READ:
            raise Limit
        return self.image.at(offset, length)

    def locate(self, offset, length):
        return self.image.locate(offset, length)


class Member:
    def __init__(self, image, runs):
        self.image, self.mapping, self.pos = image, Map(runs), 0
        self.size = self.mapping.size

    def seek(self, pos):
        self.pos = pos

    def read(self, length):
        data = self.mapping.read(self.image, self.pos, min(length, self.size-self.pos))
        self.pos += len(data)
        return data


class BootCatalog(Catalog):
    """Use the normal allocation checks, but never hash, publish or recover filesystem members."""
    preflight = True

    def __init__(self, image, part):
        super().__init__(None, None, image, image.check)
        self.start(1, part)
        self.targets = {}
        self.runs = 0

    def pending(self, data):
        # Deleted entries are not boot sources.
        pass

    def claim(self, *args, **kwargs):
        try:
            super().claim(*args, **kwargs)
        except Fault as exc:
            raise AmbiguousVolume from exc

    def entry(self, data, extents=None, *, case_sensitive=False):
        self.image.path_bytes += len(data["path"].encode())
        if self.image.path_bytes > 32*source.WINDOW:
            raise Limit
        row = super().entry(data, extents, case_sensitive=case_sensitive)
        if row.get("duplicate_path") and row["directory"]:
            raise AmbiguousVolume
        return row

    def record(self, section, data):
        self.check()
        if section == "entries":
            return super().record(section, {k: data[k] for k in
                ("entry", "path", "directory", "state", "duplicate_path") if k in data})

    def _content(self, data, extents):
        if extents is None or data["state"] != "FILE":
            return
        path = data["path"].partition("/")[2]
        name = path if self.volume["format"].startswith("ext") else path.casefold()
        wanted = (name in LINUX or name in (KERNEL, SYSTEM, "etc/fstab") or EFI.fullmatch(name))
        runs = []
        size = 0
        try:
            # Consume even unrelated allocation iterators to catch late cross-links.
            for at, length in contiguous(extents):
                self.check()
                size += length
                if size > data["bytes"] or at is not None and not self.low <= at < at+length <= self.high:
                    raise Fault("预检文件映射越界")
                if wanted:
                    self.runs += 1
                    if self.runs > 32768:
                        raise Limit
                    runs.append((at, length))
            if size != data["bytes"]:
                raise Fault("预检文件长度不符")
            if wanted and not data.get("derived_alias_required"):
                if len(self.targets) >= 64:
                    raise Limit
                self.targets[data["entry"]] = Member(self.image, runs)
        except Fault:
            data.update(state="UNREADABLE")
            self.volume["partial"] = True

    def files(self):
        for number, member in self.targets.items():
            row = self.db.execute("SELECT body FROM stage WHERE section='entries' AND entry=?", (number,)).fetchone()
            data = json.loads(row[0])
            if data["state"] == "FILE" and not data.get("duplicate_path"):
                yield data["path"], member


def machine(member, linux):
    buf = member.read(64)
    if linux:
        if (len(buf) >= 20 and buf[:4] == b"\x7fELF" and buf[4] in (1, 2)
                and buf[5] in (1, 2) and buf[6] == 1):
            code = int.from_bytes(buf[18:20], "little" if buf[5] == 1 else "big")
            if (code == 3 and buf[4] == 1) or (code in (62, 183) and buf[4] == 2):
                return ELF_MACHINE[code]
    elif len(buf) == 64 and buf[:2] == b"MZ":
        offset, = struct.unpack_from("<I", buf, 60)
        if 64 <= offset <= min(source.WINDOW, member.size-24):
            member.seek(offset)
            pe = member.read(24)
            if pe[:4] == b"PE\0\0":
                return PE_MACHINE.get(int.from_bytes(pe[4:6], "little"))


def storage(info, drivers):
    if drivers.get("viostor") == 0:
        return "virtio-blk-pci"
    info["boot_blockers"].append("virtio_driver_not_boot_enabled")
    info["storage_hint"] = "virtio-blk 有 0x7B INACCESSIBLE_BOOT_DEVICE 风险"
    for name, device in (("vioscsi", "virtio-scsi-pci"), ("stornvme", "nvme"), ("storahci", "ahci"),
                         ("iastorv", "ahci"), ("lsi_sas", "mptsas1068"), ("pciide", "ide-hd"),
                         ("intelide", "ide-hd")):
        if drivers.get(name) == 0:
            return device
    info["boot_blockers"].append("no_known_boot_storage_driver")
    return "unresolved"


def fstab(info, member):
    if member.size > 64*1024:
        info["partial"] = True
        return
    for line in member.read(member.size).splitlines():
        fields = line.split(b"#", 1)[0].split()
        if len(fields) < 2 or not DEVICE.fullmatch(fields[0]):
            continue
        device = fields[0].decode("ascii")
        names = info.setdefault("fstab_devices", [])
        if device not in names:
            if len(names) >= 6 or len(device) > 32:
                info["partial"] = True
                continue
            names.append(device)
        info["fstab_hint"] = "固定盘符需匹配控制器与盘序，核对 sd/SATA 或 SCSI、vd/virtio、nvme/NVMe"
        if fields[1] == b"/":
            info["recommended_storage"] = ("ahci" if device.startswith("/dev/sd") else
                                           "nvme" if device.startswith("/dev/nvme") else "virtio-blk-pci")


def inspect(image):
    layout, parts = volumes.layout(image)
    scheme = layout.get("scheme", "unknown")
    info = dict(scheme=scheme, partitions=len(parts), esp_partitions=[], mbr_active=[], efi_loaders=[],
                boot_blockers=[], recommended_storage="virtio-blk-pci", partial=bool(image.issues))
    mbr = image.at(0, 512)
    for part in layout["partitions"] + layout.get("logical_partitions", []):
        idx = part["index"]
        if part["type"] in ESP:
            if len(info["esp_partitions"]) < 16:
                info["esp_partitions"].append(idx)
            else:
                info["partial"] = True
        if scheme == "MBR" and idx <= 4 and mbr[446+16*(idx-1)] == 0x80:
            info["mbr_active"].append(idx)

    # Inspect encryption markers on every partition even when directory traversal runs out of budget.
    readable = []
    for part in parts:
        idx, at, length = part
        head = image.at(at, min(length, 2048))
        locked = ("BitLocker" if head[3:11] == b"-FVE-FS-" else
                  "LUKS" if head.startswith(b"LUKS\xba\xbe") else None)
        if locked:
            if locked not in info["boot_blockers"]:
                info["boot_blockers"].append(locked)
            info["unlock_required"] = "加密卷需先提供解锁材料，无法直接引导"
        elif headers.is_fat(head) or headers.volume_signature(head) or head[3:11] == b"NTFS    ":
            readable.append(part)
        elif scheme == "unknown" and image.meta["format"] == "RAW" and b"\0" not in head:
            try:
                text = head.decode("utf-8")
            except UnicodeError:
                info["partial"] = True
            else:
                if all(c.isprintable() or c.isspace() for c in text):
                    raise Fault("未发现磁盘结构，不能将纯文本作为引导镜像")
                info["partial"] = True
        else:
            info["partial"] = True

    candidates, systems = [], []
    window = Window(image)
    for part in readable:
        try:
            with closing(BootCatalog(window, part)) as catalog:
                volumes.scan(window, part, catalog)
                for path, member in catalog.files():
                    name = path.partition("/")[2].casefold()
                    if name == SYSTEM:
                        try:
                            current, drivers = hive.storage_drivers(member, member.size, window.check)
                        except Fault:
                            current = None
                        if current is None:
                            info.update(partial=True, system_review=True)
                        else:
                            systems.append((part[0], current, drivers))
                    elif name == "etc/fstab":
                        fstab(info, member)
                    else:
                        basis = "linux_elf" if name in LINUX else "ntoskrnl_pe" if name == KERNEL else "efi_pe"
                        if basis == "efi_pe":
                            if len(encode(info["efi_loaders"]+[path])) <= 384:
                                info["efi_loaders"].append(path)
                            else:
                                info["partial"] = True
                        if arch := machine(member, basis == "linux_elf"):
                            if len(encode(path)) > 192:
                                info["partial"] = True
                                path = None
                            candidates.append((basis, arch, path, part[0]))
                        else:
                            info["partial"] = True
                info["partial"] |= catalog.volume["partial"]
        except Limit:
            info.update(partial=True, budget_exhausted=True)
            break
        except (Fault, AmbiguousVolume):
            info["partial"] = True

    if len(systems) == 1:
        partition, current, drivers = systems[0]
        info.update(system_partition=partition, current_control_set=current, storage_drivers=drivers,
                    recommended_storage=storage(info, drivers))
    elif systems:
        info["boot_blockers"].append("multiple_windows_systems")
        info.update(partial=True, recommended_storage="unresolved")
    # Prefer guest OS binaries over removable-media loaders on multi-architecture ESPs.
    primary = ([c for c in candidates if c[0] != "efi_pe"]
               or [c for c in candidates if c[3] in info["esp_partitions"]] or candidates)
    if len({c[1] for c in primary}) == 1:
        basis, arch, path, partition = primary[0]
        info.update(arch=arch, arch_basis=basis, arch_source=path, arch_partition=partition)
    else:
        info.update(arch="x86_64", arch_basis="fallback_default")
    if len({c[1] for c in candidates}) > 1:
        info.update(arch_conflict=True, partial=True)
    arm = info["arch"] == "aarch64"
    info["accelerator"] = ("hvf" if arm and platform.system() == "Darwin"
                           and platform.machine().lower() in ("arm64", "aarch64") else "tcg")
    return info
