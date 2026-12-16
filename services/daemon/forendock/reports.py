"""Machine submissions, escaped Markdown and byte-budgeted text previews."""
import csv
import io
import os
import re

from . import field_proof
from .native.database import check_receipt
from .mobile.invalidation import full_snapshot, stale_reason
from .protocol import Fault, encode, result
from .evidence import companions, lineage
from .workspace import staged_file


def preview(text, cursor=0, **extra):
    if cursor > len(text):
        raise Fault("预览位置越界")
    n = min(3450, len(text)-cursor)
    while len(encode(text[cursor:cursor+n])) > 3500:
        n = max(1, int(n*0.8))
    end = cursor+n
    return {"text": text[cursor:end], "next": end if end < len(text) else None, **extra}


def inline(value):
    line = " ".join(str(value).splitlines())
    return re.sub(r"([\\*_\x60\[\]()#!<>|~&])", r"\\\1", line)


def literal(value):
    return "\n".join("    " + line for line in str(value).splitlines())


def safe_cell(value):
    if value.startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")) and not re.fullmatch(
            r"-[0-9]+(?:\.[0-9]+)?", value):
        return "'" + value
    return value


class Reports:
    def __init__(self, ws):
        self.ws = ws

    def snapshot(self, strict=False):
        pairs = []
        checked_runs = {}
        with self.ws.lock:
            for q in self.ws.docs("question"):
                answer = self.ws.require("answer", q["answer_id"]) if "answer_id" in q else None
                if strict and (reason := stale_reason(self.ws, q, answer or {}, checked_runs=checked_runs)):
                    raise Fault(f"{q['qid']} 已过期（STALE），{reason}，请复核后重新提交")
                if strict and answer:
                    nodes = lineage(self.ws, answer["uri"])
                    if nodes[0]["sha256"] != answer["sha256"] or nodes[-1]["sha256"] != answer["source_sha256"]:
                        raise Fault("证据摘要与提交时不一致")
                    if answer["entity"] and not self.ws.db.execute(
                            "SELECT 1 FROM entities WHERE id=? AND uri=?",
                            (answer["entity"], answer["uri"])).fetchone():
                        raise Fault(f"{q['qid']} 关联的解析结果已更新，请复核并重新提交")
                    receipt = field_proof.replay(self.ws, answer)
                    if "related" in answer:
                        try:
                            current = companions(self.ws, nodes[0], answer["entity"], receipt)
                        except (Fault, OSError) as exc:
                            raise Fault(f"{q['qid']} 关联文件已变化或不可用，请复核后重新提交") from exc
                        if current != answer["related"]:
                            raise Fault(f"{q['qid']} 关联文件与提交时不同，请复核后重新提交")
                    if answer["rule"].get("proof"):
                        proof = self.ws.require("calculation", answer["rule"]["proof"])
                        if proof["uri"] != answer["uri"] or proof["sha256"] != answer["sha256"]:
                            raise Fault("资金凭证与证据不符")
                        check_receipt(self.ws, proof)
                    if "signature" in answer:
                        from .investigation import verify_signature
                        verify_signature(self.ws,answer)
                    for human in self.references(q, answer):
                        for uri, digest in zip(human["uris"], human.get("source_sha256",human.get("image_sha256", []))):
                            if lineage(self.ws, uri)[0]["sha256"] != digest:
                                raise Fault(f"{q['qid']} 协查来源已变化")
                pairs.append((q, answer))
        return pairs

    def references(self, q, answer):
        return [h for h in self.ws.docs("human", qid=q["qid"], state="RESOLVED")
                if h["ended"] <= answer["ts"] and answer["uri"] in h["uris"]]

    def blf_position(self, answer):
        """Resolve the exact bound entity. Compressed frames can share a file offset."""
        if not answer.get("entity"):
            return None
        with self.ws.lock:
            row = self.ws.db.execute(
                """SELECT json_extract(body,'$.data.frame'),json_extract(body,'$.data.timestamp_ns'),
                          json_extract(body,'$.data.container_offset'),json_extract(body,'$.data.uncompressed_offset'),
                          json_extract(body,'$.data.compressed'),json_extract(body,'$.data.end_container_offset'),
                          json_extract(body,'$.offset')
                   FROM entities WHERE id=? AND uri=? AND kind IN ('blf_frame','can_frame','edr','can_review')""",
                (answer["entity"], answer["uri"])).fetchone()
        if not row or row[0] is None or row[1] is None:
            return None
        frame, timestamp, container, inner, compressed, end, offset = row
        parts = [f"帧号 {frame}", f"相对时间 {timestamp} ns", f"文件偏移 {offset} B"]
        if container is not None:
            parts.extend([f"{'zlib' if compressed else '未压缩'}容器起点 {container} B", f"容器内展开偏移 {inner} B"])
        if end is not None:
            parts.append(f"末段容器起点 {end} B")
        return " · ".join(parts)

    def markdown(self, pairs):
        submitted = sum(1 for q, answer in pairs if answer and not q.get("stale_reason"))
        out = ["# 证枢 · 竞赛解题记录", "", f"案件 {inline(self.ws.root.name)}", "",
               f"已提交 {submitted} / {len(pairs)} 题。时间记录使用 UTC，文件偏移从 0 开始，行号从 1 开始。", ""]
        for q, a in pairs:
            out.extend([f"## {q['qid']} · {q['track']}", "", inline(q["text"]), ""])
            if not a:
                out.extend(["等待人工协查" if q["state"] == "WAITING_HUMAN" else "待作答", ""])
                continue
            status = ("**已过期（STALE）** " + inline(q["stale_reason"]) + "，请复核后重新提交"
                      if q.get("stale_reason") else "**门禁通过**")
            out.extend([status, "", literal(a["value"]), "",
                        "本次提交 " + a["ts"] + " · " + a["id"], "",
                        "解析方法或操作记录", "", literal(a["command"]), "",
                        "位置与门禁规则", "", literal(encode({"location": a["location"], "rule": a["rule"],
                                                     "entity": a["entity"]}).decode()), ""])
            if "verification" in a:
                receipt = self.ws.require("answer_evidence", a["id"])
                out.extend(["复核范围 · " + a["verification"]["label"], "",
                            literal(encode(receipt).decode()), ""])
            else:
                out.extend(["历史提交未记录逐字段回执", ""])
            if "signature" in a:
                signature = self.ws.require("human_signature",a["id"])
                out.extend(["人工复核与签署", "", literal(encode(signature).decode()), ""])
            if "mobile_snapshot" in a:
                out.extend(["移动来源与裁决快照", "", literal(encode(full_snapshot(self.ws,a)).decode()), ""])
            if position := self.blf_position(a):
                out.extend(["BLF 帧位置", "", literal(position), ""])
            if a["rule"].get("proof"):
                doc = self.ws.require("calculation", a["rule"]["proof"])
                out.extend(["只读核算及绑定参数", "", literal(encode(doc["result"]).decode()), ""])
            out.extend(["证据路径，按当前文件至原始检材排列", ""])
            uri = a["uri"]
            while uri:
                node = self.ws.node(uri)
                out.extend([literal(node["uri"]), literal("SHA-256 " + node["sha256"]), ""])
                uri = node["source"]
            for link in a.get("related", []):
                out.extend([link["role"], "", literal(link["uri"]), literal("SHA-256 " + link["sha256"]), ""])
            for human in self.references(q, a):
                out.extend(["人工协查 " + human["id"], "", literal(human["question"]),
                            literal(human["text"])])
                for idx, uri in enumerate(human["uris"]):
                    out.append(literal(("主图 " if not idx else f"对照图 {idx} ") + uri))
                    if human.get("image_sha256"):
                        out.append(literal("SHA-256 " + human["image_sha256"][idx]))
                out.append("")
        return "\n".join(out).rstrip() + "\n"

    def preview(self, cursor=0):
        pairs = self.snapshot()
        return result("解题记录预览", preview(self.markdown(pairs), cursor, total=len(pairs),
                                           completed=sum(1 for q, a in pairs if a and not q.get("stale_reason"))))

    def render(self, pairs, format):
        if format not in ("md", "json", "csv", "txt"):
            raise Fault("导出格式应为 md、csv、txt 或 json")
        answers = [(q["qid"], a["value"] if a else "") for q, a in pairs]
        name = "writeup.md" if format == "md" else "answers."+format
        hints = []
        pending = sum(not a for _, a in pairs)
        if pending:
            hints.append(f"还有 {pending} 道题未提交，导出时保留空值")
        if format == "md":
            content = self.markdown(pairs).encode()
        elif format == "json":
            content = encode(dict(answers)) + b"\n"
        elif format == "txt":
            content = "".join(f"{qid}\t{value}\n" for qid, value in answers).encode()
        else:
            buffer = io.StringIO(newline="")
            writer = csv.writer(buffer)
            writer.writerow(["qid", "answer"])
            writer.writerows((qid, safe_cell(value)) for qid, value in answers)
            if any(safe_cell(value) != value for _, value in answers):
                hints.append("CSV 已转义公式前缀，原样提交请使用 JSON 或 TXT")
            content = buffer.getvalue().encode("utf-8-sig")
        return name, content, hints

    def export(self, format):
        with self.ws.transaction():
            pairs = self.snapshot(strict=True)
            name, content, hints = self.render(pairs, format)
            path = self.ws.root / name
            pending = sum(not a for _, a in pairs)
            with staged_file(path, lambda out: out.write(content)) as tmp:
                if pairs != self.snapshot(strict=True):
                    raise Fault("报告定稿前证据已变化，请复核重试")
                os.replace(tmp, path)
            self.ws.emit("REPORT_EXPORTED", {"name": name, "pending": pending})
        return result("导出完成", {"file": name, "total": len(pairs), "pending": pending}, path, hints)
