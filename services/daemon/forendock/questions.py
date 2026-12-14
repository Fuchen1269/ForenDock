"""Question import, immutable constraints, deterministic gates and evidence snapshots."""
from __future__ import annotations

import re

from .board import clean_note
from .entities import TRACKS
from .gate import epoch, fullmatch
from .native.database import quote_name
from .protocol import Fault, encode, result
from .workspace import key, now

DEMO_QUESTIONS = r"""Q1 [computer] disk.raw 的 SHA-256 前 8 位，小写
Q2 [mobile] settings.abx 中的示例服务器 IPv4 地址，正则=([0-9]{1,3}\.){3}[0-9]{1,3}
Q3 [server] ledger.sqlite 的 transfers 表内 posted 记录净额，保留 2 位小数
Q4 [binary_program] 程序样本的 PE 机器类型
Q5 [network_pcap] trace.pcap 首末包时间差，单位秒，保留 2 位小数
Q6 [iov_can] T-BOX 配置的 VIN，正则=[A-HJ-NPR-Z0-9]{17}
Q7 [ai_forensics] 识读 label.jpg 上的标签，正则=[A-Z][0-9]{2}
Q8 [network_pcap] 将首包 UTC 时间戳 1704067200 转为北京时间"""
ALIASES = dict(zip(("计算机", "手机", "服务器", "程序", "流量", "车联网", "鉴伪"), TRACKS))
HINTS = {"计算机|Windows|UOS|GGUF|Kylin": "computer", "手机|Android|iOS|鸿蒙|ABX": "mobile",
         "服务器|流水|净额|Nginx|Docker|向量库": "server", "程序|PE文件|ELF|DEX": "binary_program",
         "流量|首包|PCAP|报文耗时": "network_pcap", "车联网|VIN|CAN|EDR|T-BOX": "iov_can",
         "图片|照片|EXIF|C2PA|AIGC|鉴伪": "ai_forensics"}
WIDTHS = {"md5": 32, "sha1": 40, "sha256": 64, "sha512": 128, "crc32": 8, "crc64": 16}
TIMESTAMP = re.compile(r"(?<![0-9])(?:[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9:]{8}"
                       r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})?|[0-9]{10,19}(?:\.[0-9]+)?)(?![0-9])")


def constraints(text):
    """Recognize explicit formats only. When a time is absent, the caller must provide it."""
    rule = {}
    if pattern := re.search(r"(?:正则(?:表达式)?|regex)\s*[:=：]\s*(.+)$", text, re.I):
        rule["pattern"] = pattern[1]
        fullmatch(pattern[1], "")
        text = text[:pattern.start()]
    digits = re.search(r"(?:保留|精确到)\s*([0-9一二三四五六七八九两])\s*位小数", text)
    if digits:
        rule["precision"] = int(digits[1].translate(str.maketrans("一二三四五六七八九两", "1234567892")))
    if found := re.search(r"(?i)(MD5|SHA-?(?:512|256|1)|CRC-?(?:32|64))", text):
        kind = found[1].lower().replace("-", "")
        width = WIDTHS[kind]
        start, length = 0, width
        if part := re.search(r"(前|后)\s*(\d+)\s*位", text):
            length = int(part[2])
            start = 0 if part[1] == "前" else width-length
        elif part := re.search(r"第\s*(\d+)\s*(?:至|到|[-~–])\s*(\d+)\s*位", text):
            start = int(part[1])-1
            length = int(part[2])-start
        if start < 0 or length < 1 or start+length > width:
            raise Fault("题干中的哈希范围越界")
        rule.update(kind=kind, start=start, length=length, uppercase="大写" in text)
    elif re.search(r"时间差|耗时|持续时间|时长", text):
        rule["kind"] = "duration"
        if re.search("首末包|首包.{0,6}末包|第一个包.{0,6}最后一个包", text):
            rule["packet_time"] = "bounds"
        times = TIMESTAMP.findall(text)
        if len(times) == 2:
            rule.update(input=times[0], end=times[1])
    elif re.search(r"北京时间|东八区|(?:UTC|GMT)\s*\+\s*0?8", text, re.I):
        rule["kind"] = "beijing"
        if re.search("首包|第一个包", text):
            rule["packet_time"] = "first"
        times = TIMESTAMP.findall(text)
        if len(times) == 1:
            rule["input"] = times[0]
    elif re.search("净额|净收入|总收入|总支出|流水总额", text):
        rule.update(kind="finance", field=("income" if "总收入" in text else
                                          "expense" if "总支出" in text else "net"))
        scope = re.search(r"(?<![a-zA-Z0-9_])([a-zA-Z_][a-zA-Z0-9_]*)\s*表[内中]\s*"
                          r"([a-zA-Z0-9_-]+)\s*记录", text)
        if scope:
            rule.update(table=scope[1], status=scope[2])
    elif re.search(r"IPv4\s*地址", text, re.I):
        rule["address"] = "ipv4"
    return rule


