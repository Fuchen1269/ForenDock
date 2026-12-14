"""Passive vehicle log interpretation. No CAN interfaces, transmitting or device control."""
from __future__ import annotations

import csv
import json
import re
import statistics
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..protocol import Fault, encode
from ..workspace import reader
from .server import host_value

TRACK = "iov_can"
VIN_CHARS = dict(zip("ABCDEFGHJKLMNPRSTUVWXYZ", (1,2,3,4,5,6,7,8,1,2,3,4,5,7,9,2,3,4,5,6,7,8,9)))
WEIGHTS = (8,7,6,5,4,3,2,10,0,9,8,7,6,5,4,3,2)
BO = re.compile(r"BO_\s+(\d+)\s+(\w+)\s*:\s*(\d+)\s+(\S+)")
SG = re.compile(r'SG_\s+(\w+)(?:\s+(M|m\d+))?\s*:\s*(\d+)\|(\d+)@([01])([+-])'
                r'\s*\(\s*([^,]+),([^)]+)\)\s*\[\s*([^|]+)\|([^]]+)\]\s*"([^"]*)"')
ASC = re.compile(r"([+-]?\d+(?:\.\d+)?)\s+(\w+)\s+(?:0x)?([0-9a-fA-F]+)x?\s+(?:Rx|Tx)\s+d\s+(\d+)\s+(.*)", re.I)
DUMP = re.compile(r"\(([+-]?\d+(?:\.\d+)?)\)\s+(\w+)\s+([0-9a-fA-F]{1,8})#(?:#[\da-fA-F])?([\da-fA-F]*)")
IMPACT = {"impact", "crash", "crashflag", "collision", "collisionflag", "eventtrigger", "edrtrigger"}


def vin_info(value):
    vin = value.strip().upper()
    if not re.fullmatch("[A-HJ-NPR-Z0-9]{17}", vin):
        return {"vin": vin[:32], "valid": False, "reason": "长度或字符集错误"}
    checksum = sum(WEIGHTS[i] * (int(c) if c.isdigit() else VIN_CHARS[c])
                   for i, c in enumerate(vin)) % 11
    expected = "X" if checksum == 10 else str(checksum)
    return {"vin": vin, "wmi": vin[:3], "year_code": vin[9], "expected": expected,
            "check_digit": vin[8], "valid": vin[8] == expected}


