"""Deterministic answer calculations with an explicit, bounded format gate."""
from __future__ import annotations

import ipaddress
import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext

from .native.database import check_receipt, minor_units, money
from .protocol import Fault, result
from .microtools import HASHES

BEIJING = timezone(timedelta(hours=8))
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
REGEX_WORKER = """
import json,re,sys
try:
    pattern, value = json.loads(sys.stdin.buffer.read())
    match = re.fullmatch(pattern, value)
except (re.error,OverflowError,RecursionError,ValueError,MemoryError):
    sys.exit(2)
sys.exit(0 if match else 1)
"""


def fullmatch(pattern: str, value: str):
    if not isinstance(pattern, str) or not 1 <= len(pattern.encode()) <= 400 or len(value) > 256:
        raise Fault("正则或答案太长")
    # Python re has no timeout. A short-lived isolated interpreter bounds backtracking.
    try:
        check = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", REGEX_WORKER],
                               input=json.dumps([pattern, value]).encode(), shell=False,
                               timeout=0.75, stdin=None, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise Fault("格式正则耗时过长，请简化") from exc
    if check.returncode not in (0, 1):
        raise Fault("无效答案正则")
    return check.returncode == 0


def epoch(text: str) -> Decimal:
    if not isinstance(text, str):
        raise Fault("时间须为 ISO 字符串或 Unix 时间戳")
    text = text.strip()
    if re.fullmatch(r"-?\d{1,19}(?:\.\d{1,9})?", text):
        digits = len(text.lstrip("-"))
        if "." not in text and digits in (13, 16, 19):
            return Decimal(text).scaleb(10-digits)
        return Decimal(text)
    try:
        instant = datetime.fromisoformat(text)
        if not instant.tzinfo:
            instant = instant.replace(tzinfo=UTC)
        diff = instant.astimezone(UTC) - EPOCH
        result = Decimal(diff.days*86400 + diff.seconds) + Decimal(diff.microseconds).scaleb(-6)
        if ns := re.search(r"(?:T| )\d\d:\d\d:\d\d[.,]\d{6}(\d{1,3})(?:Z|[+-]|$)", text):
            result += Decimal(ns[1]).scaleb(-6-len(ns[1]))
        return result
    except (ValueError, OverflowError) as exc:
        raise Fault("时间格式错误，请使用 ISO 8601 或 Unix 时间戳") from exc


def beijing(text):
    try:
        utc = EPOCH + timedelta(seconds=int(epoch(text).__floor__()))
        return utc.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError) as exc:
        raise Fault("时间超出支持范围") from exc


def difference(start, end):
    value = format(epoch(end) - epoch(start), "f")
    return value.rstrip("0").rstrip(".") if "." in value else value


def checksum_slice(value, start=0, length=None):
    if length is None and type(start) is int:
        length = len(value) - start
    if (type(start) is not int or type(length) is not int
            or start < 0 or length < 1 or start+length > len(value)):
        raise Fault("切片越界，起点从 0 开始")
    return value[start:start+length]