def parsed(line, track, default_id):
    number = re.match(r"^(?:[Qq]\s*)?([0-9]{1,6})(?:[.、:：)）]|\s)+\s*", line)
    qid = "Q" + str(int(number[1])) if number else default_id
    text = line[number.end():] if number else line
    if tag := re.match(r"^\[([\w-]+)\]\s*", text):
        track = ALIASES.get(tag[1], tag[1])
        text = text[tag.end():]
    if track is None:
        track = next((t for pattern, t in HINTS.items() if re.search(pattern, text, re.I)), "computer")
    if track not in TRACKS:
        raise Fault("请使用七大赛道名称或标识")
    text = clean_note(text, 900)
    return {"qid": qid, "track": track, "text": text, "rule": constraints(text), "state": "OPEN"}


def location(node, offset=None, line=None, table=None):
    where = {}
    if offset is not None:
        if offset >= max(1, node["size"]):
            raise Fault("偏移超出文件")
        where["offset"] = offset
    if line is not None:
        if line < 1:
            raise Fault("行号从 1 开始")
        where["line"] = line
    if table:
        if node["kind"] != "sqlite":
            raise Fault("只有 SQLite 文件能指定表")
        quote_name(table)
        where["table"] = table
    return where or {"offset": 0}


def lineage(ws, uri):
    chain = []
    while uri:
        if len(chain) >= 32:
            raise Fault("派生链过深")
        ws.resolve(uri)
        node = ws.node(uri)
        chain.append(node)
        uri = node["source"]
    return chain


