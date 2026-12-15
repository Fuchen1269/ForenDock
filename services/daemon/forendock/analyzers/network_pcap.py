"""Passive offline protocol facts, conservative HTTP object recovery and anomaly triage."""
from __future__ import annotations

import ipaddress
import re
import struct
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser

from ..board import SENSITIVE
from ..native import pcap
from ..native.headers import identify
from ..workspace import reader

TRACK = "network_pcap"
MAX_STREAM = 1024**2
MAX_BYTES = 16 * MAX_STREAM
LABEL = re.compile(rb"[\w.-]{1,253}\Z", re.ASCII)


def dns_question(data):
    if len(data) < 17 or data[4:6] == b"\0\0":
        return None
    pos, pieces, seen, end = 12, [], set(), None
    while pos < len(data) and pos not in seen and len(seen) < 128:
        seen.add(pos)
        length = data[pos]
        if length == 0:
            end = end or pos+1
            break
        if length & 0xc0 == 0xc0:
            if pos+2 > len(data):
                return None
            end = end or pos+2
            pos = ((length & 63) << 8) | data[pos+1]
            continue
        if length > 63 or pos+1+length > len(data):
            return None
        pieces.append(data[pos+1:pos+length+1])
        pos += length+1
    else:
        return None
    domain = b".".join(pieces)
    if not LABEL.fullmatch(domain) or end+4 > len(data):
        return None
    return {"name": domain.decode("ascii").lower(), "response": bool(data[2] & 128),
            "type": int.from_bytes(data[end:end+2], "big"), "rcode": data[3] & 15}


def tls_name(data):
    if len(data) < 48 or data[:2] != b"\x16\x03" or data[5] != 1:
        return None
    end = min(5+int.from_bytes(data[3:5], "big"), 9+int.from_bytes(data[6:9], "big"))
    if end > len(data):
        return None
    p = 43
    for width in (1, 2, 1):
        if p+width > end:
            return None
        p += width + int.from_bytes(data[p:p+width], "big")
    if p+2 > end:
        return None
    end = min(end, p+2+int.from_bytes(data[p:p+2], "big"))
    p += 2
    while p+4 <= end:
        typ, length = struct.unpack_from(">HH", data, p)
        p += 4
        if p+length > end:
            return None
        if typ == 0 and length >= 5 and data[p+2] == 0:
            size = int.from_bytes(data[p+3:p+5], "big")
            host = data[p+5:p+5+size]
            if size+5 <= length and LABEL.fullmatch(host):
                return host.decode().lower()
        p += length
    return None


def chunked(data, pos):
    out = bytearray()
    for _ in range(4096):
        end = data.find(b"\r\n", pos, pos+80)
        if end < 0:
            return None
        token = data[pos:end].split(b";", 1)[0]
        if not re.fullmatch(rb"[0-9a-fA-F]{1,8}", token):
            return None
        n = int(token, 16)
        pos = end+2
        if n == 0:
            # Trailer values are deliberately ignored. Consume their boundary only.
            limit = pos+16384
            while pos < limit:
                end = data.find(b"\r\n", pos, limit)
                if end < 0:
                    return None
                if end == pos:
                    return bytes(out), pos+2
                if b":" not in data[pos:end]:
                    return None
                pos = end+2
            return None
        if n > MAX_STREAM-len(out) or pos+n+2 > len(data) or data[pos+n:pos+n+2] != b"\r\n":
            return None
        out.extend(data[pos:pos+n])
        pos += n+2
    return None


def dechunk(data):
    part = chunked(data, 0)
    return part[0] if part else None


def http_frame(payload, pos):
    """Return explicit wire boundaries. Never resynchronize by searching through bodies."""
    line = pcap.HTTP.match(payload[pos:pos+4096])
    if not line:
        return None
    end = payload.find(b"\r\n\r\n", pos, pos+16388)
    if end < 0:
        return None
    header = payload[pos:end]
    body_start = end+4
    fields = {}
    for row in header.split(b"\r\n")[1:]:
        k, colon, value = row.partition(b":")
        if not colon:
            return None
        key = k.lower()
        if not re.fullmatch(rb"[a-z0-9!#$%&'*+.^_\x60|~-]+", key):
            return None
        if key in (b"content-length", b"transfer-encoding", b"content-encoding", b"content-type") and key in fields:
            return None
        fields[key] = value.strip()
    status = int(line[3]) if line[3] else None
    if status == 101:
        return None
    if status and (status < 200 or status in (204, 304)):
        body, after = b"", body_start
    elif b"transfer-encoding" in fields:
        if b"content-length" in fields or fields[b"transfer-encoding"].lower() != b"chunked":
            return None
        framed = chunked(payload, body_start)
        if not framed:
            return None
        body, after = framed
    else:
        count = fields.get(b"content-length", b"" if status else b"0")
        if not re.fullmatch(rb"[0-9]{1,9}", count) or int(count) > min(len(payload)-body_start, MAX_STREAM):
            return None
        after = body_start+int(count)
        body = payload[body_start:after]
    return line, fields, body, body_start, after


