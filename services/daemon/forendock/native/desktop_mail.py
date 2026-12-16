"""Read RFC messages and the NDB/PC metadata of local Outlook stores."""
from __future__ import annotations

import hashlib
import re
import struct
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime
from email import policy
from email.errors import MessageError
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from ipaddress import ip_address

from ..protocol import Fault, encode
from ..timeline import source_clock
from .members import verified_stream

TRACK = "computer"
MIB = 1024**2
EML_MAX_BYTES = 16*MIB
MBOX_MAX_BYTES = 32*MIB
MBOX_MAX_MESSAGES = 512
MAX_PREVIEW = 2048
MAX_ATTACHMENTS = 16
MAX_ATTACHMENT_BYTES = 4*MIB
MAX_NODES = 4096
MAX_MESSAGES = 256
MAX_DEPTH = 8
HEADER = re.compile(rb"([!-9;-~]{1,998}):")
ENVELOPE = re.compile(rb"^From [^\r\n]{1,4096}\r?\n(?=[!-9;-~]{1,998}:)", re.M)
FIELDS = {"message-id", "from", "to", "cc", "bcc", "reply-to", "in-reply-to", "references", "subject"}
MIME_ERRORS = (ValueError, TypeError, LookupError, OverflowError, RecursionError, MessageError,
               AttributeError, AssertionError)


def _looks_like_mail(head):
    if not HEADER.match(head):
        return False
    keys = set()
    for line in head.splitlines():
        if not line:
            break
        if line.startswith((b" ", b"\t")):
            continue
        match = HEADER.match(line)
        if not match or b"\0" in line:
            return False
        if (field := match[1].lower()) in (b"from", b"date", b"message-id", b"mime-version"):
            keys.add(field)
    return len(keys) >= 2


def _date(raw):
    # A DateHeader may normalize an unknown zone. Always parse the source field.
    local = {"local_time_raw": raw, "timezone_explicit": False}
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            return local
        dt = dt.astimezone(UTC)
    except (ValueError, OverflowError, TypeError, IndexError):
        return dict(local, invalid_time=True)
    delta = dt - datetime(1970, 1, 1, tzinfo=UTC)
    return {"timestamp_raw": raw, "timezone_explicit": True,
            "timestamp_utc": dt.isoformat().replace("+00:00", "Z"),
            "epoch": str(delta.days*86400 + delta.seconds)}


def _received(raw):
    route, separator, stamp = raw.rpartition(";")
    if not separator:
        route = raw
    hop = {"raw": raw}
    if separator and stamp.strip():
        hop.update(_date(stamp.strip()))
    comments = re.findall(r"\(([^()]*)\)", route)
    tokens = re.sub(r"\([^()]*\)", " ", route)
    for name, key in (("from", "from_host"), ("by", "by_host"), ("with", "with_proto")):
        if match := re.search(rf"(?:^|\s){name}\s+([^\s();]+)", tokens, re.I):
            hop[key] = match[1]
    addresses = []
    for comment in comments:
        for token in re.split(r"[\s\[\],]+", comment):
            if token.lower().startswith("ipv6:"):
                token = token[5:]
            if not 2 <= len(token) <= 45 or not ("." in token or ":" in token):
                continue
            try:
                ip_address(token)
            except ValueError:
                continue
            addresses.append(token)
    if addresses:
        hop["ip"] = addresses[0]
        if len(addresses) > 1:
            hop["ips"] = addresses
    return hop


@dataclass
class _MimeBudget:
    parts: int = 1024
    headers: int = 8192
    header_bytes: int = MIB


