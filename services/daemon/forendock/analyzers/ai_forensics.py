"""Media provenance, generation metadata and bounded local consistency checks."""
from __future__ import annotations

import json
import math
import re
import struct
import zlib
from datetime import UTC, datetime

from ..board import SENSITIVE
from ..native.media import Tiff, protected_name
from ..native.provenance import iptc, jumbf
from ..native.raster import bmp_grid, inflate, jpeg_grid, png_grid
from ..protocol import Fault
from .computer import local, xml_root

TRACK = "ai_forensics"
EXTENSIONS = {"jpeg": ("jpg", "jpeg", "jfif"), "png": ("png",), "gif": ("gif",),
              "bmp": ("bmp",), "tiff": ("tif", "tiff"), "pdf": ("pdf",), "pe": ("exe", "dll", "sys"),
              "elf": ("so", "elf", "bin", "o"), "sqlite": ("sqlite", "sqlite3", "db", "rdb"),
              "wav": ("wav", "wave")}
CAP = 16*1024**2
TEXT_LIMIT = 512*1024
TEXT_BUDGET = 2*1024**2


def png_parts(raw):
    offset, count = 8, 0
    while offset+12 <= len(raw):
        count += 1
        if count > 8192:
            raise Fault("PNG 块数超限")
        length, kind = struct.unpack_from(">I4s", raw, offset)
        end = offset + 12 + length
        if end > len(raw):
            raise Fault("PNG 块超出采样范围")
        data = raw[offset+8:end-4]
        if zlib.crc32(kind+data) != int.from_bytes(raw[end-4:end], "big"):
            raise Fault("PNG 数据块 CRC 不匹配")
        yield kind, data, offset
        offset = end
        if kind == b"IEND":
            return
    raise Fault("PNG 缺少结束块")


def png_annotation(kind, data):
    """Decode one whole metadata record, including the iTXt language and translated label."""
    name, sep, value = data.partition(b"\0")
    if not sep or not 1 <= len(name) <= 79:
        raise Fault("PNG 文本关键字无效")
    info = {"chunk": kind.decode("ascii"), "label": name.decode("latin1")}
    compressed = False
    if kind == b"zTXt":
        if not value or value[0] != 0:
            raise Fault("PNG 文本压缩方式无效")
        compressed, value = True, value[1:]
    elif kind == b"iTXt":
        if len(value) < 4 or value[0] not in (0, 1) or value[1] != 0:
            raise Fault("PNG 国际文本头无效")
        compressed = bool(value[0])
        parts = value[2:].split(b"\0", 2)
        if len(parts) != 3:
            raise Fault("PNG 国际文本字段不完整")
        lang, translated, value = parts
        if len(lang) > 255 or len(translated) > 4096:
            raise Fault("PNG 国际文本标签过长")
        try:
            info.update(language=lang.decode("ascii"), translated_label=translated.decode("utf8"))
        except UnicodeError as exc:
            raise Fault("PNG 国际文本标签编码无效") from exc
    if compressed:
        value = inflate(value, min(TEXT_LIMIT, max(4096, 256*len(value))))
    if len(value) > TEXT_LIMIT:
        raise Fault("PNG 文本超过单条预算")
    try:
        text = value.decode("utf8" if kind == b"iTXt" else "latin1")
    except UnicodeError as exc:
        raise Fault("PNG 国际文本编码无效") from exc
    return dict(info, compressed=compressed, text=text, bytes=len(value))


def png_text(kind, data):
    record = png_annotation(kind, data)
    return record["label"], record["text"]


def xmp(raw):
    root = xml_root(raw.strip(b"\x00"))
    out = {}
    for element in root.iter():
        for k, v in [(element.tag, element.text or ""), *element.attrib.items()]:
            tag = local(k)
            if tag.lower() in ("creator", "creatortool", "createdate", "modifydate", "metadatadate",
                               "digitalsourcetype", "aigc", "label", "description", "software", "li",
                               "documentid", "instanceid", "history", "generativeai", "datecreated"):
                if v.strip() and not SENSITIVE.search(v):
                    if tag not in out:
                        out[tag] = v
                    else:
                        if not isinstance(out[tag], list):
                            out[tag] = [out[tag]]
                        out[tag].append(v)
    return out


def generation(label, text):
    if SENSITIVE.search(text):
        return None
    lower = (label + " " + text[:65536]).lower()
    markers = set()
    if "comfyui" in lower or ("class_type" in lower and label.lower() in ("prompt", "workflow")):
        markers.add("ComfyUI")
    if "midjourney" in lower:
        markers.add("Midjourney")
    if ("steps:" in lower and "sampler:" in lower) or "stable diffusion" in lower:
        markers.add("Stable Diffusion")
    if any(marker in lower for marker in ("aigc", "trainedalgorithmicmedia", "generativeai")):
        markers.add("AIGC")
    if not markers:
        return None
    values = {k.strip(): v.strip() for k, v in re.findall(
        r"(?i)(Steps|Sampler|CFG scale|Seed|Size|Model):\s*([^,\n]{1,100})", text[:65536])}
    if "ComfyUI" in markers:
        try:
            doc = json.loads(text)
            values["nodes"] = [str(v["class_type"])[:100] for v in doc.values()
                               if isinstance(v, dict) and "class_type" in v][:24]
        except (ValueError, AttributeError, RecursionError):
            pass
    return {"markers": sorted(markers), "label": label[:80], "parameters": values,
            "excerpt": text[:400], "conclusive": False}