def decompress(body, coding, limit):
    if coding == b"identity":
        return body if len(body) <= limit else None
    if coding not in (b"gzip", b"deflate") or not limit:
        return None
    inflater = zlib.decompressobj(31 if coding == b"gzip" else 15)
    try:
        expanded = inflater.decompress(body, limit+1)
    except zlib.error:
        return None
    if inflater.eof and len(expanded) <= limit and not inflater.unused_data:
        return expanded
    return None


@dataclass
class DecodeBudget:
    available: int = MAX_BYTES


@dataclass
class Message:
    number: int
    start: int
    body_start: int
    method: bytes | None
    target: bytes | None
    status: bytes | None
    mime: bytes
    content: bytes | None
    coding: str


def messages(payload, budget):
    pos = 0
    for index in range(1, 65):
        if pos >= len(payload) or budget.available <= 0:
            return
        frame = http_frame(payload, pos)
        if not frame:
            return
        line, fields, body, body_start, after = frame
        coding = fields.get(b"content-encoding", b"identity").lower()
        mime = fields.get(b"content-type", b"application/octet-stream")
        decoded = None
        if body:
            limit = min(MAX_STREAM, budget.available)
            decoded = decompress(body, coding, limit)
            budget.available -= len(decoded) if decoded is not None else limit
        yield Message(index, pos, body_start, *line.groups(), mime, decoded, coding.decode("ascii", "replace"))
        pos = after


def http_body(payload):
    return next(((m.mime, m.content) for m in messages(payload, DecodeBudget(MAX_STREAM)) if m.content), None)


def objects(content_type, body):
    if content_type.lower().startswith(b"multipart/form-data"):
        if len(content_type) > 256 or body.lower().count(b"content-disposition:") > 32:
            return
        envelope = b"Content-Type: " + content_type + b"\r\nMIME-Version: 1.0\r\n\r\n"
        doc = BytesParser(policy=policy.default).parsebytes(envelope+body)
        if doc.defects or not doc.is_multipart() or len(doc.get_payload()) > 32:
            return
        for part in doc.iter_parts():
            if part.get_filename() and not part.is_multipart():
                yield part.get_content_type(), part.get_payload(decode=True)
    else:
        yield content_type.split(b";", 1)[0].decode("ascii", "replace").lower(), body


def recoverable(data, mime):
    if not data or len(data) > MAX_STREAM:
        return None
    identified = identify(data[:128], data[-512:])
    if not identified.repair and identified.kind in ("png", "jpeg", "gif", "pdf"):
        return identified.kind
    if mime in ("text/plain", "text/csv") and len(data) <= 65536:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            return None
        if not SENSITIVE.search(text) and all(c.isprintable() or c in "\t\r\n" for c in text):
            return "txt" if mime == "text/plain" else "csv"
    return None