class AnswerGate:
    def __init__(self, ws, file_hash):
        self.ws, self.file_hash = ws, file_hash

    def compute(self, kind, value=None, end=None, uri=None, start=0, length=None, uppercase=False):
        data = {"kind": kind}
        if kind in HASHES:
            if not uri:
                raise Fault("哈希计算需要检材 URI")
            verification = self.file_hash(kind, uri)
            if verification.get("queued"):
                return result("正在计算文件摘要", dict(verification, kind=kind),
                              hints=["等待 job.get 完成后，以相同的起点和长度再次调用 gate.compute"])
            hexdigest = verification["value"]
            answer = checksum_slice(hexdigest, start, length)
            if uppercase:
                answer = answer.upper()
            data.update(uri=verification["uri"], start=start, length=len(answer))
        elif kind == "beijing":
            answer = beijing(value)
            data.update(zone="UTC+08:00")
        elif kind == "duration":
            answer = difference(value, end)
        elif kind == "money":
            answer = money(minor_units(value))
        else:
            raise Fault("未知计算类型")
        return result("确定性计算", dict(data, value=answer))

    def check(self, value, rule, uri=None):
        if not isinstance(rule, dict):
            raise Fault("门禁规则无效")
        allowed = {"kind", "pattern", "input", "end", "uri", "start", "length",
                   "proof", "field", "uppercase", "precision", "status", "table", "address", "packet_time",
                   "currency", "unit", "project", "account", "column"}
        if rule.keys() - allowed:
            raise Fault("存在未知门禁参数")
        precision = rule.get("precision")
        if "precision" in rule and (type(precision) is not int or not 0 <= precision <= 9):
            raise Fault("小数精度应为 0 到 9")
        if any(not isinstance(v, str) for k, v in rule.items()
               if k not in ("start", "length", "uppercase", "precision")):
            raise Fault("门禁参数类型错误")
        if type(rule.get("uppercase", False)) is not bool:
            raise Fault("哈希大小写参数无效")
        issues, expected = [], None
        if not value or value.strip() != value or len(value) > 256 or not value.isprintable():
            issues.append("答案须为单行，不能留空或带首尾空格")
        if not issues and "pattern" in rule and not fullmatch(rule["pattern"], value):
            issues.append("与题干指定的完整格式不符")
        if rule.get("address") == "ipv4":
            try:
                ipaddress.IPv4Address(value)
            except ValueError:
                issues.append("IPv4 地址无效，请核对每段数字")
        if precision is not None:
            suffix = rf"\.[0-9]{{{precision}}}" if precision else ""
            if not re.fullmatch(r"-?(?:0|[1-9][0-9]*)" + suffix, value):
                issues.append(f"请按要求保留 {precision} 位小数")
        kind = rule.get("kind", "text")
        target = rule.get("uri") or uri
        if target:
            self.ws.resolve(target)
            if uri and self.ws.node(uri)["uri"] != self.ws.node(target)["uri"]:
                raise Fault("规则中的文件与证据不一致")
        if kind in ("finance","ledger"):
            proof_id = rule.get("proof","")
            proof = self.ws.get("calculation",proof_id)
            if not proof and self.ws.get("mobile_ledger",proof_id):
                raise Fault("手填试算不能绑定答案，请用 ledger.certify 从登记来源生成凭证")
            if not proof or proof["method"] != kind or proof.get("id") != proof_id:
                raise Fault("需要与题型一致的资金核算凭证，收支与结算不能混用")
            data = proof["result"]
            if kind == "ledger":
                if data["status"] != "computed" or data["amount"] is None:
                    raise Fault("资金证据不足或仍有争议，不能作为答题凭证")
                if rule.get("field") != data["field"]:
                    raise Fault("账本凭证与题目所问的金额类型不一致")
                scope = {k:data.get(k) for k in ("project","currency","unit","account","table")}
                expected = data["amount"]
            else:
                field = rule.get("field","net")
                if field not in {"net","income","expense","count","net_cents"} or data.get("field",field)!=field:
                    raise Fault("收支凭证与题目所问的金额类型不一致")
                scope = dict(table=data["table"],column=data["column"],status=data["status"],
                             currency=data.get("currency","CNY"),
                             unit={"net_cents":"cents","count":"count"}.get(field,"yuan"))
                expected = str(data[field])
            if any(rule[k] != scope.get(k) for k in ("currency","unit","project","account","table","column","status")
                   if k in rule):
                raise Fault("核算凭证的表名、列名、币种、单位或状态筛选与题干不符")
            check_receipt(self.ws, proof)
            if self.ws.node(proof["uri"])["sha256"] != proof["sha256"]:
                raise Fault("资金凭证摘要与证据不一致")
            if target and self.ws.node(target)["uri"] != proof["uri"]:
                raise Fault("核算凭证与证据不一致")
        elif kind != "text":
            answer = self.compute(kind, rule.get("input", value if kind == "money" else None),
                                  rule.get("end"), target, rule.get("start", 0), rule.get("length"))
            if answer["data"].get("queued"):
                job = answer["data"]["job"]
                issues.append(f"文件摘要正在后台计算，任务 {job} 完成后可再次校验")
                return {"accepted": False, "issues": issues, "expected": None, "kind": kind, "job": job}
            expected = answer["data"]["value"]
            if rule.get("uppercase") and kind in HASHES:
                expected = expected.upper()
        if expected is not None and precision is not None and kind in ("duration", "money", "finance", "ledger"):
            with localcontext() as ctx:
                ctx.prec = max(64, len(expected)+12)
                expected = format(Decimal(expected).quantize(
                    Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP), "f")
        if expected is not None and value != expected:
            issues.append("与确定性计算结果不一致")
        return {"accepted": not issues, "issues": issues, "expected": expected, "kind": kind}