def jpeg_parts(raw):
    pos, segments = 2, []
    while pos < len(raw) and len(segments) < 512:
        if raw[pos] != 0xff:
            raise Fault("JPEG 标记不完整")
        while pos < len(raw) and raw[pos] == 0xff:
            pos += 1
        if pos+3 > len(raw):
            break
        tag, length = struct.unpack_from(">BH", raw, pos)
        if length < 2 or pos+1+length > len(raw):
            raise Fault("JPEG 段超出采样范围")
        segments.append((tag, raw[pos+3:pos+1+length], pos-1))
        pos += 1 + length
        if tag == 0xda:
            end = raw.find(b"\xff\xd9", pos)
            return segments, raw[pos:end] if end >= 0 else b"", end+2 if end >= 0 else None
    return segments, b"", None


def times(ctx, fields):
    modified = ctx.path.stat().st_mtime
    observed = {}
    conflicts = []
    for source, raw in fields.items():
        try:
            if source in ("local_time", "original_time"):
                dt = datetime.strptime(raw, "%Y:%m:%d %H:%M:%S")
                uncertain = "utc_offset" not in fields
                if uncertain:
                    dt = dt.replace(tzinfo=UTC)
                else:
                    dt = datetime.fromisoformat(dt.isoformat()+fields["utc_offset"])
            else:
                dt = datetime.fromisoformat(raw)
                uncertain = dt.tzinfo is None
                if uncertain:
                    dt = dt.replace(tzinfo=UTC)
            observed[source] = raw
            if dt.timestamp() - modified > (14*3600 if uncertain else 2):
                conflicts.append(source)
        except (ValueError, TypeError, OverflowError, OSError):
            continue
    if observed:
        ctx.add(TRACK, "media_times", {"metadata": observed,
                "filesystem_mtime": datetime.fromtimestamp(modified, UTC).isoformat(),
                "later_than_file": conflicts, "conclusive": False})


def inspect_image(ctx, raw, kind):
    end, grid = None, None
    fields = {}
    markers = []
    manifests = []
    if kind == "png":
        ihdr, compressed = b"", bytearray()
        count, remaining, omitted = 0, TEXT_BUDGET, 0
        for tag, body, offset in png_parts(raw):
            if tag == b"IHDR":
                ihdr = body
            elif tag == b"IDAT":
                compressed.extend(body)
            elif tag == b"caBX":
                manifests.append((offset, body))
            elif tag == b"eXIf":
                info = Tiff(body).metadata()
                ctx.add(TRACK, "exif", info, offset=offset)
                fields.update(info)
            elif tag in (b"tEXt", b"zTXt", b"iTXt"):
                count += 1
                if count > 64 or not remaining:
                    omitted += 1
                    continue
                try:
                    record = png_annotation(tag, body)
                except Fault as exc:
                    ctx.add(TRACK, "media_limit", {"reason": str(exc), "bytes": len(body)}, offset=offset)
                    continue
                if record["bytes"] > remaining:
                    omitted += 1
                    remaining = 0
                    continue
                remaining -= record["bytes"]
                name, text = record["label"], record["text"]
                if (protected_name(name) or protected_name(record.get("translated_label", ""))
                        or any(SENSITIVE.search(v) for v in record.values() if isinstance(v, str))):
                    ctx.add(TRACK, "png_text", {"chunk": record["chunk"], "bytes": record["bytes"],
                                                "review": True}, offset=offset)
                    continue
                if "xmp" not in name.lower():
                    ctx.add(TRACK, "png_text", record, offset=offset)
                markers.append((name, text, offset))
            elif tag == b"IEND":
                end = offset+12
        if omitted:
            ctx.add(TRACK, "media_limit", {"reason": "PNG 文本超过采样预算", "omitted": omitted})
        if compressed:
            grid = png_grid(ihdr, compressed)
    if kind == "jpeg":
        segments, stream, end = jpeg_parts(raw)
        app11 = {}
        for tag, body, offset in segments:
            if tag == 225 and body.startswith(b"Exif\0\0"):
                fields.update(Tiff(body[6:]).metadata())
            if tag == 225 and body.startswith(b"http://ns.adobe.com/xap/1.0/\0"):
                markers.append(("XML:com.adobe.xmp", body.split(b"\0", 1)[1].decode("utf8", "replace"), offset))
            if tag == 237 and (values := iptc(body)):
                ctx.add(TRACK, "iptc", values, offset=offset)
            if tag == 235 and body.startswith(b"JP") and len(body) >= 16:
                entity, seq = struct.unpack_from(">HI", body, 2)
                app11.setdefault(entity, {})[seq] = (offset, body[8:] if seq == 1 else body[16:])
        for fragments in app11.values():
            if list(sorted(fragments)) == list(range(1, len(fragments)+1)):
                manifests.append((fragments[1][0], b"".join(fragments[i][1] for i in sorted(fragments))))
        if stream:
            grid = jpeg_grid(((tag, body) for tag, body, _ in segments), stream)
    if kind == "bmp":
        grid = bmp_grid(raw)
        end = int.from_bytes(raw[2:6], "little")
    for offset, container in manifests[:8]:
        try:
            info = jumbf(container)
            ctx.add(TRACK, "c2pa", info, offset=offset)
            for claim in info["claims"]:
                if claim["field"] == "when":
                    fields["c2pa_time"] = claim["value"]
                if claim["field"] in ("claim_generator", "digitalSourceType", "softwareAgent"):
                    markers.append((claim["field"], claim["value"], offset))
        except Fault as exc:
            ctx.add(TRACK, "c2pa_warning", {"message": str(exc)}, offset=offset)
    for name, text, offset in markers:
        if "xmp" in name.lower():
            try:
                info = xmp(text.encode())
                ctx.add(TRACK, "xmp", info, offset=offset)
                fields.update({k: v[-1] if isinstance(v, list) else v
                               for k, v in info.items() if k.lower().endswith("date")})
            except Fault:
                ctx.add(TRACK, "xmp_warning", {"message": "XMP 元数据解析不完整"}, offset=offset)
        if hint := generation(name, text):
            ctx.add(TRACK, "generation", hint, offset=offset)
    if end and end < len(raw):
        ctx.add(TRACK, "trailing_data", {"offset": end, "length": ctx.node["size"]-end}, offset=end)
    if grid:
        ctx.add(TRACK, "block_grid", grid)
    times(ctx, fields)