class Observer:
    def __init__(self, ctx):
        self.ctx = ctx
        self.flows, self.dns = {}, []
        self.destinations = defaultdict(set)
        self.spent = 0

    def packet(self, src, dst, proto, block, number, offset):
        if number % 4096 == 0:
            self.ctx.check()
        if len(block) < 8:
            return
        sport, dport = struct.unpack_from(">HH", block)
        if proto == 17:
            if 53 in (sport, dport) and len(self.dns) < 100:
                n = struct.unpack_from(">H", block, 4)[0]
                if question := dns_question(bytes(block[8:n])):
                    self.dns.append(dict(question, packet=number, offset=offset))
            return
        if len(block) < 20:
            return
        start = (block[12] >> 4)*4
        if not 20 <= start <= len(block):
            return
        if len(self.destinations) < 128 and len(self.destinations[src, dst]) < 256:
            self.destinations[src, dst].add(dport)
        if len(block) == start or self.spent >= MAX_BYTES:
            return
        k = src, sport, dst, dport
        if k not in self.flows:
            if len(self.flows) >= 128:
                return
            self.flows[k] = pcap.Flow(number, offset, limit=MAX_STREAM, max_segments=1024)
        flow = self.flows[k]
        seq = (struct.unpack_from(">I", block, 4)[0] + bool(block[13] & 2)) % 2**32
        before = flow.retained
        flow.add(seq, bytes(block[start:start+min(MAX_STREAM, MAX_BYTES-self.spent)]), number, offset)
        self.spent += flow.retained-before

    def publish(self):
        ctx = self.ctx
        applications = Counter()
        for q in self.dns:
            applications["DNS"] += 1
            ctx.add(TRACK, "dns", q, offset=q["offset"])
        findings = Counter()
        if self.destinations:
            fanout = max(map(len, self.destinations.values()))
            if fanout >= 8:
                findings["multi_port_fanout"] = fanout
        failed, routes, extracted = 0, set(), 0
        budget = DecodeBudget()
        for (src, sport, dst, dport), stream in self.flows.items():
            ctx.check()
            payload, gap = stream.contiguous()
            if gap:
                findings["conflicting_overlap" if stream.conflict else "segment_gap"] += 1
                continue
            if domain := tls_name(payload):
                applications["TLS SNI"] += 1
                packet, offset = stream.source_at(0)
                ctx.add(TRACK, "tls_sni", {"name": domain, "packet": packet}, offset=offset)
            if (b"uid=" in payload and b"gid=" in payload) or b"Microsoft Windows [Version" in payload:
                findings["interactive_output_candidate"] += 1
            for message in messages(payload, budget):
                applications["HTTP"] += 1
                if message.status in (b"403", b"404", b"401"):
                    failed += 1
                elif message.target:
                    routes.add(pcap.route(message.target))
                if not message.content:
                    continue
                if message.method == b"POST" and re.fullmatch(rb"[A-Za-z0-9+/]{96,}={0,2}", message.content):
                    findings["opaque_post_candidate"] += 1
                packet, offset = stream.source_at(message.start)
                body_packet, _ = stream.source_at(message.body_start)
                for typ, data in objects(message.mime, message.content):
                    kind = recoverable(data, typ)
                    if not kind or extracted >= 24:
                        continue
                    extracted += 1
                    meta = {"packet": packet, "offset": offset, "mime": typ[:100], "coding": message.coding,
                            "message": message.number, "body_packet": body_packet, "stream_offset": message.start,
                            "bytes": len(data), "operation": "http-object", "source": str(ipaddress.ip_address(src)),
                            "sport": sport, "destination": str(ipaddress.ip_address(dst)), "dport": dport}
                    item = ctx.ws.derive(ctx.node["uri"], f"http-{packet}-{extracted}.{kind}",
                                         lambda out: out.write(data), kind, metadata=meta)
                    ctx.add(TRACK, "http_file", dict(meta, derived=item["uri"], sha256=item["sha256"]), offset=offset)
        if failed >= 4 and len(routes) >= 4:
            findings["repeated_http_errors"] = failed
        if findings:
            ctx.add(TRACK, "traffic_review", {"signals": dict(findings), "conclusive": False,
                                              "note": "需结合时间线和业务语义复核，不能单凭这些信号定性"})
        if self.spent >= MAX_BYTES or not budget.available or any(f.truncated for f in self.flows.values()):
            ctx.add(TRACK, "stream_limit", {"bytes": self.spent, "decoded_budget": MAX_BYTES-budget.available,
                                            "partial": True})
        return dict(applications)


def analyze(ctx, path):
    inspector = Observer(ctx)
    with reader(path) as f:
        summary = pcap.analyze(f, inspector)
    flows = summary.pop("tcp_flows")
    annotations = summary.pop("annotations", [])
    summary["applications"] = inspector.publish()
    ctx.add(TRACK, "capture", summary, offset=summary.get("first_offset", 0))
    for note in annotations:
        ctx.add(TRACK, "pcap_note", note, offset=note["offset"])
    if summary.get("omitted_annotations"):
        ctx.add(TRACK, "stream_limit", {"omitted_annotations": summary["omitted_annotations"], "partial": True})
    for flow in flows:
        ctx.add(TRACK, "tcp", flow, offset=flow["offset"])