class Questions:
    def __init__(self, ws, gate):
        self.ws, self.gate = ws, gate

    def ingest(self, text, track=None):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not 1 <= len(lines) <= 64:
            raise Fault("请每批提供 1 至 64 道题，每行一题")
        added = []
        with self.ws.transaction():
            seq = 1
            for line in lines:
                while self.ws.get("question", f"Q{seq}"):
                    seq += 1
                row = parsed(line, track, f"Q{seq}")
                qid = row["qid"]
                if old := self.ws.get("question", qid):
                    if any(old[k] != row[k] for k in ("text", "track", "rule")):
                        raise Fault(f"{qid} 已存在且题干不同，请更换题号")
                    continue
                self.ws.put("question", qid, row)
                added.append(qid)
            if added:
                self.ws.emit("QUESTIONS_CHANGED", {"added": added})
        return result(f"新增 {len(added)} 道赛题", {"added": added})

    def list(self, cursor=0, track=None, state=None):
        if track and track not in TRACKS:
            raise Fault("未知赛道")
        return result("赛题看板", self.ws.listing("question", cursor, track=track, state=state))

    def answers(self, cursor=0, qid=None):
        return result("答案版本记录", self.ws.listing("answer", cursor, qid=qid, newest=True))

    def check(self, qid, value, rule=None, uri=None):
        q = self.ws.require("question", qid)
        if rule and any(k in rule and rule[k] != v for k, v in q["rule"].items()):
            raise Fault("不能覆盖题干门禁约束")
        combined = {**(rule or {}), **q["rule"]}
        target = uri or combined.get("uri")
        if target and q["rule"].get("packet_time"):
            if not isinstance(target, str):
                raise Fault("需要已登记的流量检材")
            node = self.ws.node(target)
            with self.ws.lock:
                times = self.ws.db.execute(
                    "SELECT json_extract(body,'$.data.first_epoch'),json_extract(body,'$.data.last_epoch') "
                    "FROM entities WHERE uri=? AND kind='capture'", (node["uri"],)).fetchone()
            fields = ["input", "end"] if q["rule"]["packet_time"] == "bounds" else ["input"]
            for i, name in enumerate(fields):
                if not times or times[i] is None:
                    raise Fault("请关联带有相应包时间戳的 PCAP 或 PCAPNG 解析结果")
                if name in combined and epoch(combined[name]) != epoch(times[i]):
                    raise Fault("计算时间与检材包时间不符")
                combined.setdefault(name, times[i])
        if len(encode(combined)) > 1300:
            raise Fault("门禁参数过长")
        if not combined.get("kind") == "finance" and "proof" in combined:
            raise Fault("只有资金核算可绑定流水凭证")
        checked = self.gate.check(value, combined, uri)
        if checked["accepted"]:
            clean_note(value, 640)
        return q, combined, checked

    def verify(self, qid, value, rule=None):
        _, _, checked = self.check(qid, value, rule)
        return result("门禁通过" if checked["accepted"] else "门禁未通过", checked)

    def submit(self, qid, value, uri, command, offset=None, line=None, table=None, rule=None, entity=None):
        chain = lineage(self.ws, uri)
        node, raw = chain[0], chain[-1]
        q, combined, checked = self.check(qid, value, rule, node["uri"])
        if not checked["accepted"]:
            return result("拒绝提交，门禁未通过", checked)
        if q["rule"].get("packet_time") and not entity:
            with self.ws.lock:
                row = self.ws.db.execute("SELECT id FROM entities WHERE uri=? AND kind='capture'",
                                         (node["uri"],)).fetchone()
            if not row:
                raise Fault("请刷新流量解析结果")
            entity = row[0]
        if entity:
            with self.ws.lock:
                fact = self.ws.db.execute(
                    "SELECT json_extract(body,'$.offset'),json_extract(body,'$.line'),kind FROM entities "
                    "WHERE id=? AND uri=?", (entity, node["uri"])).fetchone()
            if not fact or (q["rule"].get("packet_time") and fact[2] != "capture"):
                raise Fault("实体与证据不匹配")
            if (offset is not None and offset != fact[0]) or (line is not None and line != fact[1]):
                raise Fault("定位与所选实体不符")
            offset, line = fact[:2]
        if combined.get("proof"):
            proof_table = self.ws.require("calculation", combined["proof"])["result"]["table"]
            if table is not None and table != proof_table:
                raise Fault("证据表与资金核算凭证不一致")
            table = proof_table
        locator = location(node, offset, line, table)
        answer = {"id": key(), "qid": qid, "value": value, "ts": now(),
                  "command": clean_note(command, 360), "rule": combined, "entity": entity,
                  "uri": node["uri"], "sha256": node["sha256"], "source": raw["uri"],
                  "source_sha256": raw["sha256"], "location": locator, "accepted": True}
        if len(encode(answer)) > 3550:
            raise Fault("答题摘要过长，请精简参数或命令摘要")
        with self.ws.transaction():
            latest = self.ws.require("question", qid)
            if latest.get("answer_id") != q.get("answer_id"):
                raise Fault("本题已被其他会话更新，请刷新")
            if latest["state"] == "WAITING_HUMAN":
                raise Fault("请先完成本题人工协查")
            self.ws.resolve(node["uri"])
            if entity and not self.ws.db.execute("SELECT 1 FROM entities WHERE id=? AND uri=?",
                                                  (entity, node["uri"])).fetchone():
                raise Fault("证据实体已更新，请重新绑定")
            latest.update(state="SUBMITTED", answer_id=answer["id"], value=value)
            self.ws.put("answer", answer["id"], answer)
            self.ws.put("question", qid, latest)
            self.ws.emit("GATE_UPDATED", {"qid": qid, "answer_id": answer["id"], "state": "SUBMITTED"})
        return result("已通过门禁并登记证据", answer)
