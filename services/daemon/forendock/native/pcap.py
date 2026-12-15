"""Streaming PCAP and PCAPNG reader. Retain only bounded protocol metadata."""
from __future__ import annotations

import ipaddress
import re
import struct
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime

from ..board import SENSITIVE
from ..protocol import Fault
from .headers import MAGIC, PCAP
from .media import exact

NANO = 1_000_000_000
MAX_BLOCK = 16 * 1024**2
MAX_FLOWS = 128
PREFIX = 8192
MAX_ANNOTATIONS = 256
MAX_ANNOTATION_BYTES = 1024**2
HTTP = re.compile(rb"(?:\A|\r\n)(?:(GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD|CONNECT|TRACE) ([^\s]{1,2048}) HTTP/1\.[01]|HTTP/1\.[01] ([1-5]\d\d)(?:[^\r\n]{0,120}))\r\n")
HOST = re.compile(rb"(?im)^host:[ \t]*([A-Za-z0-9.-]{1,180})(?::\d{1,5})?\r?$")


def seconds(ns):
    return f"{'-' if ns < 0 else ''}{abs(ns)//NANO}.{abs(ns)%NANO:09d}".rstrip("0").rstrip(".")


def iso(ns):
    try:
        moment = datetime.fromtimestamp(ns // NANO, UTC).strftime("%Y-%m-%dT%H:%M:%S")
        return moment + f".{ns%NANO:09d}Z"
    except (ValueError, OverflowError, OSError):
        return None


def text(raw):
    value = raw.decode("utf8", "replace")
    return "[已隐去]" if SENSITIVE.search(value) else value


def route(target):
    # Never persist a query string, request body, unrestricted path values or auth headers.
    path = target.split(b"?", 1)[0].split(b"#", 1)[0]
    if not path.startswith(b"/"):
        return "[已隐去]"
    safe = []
    for part in path.split(b"/")[1:7]:
        if re.fullmatch(rb"[a-zA-Z._-]{0,24}|v[0-9]{1,2}", part):
            safe.append(part.decode("ascii"))
        else:
            safe.append("{…}")
    return "/" + "/".join(safe)


@dataclass
class Flow:
    first_packet: int
    offset: int
    segments: dict[int, bytes] = field(default_factory=dict)
    payload_bytes: int = 0
    packets: int = 0
    retained: int = 0
    duplicates: int = 0
    truncated: bool = False
    limit: int = PREFIX
    max_segments: int = 128
    conflict: bool = False
    start_ns: int | None = None
    end_ns: int | None = None
    origins: dict[int, tuple[int, int]] = field(default_factory=dict)
    ranges: list[tuple[int, int, int, int]] = field(default_factory=list)

    def add(self, seq, data, packet=None, offset=None, *, ns=None):
        self.packets += 1
        if ns is not None:
            self.start_ns = ns if self.start_ns is None else min(self.start_ns, ns)
            self.end_ns = ns if self.end_ns is None else max(self.end_ns, ns)
        self.payload_bytes += len(data)
        if not data:
            return
        previous = self.segments.get(seq)
        if previous is not None:
            self.duplicates += 1
            if previous[:len(data)] != data[:len(previous)]:
                self.conflict = True
            if len(previous) >= len(data):
                return
            self.retained -= len(previous)
        if self.retained >= self.limit or (previous is None and len(self.segments) >= self.max_segments):
            self.truncated = True
            return
        chunk = data[:self.limit - self.retained]
        self.truncated |= len(data) > len(chunk)
        self.retained += len(chunk)
        self.segments[seq] = chunk
        if packet is not None and offset is not None:
            self.origins[seq] = (packet, offset)

    def contiguous(self):
        payload = bytearray()
        self.ranges.clear()
        gap = False
        if self.segments:
            anchor = next(iter(self.segments))
            # Sort modulo 2^32 around the first seen sequence, including wrap-around.
            parts = sorted((((s-anchor+2**31) % 2**32 - 2**31), s, data)
                           for s, data in self.segments.items())
            base = parts[0][0]
            for pos, seq, data in parts:
                overlap = len(payload) - (pos-base)
                if overlap < 0:
                    gap = True
                    break
                if overlap and payload[pos-base:pos-base+len(data)] != data[:overlap]:
                    self.conflict = True
                if len(data) > overlap and seq in self.origins:
                    self.ranges.append((len(payload), pos-base+len(data), *self.origins[seq]))
                payload.extend(data[overlap:])
        return bytes(payload), gap or self.conflict

    def source_at(self, position):
        for start, end, packet, offset in self.ranges:
            if start <= position < end:
                return packet, offset
        return self.first_packet, self.offset

    def summarize(self, addresses):
        payload, gap = self.contiguous()
        http = []
        for match in HTTP.finditer(payload):
            method, target, status = match.groups()
            if method:
                item = {"method": method.decode(), "route": route(target)}
                end = payload.find(b"\r\n\r\n", match.end()-2)
                if end >= 0 and (host := HOST.search(payload[match.end():end])):
                    item["host"] = host[1].decode().lower()
            else:
                item = {"status": int(status)}
            http.append(item)
            if len(http) >= 16:
                break
        src, sport, dst, dport = addresses
        info = {"source": src, "sport": sport, "destination": dst, "dport": dport,
                "first_packet": self.first_packet, "offset": self.offset, "packets": self.packets,
                "payload_bytes": self.payload_bytes, "duplicate_sequences": self.duplicates,
                "incomplete": gap or self.truncated, "conflicting_overlap": self.conflict, "http": http}
        if self.start_ns is not None:
            info.update(start_epoch=seconds(self.start_ns), end_epoch=seconds(self.end_ns),
                        duration=seconds(self.end_ns-self.start_ns))
        if payload and not http:
            token = bytes(payload[:16]).split(b" ", 1)[0].split(b"\r", 1)[0]
            if token in (b"EHLO", b"HELO", b"QUIT", b"NOOP", b"PING", b"PONG", b"OPTIONS"):
                info["plaintext_verb"] = token.decode()
        return info


class Capture:
    def __init__(self, observer=None):
        self.observer = observer
        self.count = self.octets = self.skipped = 0
        self.start = self.end = None
        self.first = self.last = None
        self.first_offset = self.last_offset = None
        self.counters = Counter()
        self.flows = {}
        self.os, self.comments, self.notes = [], [], []
        self.annotations = []
        self.annotation_bytes = self.omitted = 0
        self.dropped = self.no_clock = 0

    def note(self, field, raw, offset, section, **location):
        if len(self.annotations) >= MAX_ANNOTATIONS or self.annotation_bytes+len(raw) > MAX_ANNOTATION_BYTES:
            self.omitted += 1
            return
        self.annotation_bytes += len(raw)
        value = text(raw)
        (self.comments if field == "comment" else self.os).append(value)
        self.annotations.append({"field": field, "text": value, "bytes": len(raw), "offset": offset,
                                 "section": section, **location})

    def packet(self, link, frame, ns, offset):
        self.count += 1
        self.octets += len(frame)
        if self.count == 1:
            self.first, self.first_offset = ns, offset
        self.last, self.last_offset = ns, offset
        if ns is None:
            self.no_clock += 1
        else:
            if self.start is None or ns < self.start:
                self.start = ns
            if self.end is None or ns > self.end:
                self.end = ns
        try:
            self.protocol(link, frame, offset, ns)
        except (IndexError, ValueError, struct.error):
            self.skipped += 1

    def protocol(self, link, frame, offset, ns=None):
        if link == 1:  # Ethernet, up to two VLAN tags
            self.counters["Ethernet"] += 1
            pos = 14
            typ = struct.unpack_from(">H", frame, 12)[0]
            for _ in range(2):
                if typ not in (0x8100, 0x88a8):
                    break
                self.counters["VLAN"] += 1
                typ = struct.unpack_from(">H", frame, pos+2)[0]
                pos += 4
        elif link in (101, 228, 229):
            pos, typ = 0, (0x800 if frame[0] >> 4 == 4 else 0x86dd)
        elif link in (113, 276):
            pos = 16 if link == 113 else 20
            typ = struct.unpack_from(">H", frame, 14 if link == 113 else 0)[0]
        else:
            self.counters["other_link"] += 1
            return
        ip = memoryview(frame)[pos:]
        if typ == 0x800:
            self.counters["IPv4"] += 1
            ihl = (ip[0] & 15) * 4
            length, _, flags = struct.unpack_from(">HHH", ip, 2)
            if ip[0] >> 4 != 4 or not 20 <= ihl <= length or ihl > len(ip):
                raise ValueError
            if flags & 0x3fff:
                self.counters["fragment"] += 1
                return
            proto, src, dst, trans = ip[9], ip[12:16], ip[16:20], ip[ihl:length]
        elif typ == 0x86dd:
            self.counters["IPv6"] += 1
            if len(ip) < 40 or ip[0] >> 4 != 6:
                raise ValueError
            proto, src, dst = ip[6], ip[8:24], ip[24:40]
            trans = ip[40:40+struct.unpack_from(">H", ip, 4)[0]]
        else:
            self.counters["ARP" if typ == 0x806 else "other_network"] += 1
            return
        if self.observer is not None and proto in (6, 17):
            self.observer.packet(bytes(src), bytes(dst), proto, trans, self.count, offset)
        if proto != 6:
            self.counters[{1: "ICMP", 17: "UDP", 58: "ICMPv6"}.get(proto, "other_ip")] += 1
            return
        self.counters["TCP"] += 1
        sport, dport, seq = struct.unpack_from(">HHI", trans)
        start = (trans[12] >> 4) * 4
        if not 20 <= start <= len(trans):
            raise ValueError
        addresses = bytes(src), sport, bytes(dst), dport
        if addresses not in self.flows:
            if len(self.flows) >= MAX_FLOWS:
                self.dropped += 1
                return
            self.flows[addresses] = Flow(self.count, offset)
        self.flows[addresses].add((seq + bool(trans[13] & 2)) % 2**32, bytes(trans[start:]), ns=ns)

    def summary(self, kind):
        flows = [flow.summarize((str(ipaddress.ip_address(a)), b, str(ipaddress.ip_address(c)), d))
                 for (a, b, c, d), flow in self.flows.items()]
        data = {"format": kind, "packets": self.count, "captured_bytes": self.octets,
                "untimed": self.no_clock, "malformed": self.skipped,
                "protocols": dict(self.counters), "os": self.os, "comments": self.comments,
                "tcp_flows": flows, "flow_limit_packets": self.dropped, "notes": self.notes,
                "http_messages": sum(len(f["http"]) for f in flows)}
        if self.annotations or self.omitted:
            data.update(annotations=self.annotations, omitted_annotations=self.omitted)
        if self.count:
            data.update(first_epoch=seconds(self.first) if self.first is not None else None,
                        last_epoch=seconds(self.last) if self.last is not None else None,
                        first_offset=self.first_offset, last_offset=self.last_offset)
        if self.start is not None:
            data.update(start_utc=iso(self.start), end_utc=iso(self.end),
                        start_epoch=seconds(self.start), end_epoch=seconds(self.end),
                        duration=seconds(self.end-self.start))
        return data


def classic(stream, magic, cap):
    order, scale = PCAP[magic]
    major, minor, _, _, snaplen, link = struct.unpack(order+"HHIIII", exact(stream, 20))
    if (major, minor) != (2, 4):
        raise Fault("不支持的 PCAP 版本")
    link &= 0xffff
    while True:
        offset = stream.tell()
        header = stream.read(16)
        if not header:
            break
        if len(header) != 16:
            raise Fault("PCAP 包头截断")
        sec, frac, length, wire = struct.unpack(order+"IIII", header)
        if length > min(snaplen, MAX_BLOCK, wire) or frac >= scale:
            raise Fault("PCAP 包长或时间非法")
        cap.packet(link, exact(stream, length), sec*NANO + frac*(NANO//scale), offset)


def options(order, data, start):
    pos = count = 0
    while pos < len(data):
        count += 1
        if count > 4096:
            raise Fault("PCAPNG 块内选项数超限")
        if len(data)-pos < 4:
            raise Fault("PCAPNG 选项头截断")
        k, n = struct.unpack_from(order+"HH", data, pos)
        if not k:
            if n:
                raise Fault("PCAPNG 选项结束标记无效")
            return
        pos += 4
        if pos + n > len(data):
            raise Fault("PCAPNG 选项长度错误")
        yield k, data[pos:pos+n], start+pos
        pos += (n+3) & ~3


def pcapng(stream, cap):
    order, interfaces, number = None, [], 0
    while True:
        offset = stream.tell()
        start = stream.read(12)
        if not start:
            break
        if len(start) != 12:
            raise Fault("PCAPNG 块头截断")
        section = start[:4] == MAGIC["pcapng"][0]
        if section:
            number += 1
            order = {b"\x4d\x3c\x2b\x1a": "<", b"\x1a\x2b\x3c\x4d": ">"}.get(start[8:])
            interfaces = []
        if not order:
            raise Fault("PCAPNG 大小端标记错误")
        kind, size = struct.unpack_from(order+"II", start)
        if size % 4 or not 12 <= size <= MAX_BLOCK:
            raise Fault("PCAPNG 块长度错误")
        if size == 12:
            if section or start[4:8] != start[8:12]:
                raise Fault("PCAPNG 空块错误")
            continue
        body = start[8:] + exact(stream, size-16)
        if exact(stream, 4) != start[4:8]:
            raise Fault("PCAPNG 块尾长度不匹配")
        if section:
            if len(body) < 16 or struct.unpack_from(order+"H", body, 4)[0] != 1:
                raise Fault("PCAPNG 段版本错误")
            for k, raw, pos in options(order, body[16:], offset+24):
                if k in (1, 3):
                    cap.note("comment" if k == 1 else "os", raw, pos, number)
        elif kind == 1:
            if len(body) < 8 or len(interfaces) >= 8192:
                raise Fault("PCAPNG 接口描述无效")
            link, _, snaplen = struct.unpack_from(order+"HHI", body)
            scale, shift = 10**6, 0
            for k, raw, pos in options(order, body[8:], offset+16):
                if k == 9 and len(raw) == 1:
                    scale = (2 if raw[0] & 128 else 10) ** (raw[0] & 127)
                    if NANO % scale and "时间截至纳秒" not in cap.notes:
                        cap.notes.append("时间截至纳秒")
                elif k == 14 and len(raw) == 8:
                    shift = struct.unpack(order+"q", raw)[0]
                elif k in (1, 12):
                    cap.note("comment" if k == 1 else "os", raw, pos, number, interface=len(interfaces))
            interfaces.append((link, scale, shift, snaplen))
        elif kind in (2, 6):
            if len(body) < 20:
                raise Fault("PCAPNG 包头过短")
            ident, hi, lo, n, wire = struct.unpack_from(order+"IIIII", body)
            if kind == 2:
                ident = struct.unpack_from(order+"H", body)[0]
            if ident >= len(interfaces) or n > min(wire, len(body)-20):
                raise Fault("PCAPNG 包长或接口索引错误")
            link, scale, shift, snaplen = interfaces[ident]
            if snaplen and n > snaplen:
                raise Fault("PCAPNG 包长超出截取范围")
            ns = shift * NANO + ((hi << 32) + lo) * NANO // scale
            cap.packet(link, body[20:20+n], ns, offset)
            end = 20+((n+3) & ~3)
            for k, raw, pos in options(order, body[end:], offset+8+end):
                if k == 1:
                    cap.note("comment", raw, pos, number, interface=ident, packet=cap.count)
        elif kind == 3:
            if not interfaces or len(body) < 4:
                raise Fault("PCAPNG 简单包缺少接口")
            link, _, _, snaplen = interfaces[0]
            n = struct.unpack_from(order+"I", body)[0]
            n = min(n, snaplen or n)
            if n > len(body)-4:
                raise Fault("PCAPNG 简单包截断")
            cap.packet(link, body[4:4+n], None, offset)


def analyze(stream, observer=None):
    cap = Capture(observer)
    signature = exact(stream, 4)
    if signature in PCAP:
        classic(stream, signature, cap)
        return cap.summary("pcap")
    if signature == MAGIC["pcapng"][0]:
        stream.seek(0)
        pcapng(stream, cap)
        return cap.summary("pcapng")
    raise Fault("不支持的抓包格式")