class _Part(EmailMessage):
    """Bound the tree as BytesParser constructs it, before walking the MIME body."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.depth = 0
        self.budget = _MimeBudget()

    def attach(self, child):
        # Share counters, not a reference to the root message and its payloads.
        child.budget = self.budget
        child.depth = self.depth + 1
        self.budget.parts -= 1
        if child.depth > 24 or self.budget.parts < 0:
            raise ValueError("MIME nesting or part limit")
        super().attach(child)

    def set_raw(self, name, value):
        self.budget.headers -= 1
        self.budget.header_bytes -= len(name) + len(value)
        if self.budget.headers < 0 or self.budget.header_bytes < 0 or len(value) > 65536:
            raise ValueError("MIME header limit")
        super().set_raw(name, value)

    def get_content_maintype(self):
        # Keep attached messages as octets. Serializing a nested Message again
        # would change its folded headers, transfer encoding or line endings.
        kind = super().get_content_maintype()
        return "application" if kind == "message" else kind


class _Preview:
    def __init__(self):
        self.preview = ""
        self.length = 0

    def append(self, text):
        self.length += len(text)
        if len(self.preview) < MAX_PREVIEW:
            self.preview += text[:MAX_PREVIEW-len(self.preview)]


class _HTMLText(HTMLParser):
    """Collect visible character data without resolving URLs or rendering markup."""
    def __init__(self, output):
        super().__init__(convert_charrefs=True)
        self.output = output
        self.hidden = []

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "script", "style", "template"}:
            if len(self.hidden) >= 64:
                raise ValueError("HTML nesting limit")
            self.hidden.append(tag)
        elif not self.hidden and tag in {"br", "p", "div", "li", "tr"} and self.output.length:
            self.output.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()

    def handle_data(self, data):
        if not self.hidden:
            self.output.append(data)


def _headers(message, data):
    fields, received = {}, []
    for name, value in message.raw_items():
        key = name.lower()
        if key not in FIELDS and key not in ("date", "received"):
            continue
        raw = re.sub(r"\r?\n|\r", "", value).encode("ascii", "surrogateescape").decode("utf8", "replace")
        if key == "received":
            received.append(_received(raw))
        elif key == "date":
            fields.setdefault("date", []).append(raw)
        else:
            try:
                decoded = str(policy.default.header_fetch_parse(name, value))
                decoded.encode("utf8")
            except MIME_ERRORS:
                data["partial"] = True
                decoded = raw
            fields.setdefault(key.replace("-", "_"), []).append(decoded)
    data.update({name: values[0] for name, values in fields.items()})
    if repeats := {name: values for name, values in fields.items() if len(values) > 1}:
        data["repeated_headers"] = repeats
    if "date" in fields:
        if len(set(fields["date"])) == 1:
            data.update(_date(data["date"]))
        else:
            data.update(partial=True, timezone_explicit=False)
    data["received"] = received


def _body(message, data, check, extract):
    text, html, attachments, files = _Preview(), _Preview(), [], []
    defects = set()
    for part in message.walk():
        check()
        if part.is_multipart():
            defects.update(type(defect).__name__ for defect in part.defects)
            continue
        try:
            media = part.get_content_type()
            if media.startswith("multipart/"):
                # Missing boundaries leave an opaque parent, not an attachment.
                defects.add("InvalidMultipart")
                continue
            filename = part.get_filename()
            if filename:
                filename.encode("utf8")
            blob = part.get_payload(decode=True)
            if (part.get_content_disposition() == "attachment" or filename is not None
                    or media not in ("text/plain", "text/html")):
                info = dict(filename=filename, content_type=media, size=len(blob),
                            sha256=hashlib.sha256(blob).hexdigest())
                attachments.append(info)
                if extract and 0 < len(blob) <= MAX_ATTACHMENT_BYTES and len(files) < MAX_ATTACHMENTS:
                    files.append((len(attachments), info, blob))
            else:
                try:
                    value = blob.decode(part.get_content_charset() or "utf8")
                    if re.search("[\ud800-\udfff]", value):
                        raise UnicodeError("invalid code point")
                except (LookupError, UnicodeError, ValueError):
                    value = blob.decode("utf8", "replace")
                    defects.add("InvalidCharset")
                if media == "text/html":
                    parser = _HTMLText(html)
                    parser.feed(value)
                    parser.close()
                else:
                    text.append(value)
        except MIME_ERRORS as exc:
            # A malformed sibling must not hide later valid attachments.
            defects.add("MIMEPart"+type(exc).__name__)
        defects.update(type(defect).__name__ for defect in part.defects)
    if defects:
        data.update(partial=True, defects=sorted(defects))
    data.update(text_preview=text.preview, text_length=text.length, html_preview=html.preview,
                html_length=html.length, attachments=attachments, attachment_count=len(attachments))
    return files


def _message(stream, offset, length, check, *, extract=False):
    """Read a single delimited record. Never hash a truncated attachment."""
    data = dict(offset=offset, byte_length=length, partial=False)
    stream.seek(offset)
    truncated = length > EML_MAX_BYTES
    raw = stream.read(min(MIB, EML_MAX_BYTES) if truncated else length)
    if truncated or raw.count(b"\n") + raw.count(b"\r") > 1024**2:
        data.update(partial=True, reason="单封邮件超过读取或行数预算，仅核对信头")
        boundary = re.search(rb"\r?\n\r?\n|\r\r", raw[:MIB])
        if not boundary:
            return data, []
        raw = raw[:boundary.end()]
    try:
        msg = BytesParser(_class=_Part, policy=policy.default).parsebytes(raw)
        _headers(msg, data)
        if "reason" in data:
            return data, []
        if not len(msg):
            data.update(partial=True, reason="缺少 RFC 邮件头")
        files = _body(msg, data, check, extract)
    except Fault:
        raise
    except MIME_ERRORS as exc:
        data.update(partial=True, reason=f"邮件结构无效或超出预算 ({type(exc).__name__})")
        return data, []
    return data, files


def _derive(ctx, files):
    with ctx.ws.transaction():
        for ordinal, info, blob in files:
            ctx.check()
            # Never pass a client-supplied path to the workspace. The original
            # filename remains available in both the fact and its provenance.
            leaf = (info["filename"] or "").replace("\\", "/").rsplit("/", 1)[-1]
            clean = re.sub(r"[^\w.() -]", "_", leaf).strip(" .")
            if not clean or len(clean.encode()) > 180:
                clean = f"attachment-{ordinal}.bin"
            details = dict(info, operation="email_attachment", ordinal=ordinal)
            namespace = hashlib.sha256(encode(details)).hexdigest()[:32]
            child = ctx.ws.derive(ctx.node["uri"], clean, lambda out: out.write(blob), None,
                                  namespace=namespace, metadata=details)
            info["derived_uri"] = child["uri"]


def _envelopes(stream, end, check):
    """Recognize an entire From_ line and the following field across chunk boundaries."""
    pos, tail, previous = 0, b"", -1
    while pos < end:
        check()
        chunk = stream.read(min(65536, end-pos))
        if not chunk:
            break
        base = pos-len(tail)
        block = tail + chunk
        # Keep the preceding newline too. A window starting inside a long
        # physical line must never create a spurious separator at index zero.
        for match in ENVELOPE.finditer(block, 1 if base else 0):
            offset = base + match.start()
            if offset > previous:
                previous = offset
                yield offset, base + match.end()
        pos += len(chunk)
        tail = block[-5120:]


def _mbox(stream, size, check):
    end = min(size, MBOX_MAX_BYTES)
    positions, rows = [], []
    for envelope, start in _envelopes(stream, end, check):
        positions.append((envelope, start))
        if len(positions) > MBOX_MAX_MESSAGES:
            break
    resume, reason = None, None
    if len(positions) > MBOX_MAX_MESSAGES or end < size:
        resume = positions[-1][0] if positions else 0
        reason = "邮件条数超限" if len(positions) > MBOX_MAX_MESSAGES else "扫描字节超限"
    remaining = 12*MIB
    for i, (envelope, start) in enumerate(positions):
        check()
        if envelope == resume:
            break
        stop = positions[i+1][0] if i+1 < len(positions) else size
        data, _ = _message(stream, start, stop-start, check)
        data.update(envelope_offset=envelope, envelope_length=start-envelope, message_index=i+1)
        remaining -= len(encode(data))
        if remaining < 0:
            resume = envelope
            reason = "邮件索引展开字节超限"
            break
        rows.append(data)
    invalid_prefix = size > 0 and (not positions or positions[0][0] != 0)
    partial = resume is not None or invalid_prefix or any(row["partial"] for row in rows)
    summary = dict(messages=len(rows), partial=partial, next_offset=resume)
    if reason:
        summary["reason"] = reason
    elif invalid_prefix:
        summary["reason"] = "起始分隔行或 RFC 邮件头无效"
    return summary, rows


# MS-PST §§5.1–5.2, NDB byte permutations R and S. Derive I from R so the
# two directions cannot diverge. Internal blocks and BTree pages are plain.
_R = bytes.fromhex(
    "41361362a8216ebbf416cc047f64e85d1ef2cb2a74c55e35d295479e962d9a88"
    "4c7d843fdbac31b6485ff6c4d8398be7233b388ec8c1df25b120a546604e9cfb"
    "aad35651457c550007c92b9d859b09a08fadb30f63ab894bd7a7155a716642bf"
    "264a6b98faea7753b270052cfd593a867ece06eb827857c78d43afb41cd45bcd"
    "e2e9274fc3087280cfb0eff5286dbe304d3492d50e3c2232e5e4f99fc2d10a81"
    "12e1ee918376e397e6618a1779a4b7dc907a5c8c02a6ca69de501a1193b95287"
    "58fced1d37491b6ae0293399bd6cd994f340546ff0c673b8d63e6518441fdd67"
    "10f10c19ecae03a1147ba90bfff8a3c0a201f72ebc2468750dfeba2fb5d0da3d")
_S = bytes.fromhex(
    "14530f56b3c87a9ceb65481716159f02cc547c83000d0c0ba262a876dbd9edc7"
    "c5a4dcac8574d6d0a79bae9a967166c36399b8dd73928e847da55ed15d93b157"
    "5150808952944f4e0a6bbc8d7f6e47464140440111cb033ff7f4e1a98f3c3af9"
    "fbf0193082092ec99da08649ee6f4d6dc42d813425871b88aafc06a11238fd4c"
    "4272641337246a757743ffe6b44b365ce4d8353d45b92cecb7312b290768a30e"
    "697b189e2139be281a5b78f523ca2ab0af3efe048ce7e5983295d3f64ae8a6ea"
    "e9f3d52f7020f21f0567ad5510cecde3273bdabad7c226d4911dd21c2233f8fa"
    "f15aefcf90b68bb5bdc0bf08971e6ce261e0c6c159abbb58de5fdf60797eb28a")
_I = bytes.maketrans(_R, bytes(range(256)))


def _decode_block(raw, method, bid):
    if method == 0:
        return raw
    if method == 1:
        return raw.translate(_I)
    if method != 2:
        raise _Invalid("不支持的 PST 数据块编码")
    # Only the lower DWORD of the *block* BID participates, never the NID.
    seed = (bid ^ (bid >> 16)) & 0xffff
    out = bytearray(len(raw))
    for i, octet in enumerate(raw):
        key = (seed+i) & 0xffff
        high = key >> 8
        mixed = _R[(octet + key) & 255]
        swapped = _S[(mixed + high) & 255]
        out[i] = (_I[(swapped - high) & 255] - key) & 255
    return bytes(out)


class _Invalid(Exception):
    """Local structural failure. Never convert an evidence or cancellation fault."""


def _crc(raw):
    # NDB's reflected CRC-32 starts at zero and has no final complement.
    return zlib.crc32(raw, 0xffffffff) ^ 0xffffffff


class _Store:
    def __init__(self, stream, size, check):
        self.stream, self.size, self.check = stream, size, check
        self.summary = dict(partial=False, encrypted=None, folders=0, normal_messages=0,
                            associated_messages=0, messages=0, nodes=0, blocks=0)
        self.pages = set()
        self.blocks = {}
        self.issues = []
        self.remaining = 16*MIB

    def issue(self, reason, offset=None):
        self.summary["partial"] = True
        if len(self.issues) < 16:
            self.issues.append(dict(reason=reason, offset=offset))

    def header(self):
        head = self.stream.read(min(self.size, 564))
        if len(head) < 12 or head[:4] != b"!BDN" or head[8:10] != b"SM":
            raise _Invalid("PFF 文件头截断或签名不符")
        version, = struct.unpack_from("<H", head, 10)
        self.summary["version"] = version
        if version not in (14, 15) and version < 21:
            raise _Invalid("不支持的 NDB 版本")
        self.wide = version >= 21
        self.width = 8 if self.wide else 4
        self.word = "Q" if self.wide else "I"
        self.page_size = 4096 if version == 36 else 512
        crypt_at = 513 if self.wide else 461
        self.header_size = 564 if self.wide else 512
        if len(head) < self.header_size:
            raise _Invalid("PFF ROOT 或编码字段截断")
        self.method = head[crypt_at]
        declared, = struct.unpack_from("<"+self.word, head, 184 if self.wide else 168)
        self.nbt_bid, nbt, self.bbt_bid, bbt = struct.unpack_from("<"+self.word*4, head, 216 if self.wide else 184)
        self.summary.update(format="Unicode" if self.wide else "ANSI", page_size=self.page_size,
                            declared_size=declared, actual_size=self.size, nbt_root=nbt, bbt_root=bbt,
                            crypt_method=self.method, encrypted=self.method not in (0, 1, 2))
        partial_crc, = struct.unpack_from("<I", head, 4)
        full_crc = int.from_bytes(head[524:528], "little") if self.wide else 0
        if partial_crc and partial_crc != _crc(head[8:479]):
            self.issue("PFF 文件头局部 CRC 不符", 4)
        if full_crc and full_crc != _crc(head[8:524]):
            self.issue("PFF 文件头完整 CRC 不符", 524)
        if self.summary["encrypted"]:
            self.issue("未知或外部加密，仅索引 NDB 节点", crypt_at)
        if declared != self.size:
            self.issue("PFF 声明长度与文件长度不符", 184 if self.wide else 168)
            self.size = min(declared, self.size)

    def read(self, offset, count):
        self.check()
        if offset < self.header_size or count <= 0 or offset > self.size-count:
            raise _Invalid("PFF 页或数据块范围越界")
        self.stream.seek(offset)
        raw = self.stream.read(count)
        if len(raw) != count:
            raise _Invalid("PFF 页或数据块截断")
        return raw

    def page(self, pos, kind, bid, expected):
        self.check()
        if pos in self.pages or len(self.pages) >= MAX_NODES or pos % self.page_size:
            raise _Invalid("BTree 页重复、未对齐或页数超限")
        self.pages.add(pos)
        page = self.read(pos, self.page_size)
        if self.page_size == 4096:
            end, trailer = 4056, 4072
            count, capacity, stride, level = struct.unpack_from("<HHBB", page, end)
        else:
            end, trailer = (488, 496) if self.wide else (496, 500)
            count, capacity, stride, level = page[end:end+4]
        if page[trailer:trailer+2] != bytes([kind, kind]):
            raise _Invalid("BTree 页类型或重复标记不符")
        if self.wide:
            checksum, actual = struct.unpack_from("<IQ", page, trailer+4)
        else:
            actual, checksum = struct.unpack_from("<II", page, trailer+4)
        if (actual and bid and actual != bid) or (checksum and checksum != _crc(page[:trailer])):
            raise _Invalid("BTree 页 BID 或 CRC 不符")
        minimum = self.width * (4 if not level and kind == 0x81 else 3)
        if level > MAX_DEPTH or (expected is not None and level != expected):
            raise _Invalid("BTree 层级错误或超过深度预算")
        if stride < minimum or count > capacity or capacity*stride > end:
            raise _Invalid("BTree 条目数或步长无效")
        return page, count, stride, level

    def leaves(self, pos, kind, bid, expected=None):
        try:
            page, count, stride, level = self.page(pos, kind, bid, expected)
        except _Invalid as exc:
            self.issue(str(exc), pos)
            return
        for start in range(0, count*stride, stride):
            if level:
                _, child_bid, child = struct.unpack_from("<"+self.word*3, page, start)
                yield from self.leaves(child, kind, child_bid, level-1)
            else:
                yield pos+start, page[start:start+stride]

    def index(self):
        info = self.summary
        for offset, entry in self.leaves(info["bbt_root"], 0x80, self.bbt_bid):
            if info["blocks"] >= MAX_NODES:
                self.issue("BBT 索引达到条目预算", offset)
                break
            bid, pos, size, _ = struct.unpack_from("<"+self.word*2+"HH", entry)
            bid &= ~1
            info["blocks"] += 1
            if not bid or bid in self.blocks:
                self.issue("BBT 无效或重复 BID", offset)
                self.blocks[bid] = None
                continue
            self.blocks[bid] = (pos, size)
        seen = set()
        for offset, entry in self.leaves(info["nbt_root"], 0x81, self.nbt_bid):
            if info["nodes"] >= MAX_NODES:
                self.issue("NBT 索引达到条目预算", offset)
                break
            info["nodes"] += 1
            nid, data, sub, parent = struct.unpack_from("<"+self.word*3+"I", entry)
            if not 0 < nid < 2**32 or nid in seen:
                self.issue("NBT 无效或重复 NID", offset)
                continue
            seen.add(nid)
            kind = nid & 31
            if kind == 2:
                info["folders"] += 1
            elif kind in (4, 8):
                info["messages"] += 1
                info["normal_messages" if kind == 4 else "associated_messages"] += 1
                row = dict(nid=nid, bid_data=data, bid_sub=sub, parent_nid=parent, nbt_offset=offset,
                           associated=kind == 8, partial=False, message_index=info["messages"])
                for key in ("bid_data", "bid_sub"):
                    if row[key] >= 2**53:
                        row[key+"_decimal"] = str(row[key])
                yield row

    def block(self, bid):
        bid &= ~1
        entry = self.blocks.get(bid)
        if not entry:
            raise _Invalid("BBT 中没有唯一可用的数据块")
        pos, length = entry
        large = self.page_size == 4096
        step, trailer = (512, 24) if large else (64, 16 if self.wide else 12)
        total = (length + trailer + step-1) // step * step
        if not length or pos % step or total > (65536 if large else 8192):
            raise _Invalid("数据块长度或对齐无效")
        self.remaining -= total
        if self.remaining < 0:
            raise _Invalid("PFF 数据块读取达到预算")
        block = self.read(pos, total)
        raw = block[:length]
        footer = block[-trailer:]
        if self.wide:
            stored, _, checksum, actual = struct.unpack_from("<HHIQ", footer)
        else:
            stored, _, actual, checksum = struct.unpack_from("<HHII", footer)
        if ((stored and stored != length) or (actual and actual & ~1 != bid)
                or (checksum and checksum != _crc(raw))):
            raise _Invalid("数据块尾部长度、BID 或 CRC 不符")
        expanded = int.from_bytes(footer[18:20], "little") if large else 0
        if expanded and expanded != length:
            # Version 36 stores the size before DEFLATE in a 16-bit trailer
            # field. Check the encoded block's CRC before expanding or decoding.
            self.remaining -= expanded
            if self.remaining < 0 or expanded > max(4096, length*200):
                raise _Invalid("4 KiB 页块展开超限")
            try:
                inflater = zlib.decompressobj()
                raw = inflater.decompress(raw, expanded+1)
            except zlib.error as exc:
                raise _Invalid("4 KiB 页块压缩格式无效") from exc
            if len(raw) != expanded or not inflater.eof or inflater.unused_data:
                raise _Invalid("4 KiB 页块展开长度不符或尾部异常")
        if bid & 2:
            return raw
        return _decode_block(raw, self.method, bid)

    def external(self, bid):
        raw = self.block(bid)
        if bid & 2:
            kind = {b"\1\1": "XBLOCK", b"\1\2": "XXBLOCK"}.get(raw[:2], "内部块")
            raise _Invalid(kind+" 未拼接")
        return raw

    def subnode(self, bid, nid):
        # A subnode tree can have one SI level above the SL leaves.
        for limit in (1, 0):
            if not bid & 2:
                raise _Invalid("子节点块 BID 无效")
            raw = self.block(bid)
            if len(raw) < self.width or raw[0] != 2 or raw[1] > limit:
                raise _Invalid("子节点块类型或层级无效")
            level, count = struct.unpack_from("<BH", raw, 1)
            stride = (2 if level else 3)*self.width
            if not count or self.width + count*stride > len(raw):
                raise _Invalid("子节点块条目越界")
            previous, target = -1, None
            for i in range(count):
                key, data = struct.unpack_from("<"+self.word*2, raw, self.width + i*stride)
                if key <= previous or key >= 2**32:
                    raise _Invalid("子节点 NID 顺序无效")
                previous = key
                if key == nid or (level and key < nid):
                    target = data
            if target is None:
                raise _Invalid("未找到属性子节点")
            if not level:
                return self.external(target)
            bid = target
        raise _Invalid("子节点层级超限")

    def parse(self):
        rows, unreadable, remaining = [], [], 8*MIB
        try:
            self.header()
            for row in self.index():
                if len(rows) == MAX_MESSAGES or remaining <= 0 or self.remaining < 0:
                    continue  # Keep counting NIDs after the property-read limit.
                bid = row["bid_data"]
                block = self.blocks.get(bid & ~1)
                if block:
                    pos, size = block
                    if self.header_size <= pos < pos+size <= self.size:
                        row.update(block_offset=pos, block_size=size)
                    else:
                        row.update(declared_block_offset=pos, declared_block_size=size)
                try:
                    if self.summary["encrypted"]:
                        raise _Invalid("未解码外部加密块")
                    pc = _Properties(self.external(bid))
                    pc.extract(self, row)
                except _Invalid as exc:
                    row.update(partial=True, reason=str(exc))
                    if len(unreadable) < MAX_MESSAGES:
                        unreadable.append(row)
                else:
                    remaining -= len(encode(row))
                    if remaining >= 0:
                        rows.append(row)
                if row["partial"]:
                    self.summary["partial"] = True
        except _Invalid as exc:
            self.issue(str(exc), 0)
        self.summary.update(pages=len(self.pages), readable_messages=len(rows))
        # Broken entries retain their NBT coordinates without consuming the
        # quota for readable messages. The combined result stays bounded.
        rows.extend(unreadable[:MAX_MESSAGES-len(rows)])
        rows.sort(key=lambda row: row["message_index"])
        if len(rows) < self.summary["messages"]:
            self.issue("部分邮件超过节点或字节预算")
        self.summary["indexed_messages"] = len(rows)
        if self.issues:
            self.summary["issues"] = self.issues
        return self.summary, rows


_TEXT = {0x0037: "subject", 0x0c1a: "sender_name", 0x0c1f: "sender_email", 0x0e04: "display_to"}
_TIMES = {0x0039: "client_submit", 0x0e06: "message_delivery"}


class _Properties:
    """Single-block heap-on-node with a property context BTree (MS-PST §2.3)."""
    def __init__(self, raw):
        if len(raw) < 12 or raw[2:4] != b"\xec\xbc":
            raise _Invalid("没有可识别的 HN/PC 头")
        page_map, _, _, root = struct.unpack_from("<HBBI", raw)
        if not 12 <= page_map <= len(raw)-6:
            raise _Invalid("HN 页分配表越界")
        count, free = struct.unpack_from("<HH", raw, page_map)
        if free > count or count > 2047 or page_map + 6 + 2*count > len(raw):
            raise _Invalid("HN 分配项数量无效")
        self.bounds = struct.unpack_from(f"<{count+1}H", raw, page_map+4)
        if (self.bounds[0] < 12 or self.bounds[-1] > page_map
                or any(a > b for a, b in zip(self.bounds, self.bounds[1:]))):
            raise _Invalid("HN 分配项范围错误")
        self.raw = raw
        header = self.heap(root)
        if len(header) != 8 or header[:3] != b"\xb5\2\6" or header[3] > MAX_DEPTH:
            raise _Invalid("属性 BTH 头或树高无效")
        self.seen = set()
        self.fields = {}
        start, = struct.unpack_from("<I", header, 4)
        if start:
            self.visit(start, header[3])

    def heap(self, hid):
        # A nonzero high WORD would reference another HN block.
        index = hid >> 5
        if hid & 31 or not 1 <= index < len(self.bounds):
            raise _Invalid("HID 不属于当前堆块")
        return self.raw[self.bounds[index-1]:self.bounds[index]]

    def visit(self, hid, level):
        if hid in self.seen:
            raise _Invalid("BTH 分配项重复")
        self.seen.add(hid)
        records = self.heap(hid)
        width = 6 if level else 8
        if not records or len(records) % width:
            raise _Invalid("BTH 属性记录截断")
        if level:
            for _, child in struct.iter_unpack("<HI", records):
                self.visit(child, level-1)
        else:
            for field, kind, value in struct.iter_unpack("<HHI", records):
                if field in self.fields:
                    raise _Invalid("重复的 PC 属性标识")
                self.fields[field] = kind, value

    def extract(self, store, row):
        row["property_context"] = True
        issues = []
        for field, (kind, value) in self.fields.items():
            if field == 0x1009:
                issues.append("RTF 压缩正文未展开")
            if field not in _TEXT and field not in _TIMES:
                continue
            try:
                if ((field in _TIMES and kind != 0x40)
                        or (field in _TEXT and kind not in (0x1e, 0x1f))):
                    raise _Invalid("属性类型不符")
                if value & 31:
                    raw = store.subnode(row["bid_sub"], value)
                else:
                    raw = self.heap(value) if value else b""
                if field in _TIMES:
                    if len(raw) != 8:
                        raise _Invalid("FILETIME 长度无效")
                    prefix = _TIMES[field]+"_"
                    ticks = int.from_bytes(raw, "little")
                    row.update(source_clock(ticks, "filetime", prefix))
                    if prefix+"utc" not in row:
                        row[prefix+"ticks"] = str(ticks)
                        raise _Invalid("FILETIME 超出日历范围")
                else:
                    codec = "utf-16le"
                    if kind == 0x1e:
                        cp = self.fields.get(0x3ffd, self.fields.get(0x3fde))
                        if cp and cp[0] == 3 and cp[1]:
                            code = cp[1]
                        else:
                            code = 1252
                            row["string8_encoding_assumed"] = True
                        codec = {1200: "utf-16le", 65001: "utf8", 54936: "gb18030"}.get(code, f"cp{code}")
                        row["string8_encoding"] = codec
                    try:
                        row[_TEXT[field]] = raw.decode(codec).removesuffix("\0")
                    except (LookupError, UnicodeError):
                        row[_TEXT[field]+"_hex"] = raw.hex()
                        raise _Invalid("属性字符集或编码无效") from None
            except _Invalid as exc:
                issues.append(f"0x{field:04x} {exc}")
        if issues:
            row.update(partial=True, issues=issues)


def analyze(ctx):
    """Verify the original before publishing facts or deriving individual parts."""
    head, node = ctx.head, ctx.node
    if node["kind"] == "sqlite":
        return False
    name = node["name"].casefold()
    if head.startswith(b"!BDN"):
        with verified_stream(ctx.ws, node, ctx.check) as stream:
            summary, rows = _Store(stream, node["size"], ctx.check).parse()
        ctx.add(TRACK, "pst_summary", summary)
        for row in rows:
            ctx.add(TRACK, "pst_message", row, offset=row.get("block_offset", row["nbt_offset"]))
    elif name.endswith(".mbox") or ENVELOPE.match(head):
        with verified_stream(ctx.ws, node, ctx.check) as stream:
            summary, rows = _mbox(stream, node["size"], ctx.check)
        ctx.add(TRACK, "mbox_summary", summary)
        for row in rows:
            ctx.add(TRACK, "email_message", row, offset=row["offset"])
    elif name.endswith(".eml") or _looks_like_mail(head):
        with verified_stream(ctx.ws, node, ctx.check) as stream:
            row, files = _message(stream, 0, node["size"], ctx.check, extract=True)
        if files:
            _derive(ctx, files)
        ctx.add(TRACK, "email_message", row)
    else:
        return False
    return True