@dataclass
class Signal:
    name: str
    mux: str
    start: int
    bits: int
    little: bool
    signed: bool
    scale: Decimal
    shift: Decimal
    minimum: Decimal
    maximum: Decimal
    unit: str

    def raw(self, data):
        if self.little:
            if self.start + self.bits > len(data)*8:
                raise ValueError("short CAN payload")
            val = (int.from_bytes(data, "little") >> self.start) & ((1 << self.bits)-1)
        else:
            pos, val = self.start, 0
            for _ in range(self.bits):
                if pos//8 >= len(data):
                    raise ValueError("short CAN payload")
                val = val * 2 + ((data[pos//8] >> (pos % 8)) & 1)
                pos += 15 if pos % 8 == 0 else -1
        if self.signed and val & (1 << (self.bits-1)):
            val -= 1 << self.bits
        return val

    def value(self, data):
        return self.raw(data)*self.scale + self.shift

    def describe(self):
        return {"name": self.name, "start": self.start, "bits": self.bits,
                "order": "Intel" if self.little else "Motorola", "signed": self.signed,
                "scale": str(self.scale), "offset": str(self.shift), "unit": self.unit, "mux": self.mux}


@dataclass
class Message:
    id: int
    name: str
    length: int
    sender: str
    signals: list[Signal] = field(default_factory=list)

    def decode(self, data):
        if len(data) < self.length:
            raise ValueError("short CAN frame")
        select = next((s.raw(data) for s in self.signals if s.mux == "M"), None)
        values, violations = {}, []
        for s in self.signals:
            if s.mux.startswith("m") and select != int(s.mux[1:]):
                continue
            value = s.value(data)
            if s.minimum < s.maximum and not s.minimum <= value <= s.maximum:
                violations.append(s.name)
            values[s.name] = value
        return values, violations


def load_dbc(raw):
    try:
        lines = raw.decode("utf-8-sig").splitlines()
    except UnicodeError:
        lines = raw.decode("gb18030", "replace").splitlines()
    messages = {}
    current = None
    for line in lines:
        line = line.strip()[:2048]
        if match := BO.match(line):
            id = int(match[1]) & 0x1fffffff
            if id in messages or len(messages) >= 2048 or not 1 <= int(match[3]) <= 64:
                raise Fault("DBC 报文标识重复或长度无效")
            current = messages[id] = Message(id, match[2], int(match[3]), match[4])
        elif current and (m := SG.match(line)):
            if not 1 <= int(m[4]) <= 64 or int(m[3]) >= 512 or len(current.signals) >= 256:
                raise Fault("DBC 信号位宽、起点或数量异常")
            try:
                decimals = [Decimal(m[i].strip()) for i in (7, 8, 9, 10)]
                if any(not d.is_finite() or abs(d.adjusted()) > 30 for d in decimals):
                    raise Fault("DBC 缩放超出范围")
            except InvalidOperation as exc:
                raise Fault("DBC 数字格式无效") from exc
            signal = Signal(m[1], m[2] or "", int(m[3]), int(m[4]), m[5] == "1", m[6] == "-",
                            *decimals, m[11])
            try:
                signal.raw(bytes(current.length))
            except ValueError as exc:
                raise Fault("DBC 信号超出报文边界") from exc
            current.signals.append(signal)
    if not messages:
        raise Fault("未读到 DBC 报文定义")
    return messages


def frame(line, *, csv_format=False):
    line = line.strip()
    if csv_format:
        fields = next(csv.reader([line]))
        if len(fields) != 4 or fields[0].lower() in ("time", "timestamp"):
            return None
        ts, channel, id, data = fields
    elif match := DUMP.match(line):
        ts, channel, id, data = match.groups()
    elif match := ASC.match(line):
        ts, channel, id, length, values = match.groups()
        data = "".join(values.split()[:int(length)])
        if len(data) != 2*int(length):
            raise ValueError("DLC")
    else:
        return None
    if not re.fullmatch(r"[+-]?\d{1,12}(?:\.\d{1,9})?", ts) or len(data) > 192:
        raise ValueError("frame format")
    identifier, payload = int(id, 16), bytes.fromhex(data)
    if not 0 <= identifier <= 0x1fffffff or len(payload) > 64:
        raise ValueError("frame bounds")
    return Decimal(ts), channel[:24], identifier, payload


def find_matrix(ctx):
    nearby = [n for n in ctx.files if n["name"].lower().endswith(".dbc")]
    named = [n for n in nearby if Path(n["path"]).stem == ctx.path.stem]
    siblings = [n for n in nearby if Path(n["path"]).parent == ctx.path.parent]
    choices = named or siblings or nearby
    if len(choices) != 1:
        return None, {}
    item = choices[0]
    with reader(ctx.ws.resolve(item["uri"])) as f:
        return item, load_dbc(f.read(4*1024**2))


def event_window(ctx, timeline, trigger):
    """Select the full ten-second period independent of sample rate and arrival order."""
    # The complete signal series is already streamed into a local derived file.
    # Keep every small trace, or one representative per 100 ms plus critical events.
    rows, buckets, exceptions = [], {}, []
    first = last = impact = None
    count = 0
    with reader(ctx.ws.resolve(timeline)) as src:
        for index, line in enumerate(src):
            if index % 1000 == 0:
                ctx.check()
            row = json.loads(line)
            when = Decimal(row["time"])
            delta = when-trigger
            if not -5 <= delta <= 5 or not row["signals"]:
                continue
            row["relative_seconds"] = format(delta, "f")
            count += 1
            if count <= 120:
                rows.append(row)
            elif rows:
                rows.clear()
            if first is None or when < first[0]:
                first = when, row
            if last is None or when >= last[0]:
                last = when, row
            if (impact is None and not delta
                    and any(k.lower() in IMPACT and Decimal(v) for k, v in row["signals"].items())):
                impact = row
            if row.get("review") and len(exceptions) < 16:
                exceptions.append(row)
            bucket = int((delta+5)*10)
            if bucket not in buckets or when < buckets[bucket][0]:
                buckets[bucket] = when, row
    if count > 120:
        selected = [first[1], last[1], impact, *exceptions, *(r for _, r in buckets.values())]
        rows = list({r["line"]: r for r in selected if r is not None}.values())
    rows.sort(key=lambda r: (Decimal(r["relative_seconds"]), r["line"]))
    return rows, count


def decode_log(ctx):
    matrix, messages = find_matrix(ctx)
    if not messages:
        ctx.add(TRACK, "can_pending", {"reason": "请导入同目录同名或唯一的 DBC 矩阵，将自动重新解析"})
        return
    statistics_by_id, counts = defaultdict(lambda: deque(maxlen=12)), Counter()
    last, previous = {}, {}
    anomalies, preview = [], []
    count, invalid, detected, trigger = 0, 0, Counter(), None
    first = end = None

    def write(out):
        nonlocal count, invalid, first, end, trigger
        with reader(ctx.path) as stream:
            offset = 0
            for line, raw in enumerate(iter(lambda: stream.readline(4096), b""), 1):
                if line > 500000:
                    raise Fault("CAN 文件超过 50 万行处理限额，请分段处理")
                if line % 1000 == 0:
                    ctx.check()
                here, offset = offset, offset+len(raw)
                try:
                    packet = frame(raw.decode("ascii", "replace"), csv_format=ctx.path.suffix.lower() == ".csv")
                    if not packet:
                        continue
                    ts, channel, id, data = packet
                    msg = messages.get(id)
                    physical, invalid_fields = msg.decode(data) if msg else ({}, [])
                except (ValueError, csv.Error, InvalidOperation):
                    invalid += 1
                    continue
                count += 1
                first = ts if first is None else min(ts, first)
                end = ts if end is None else max(ts, end)
                group = channel, id
                label = f"0x{id:X}"
                counts[label] += 1
                signals = {name: format(value, "f") for name, value in physical.items()}
                item = {"time": str(ts), "id": label, "channel": channel, "signals": signals,
                        "offset": here, "line": line}
                reasons = []
                if not msg:
                    reasons.append("unknown_id")
                if invalid_fields:
                    reasons.append("range")
                if group in last:
                    dt = ts-last[group]
                    samples = statistics_by_id[group]
                    if dt < 0:
                        reasons.append("out_of_order")
                    elif len(samples) >= 4 and dt < statistics.median(samples)/5:
                        reasons.append("rate_change")
                    if dt > 0:
                        samples.append(dt)
                    if msg and 0 <= dt <= 1:
                        for s in msg.signals:
                            if (s.name in physical and s.name in previous[group] and s.bits > 1
                                    and s.maximum > s.minimum and
                                    abs(physical[s.name]-previous[group][s.name]) > (s.maximum-s.minimum)*Decimal("0.4")):
                                reasons.append("jump")
                                break
                if len(last) < 4096 or group in last:
                    last[group], previous[group] = ts, physical
                if reasons:
                    detected.update(reasons)
                    if len(anomalies) < 64:
                        anomalies.append(dict(item, reasons=reasons))
                if len(preview) < 64 and physical:
                    preview.append(item)
                if trigger is None and any(k.lower() in IMPACT and v for k, v in physical.items()):
                    trigger = ts
                out.write(encode(dict(item, signals=signals, review=reasons)) + b"\n")

    result = ctx.ws.derive(ctx.node["uri"], f"timeline-{matrix['sha256'][:16]}.jsonl", write, "jsonl",
                           metadata={"matrix": matrix["uri"], "matrix_sha256": matrix["sha256"]})
    sample, total = (event_window(ctx, result["uri"], trigger) if trigger is not None
                     else (preview, count))
    ctx.add(TRACK, "can_summary", {"frames": count, "invalid": invalid, "ids": dict(counts.most_common(24)),
                                   "start": str(first), "end": str(end), "matrix": matrix["uri"],
                                   "derived": result["uri"], "review": dict(detected),
                                   "window_frames": total, "displayed_frames": len(sample),
                                   "trigger": str(trigger) if trigger is not None else None})
    for row in anomalies:
        ctx.add(TRACK, "can_review", row, line=row["line"], offset=row["offset"])
    for row in sample:
        definition = messages[int(row["id"], 16)]
        row["units"] = {s.name: s.unit for s in definition.signals if s.name in row["signals"] and s.unit}
        row["window_frames"] = total
        row["displayed_frames"] = len(sample)
        ctx.add(TRACK, "edr" if trigger is not None else "can_frame",
                row, line=row["line"], offset=row["offset"])


def analyze(ctx):
    name = ctx.path.name.lower()
    if name.endswith(".dbc"):
        messages = load_dbc(ctx.read(4*1024**2))
        for m in messages.values():
            ctx.add(TRACK, "dbc", {"id": hex(m.id), "name": m.name, "bytes": m.length, "sender": m.sender,
                                   "signals": [s.describe() for s in m.signals]})
    if name in ("tbox.json", "t-box.json", "vehicle.json"):
        data = json.loads(ctx.read(2**20))
        result = vin_info(str(data.get("vin", "")))
        for k in ("tsp", "proxy", "broker"):
            if isinstance(data.get(k), str):
                result[k] = host_value(data[k])
        ctx.add(TRACK, "tbox", result)
    if (name.endswith((".asc", ".candump")) or (name.endswith(".log") and DUMP.match(
            ctx.head[:512].decode("ascii", "replace").strip())) or
            (name.endswith(".csv") and ctx.head.lower().startswith((b"time,channel,id,data",
                                                                    b"timestamp,channel,id,data")))):
        decode_log(ctx)