def audio(raw, size):
    if raw.startswith(b"RIFF") and raw[8:12] == b"WAVE":
        end = int.from_bytes(raw[4:8], "little")+8
        if not 12 <= end <= size:
            raise Fault("RIFF 文件长度无效")
        p, props, chunks = 12, {}, []
        while p+8 <= min(end, len(raw)) and len(chunks) < 128:
            typ, length = struct.unpack_from("<4sI", raw, p)
            if p+8+length > end:
                raise Fault("WAV 分块长度越过 RIFF 边界")
            chunks.append({"id": typ.decode("ascii", "replace"), "bytes": length, "offset": p})
            p += 8
            if typ == b"fmt " and length >= 16 and p+16 <= len(raw):
                fmt, channels, hz, rate, align, bits = struct.unpack_from("<HHIIHH", raw, p)
                props.update(format=fmt, channels=channels, sample_rate=hz, byte_rate=rate,
                             alignment=align, bits=bits)
            elif typ == b"data" and props.get("byte_rate"):
                props["duration"] = round(length/props["byte_rate"], 6)
                if props["format"] == 1 and props["bits"] == 16:
                    body = raw[p:p+min(length, 128*1024)]
                    envelope = []
                    for i in range(0, len(body)-1, 4096):
                        part = body[i:i+4096]
                        values = struct.unpack(f"<{len(part)//2}h", part[:len(part)//2*2])
                        envelope.append(round(math.sqrt(sum(v*v for v in values)/len(values))/32768, 4))
                    props["rms"] = envelope
            p += length
            if p < end:
                p += length%2
        if p < end and end-p < 8:
            raise Fault("WAV 分块头截断")
        props.update(container="wav", chunks=chunks, partial=p < end, trailing=size-end)
        return props
    if raw.startswith(b"ID3") and len(raw) >= 10:
        length = sum((raw[6+i] & 127) << (7*(3-i)) for i in range(4))
        return {"container": "mp3", "id3_version": raw[3], "tag_bytes": length, "audio_offset": 10+length}
    return None


def analyze(ctx):
    kind, size = ctx.node["kind"], ctx.node["size"]
    extension = ctx.path.suffix.lower().lstrip(".")
    if kind in EXTENSIONS and extension and extension not in EXTENSIONS[kind]:
        ctx.add(TRACK, "extension_mismatch", {"actual": kind, "extension": extension})
    if kind in {"png", "jpeg", "bmp"} and not ctx.facts[0]["data"]["prefix_damage"]:
        if size > CAP:
            ctx.add(TRACK, "media_limit", {"reason": "媒体超过 16 MiB，已保留基础文件头分析"})
            return
        inspect_image(ctx, ctx.read(CAP), kind)
    elif extension == "xmp":
        ctx.add(TRACK, "xmp", xmp(ctx.read(2**20)))
    elif ctx.head.startswith((b"RIFF", b"ID3")):
        if props := audio(ctx.read(2**20), size):
            ctx.add(TRACK, "audio", props)
