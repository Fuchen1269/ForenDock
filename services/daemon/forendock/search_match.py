"""Field-level literal and typed matches on registered case data only."""
from __future__ import annotations

import re

from .mobile.exports import ALIASES
from .mobile.ledger import _cents
from .mobile.reconcile import timestamp
from .protocol import Fault, encode

SCOPES = {"all", "files", "text", "entities", "database", "messages", "history", "residual", "attachments", "media"}
MODES = {"literal", "exact", "filename", "path", "phone", "user_id", "msg_id", "hash", "amount"}
USER = {"user_id","userid","uid","username","user","account_id","account","account_alias","uin","wxid",
        "sender_id","from_id","contact_id","recipient_id","peer_id","talker","用户ID","用户编号","账号","微信号"}
MESSAGE = {"local_msg_id","server_msg_id","msg_server_id","meslocalid","messvrid","messageid"}
AMOUNTS = {"amount","value_cents","cents","total","amount_cents","money","balance","金额","交易金额","余额","支付金额"}
PHONE = re.compile(r"(?:\+?[0-9][ .()\-]*){4,32}")
NUMBER = re.compile(r"[+\-]?[0-9]{1,64}(?:\.[0-9]{1,64})?")


def _keys(names):
    return {s.casefold() for s in names}


def _money(value, unit):
    if type(value) not in (int,str) or not NUMBER.fullmatch(str(value)):
        return None
    text = str(value)
    try:
        return (-1 if text.startswith("-") else 1)*_cents(text.lstrip("+-"),unit)
    except Fault:
        return None


def _walk(obj, path=()):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield path+(key,),key,True
            yield from _walk(value,path+(key,))
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            yield from _walk(value,path+(index,))
    else:
        yield path,obj,False


class Matcher:
    def __init__(self, options):
        self.options = options
        self.mode, self.scope = options["mode"], options["scope"]
        self.query = options["query"]
        self.needle = self.query.casefold()
        self.field = options.get("field")
        self.table = options.get("table")
        self.clock = options.get("time_field")
        self.unit = options.get("unit","yuan")
        if self.mode not in MODES or self.scope not in SCOPES:
            raise Fault("全案检索模式或范围无效")
        if self.unit not in ("yuan","wan","cents"):
            raise Fault("请指定 yuan、wan 或 cents")
        if self.mode=="amount":
            self.amount = _money(self.query,"yuan")
            if self.amount is None:
                raise Fault("金额检索请用精确到分的十进制元")
        if self.mode=="hash" and not re.fullmatch(r"[0-9a-fA-F]{1,128}",self.query):
            raise Fault("摘要或摘要片段仅接受十六进制")
        if self.mode=="phone":
            self.phone = re.sub(r"\D","",self.query)
            if not 4<=len(self.phone)<=32 or not PHONE.fullmatch(self.query):
                raise Fault("号码检索需要 4 至 32 位数字，可带区号与分隔符")
        self.start, self.end = (timestamp(options[k],strict=True) if k in options else None for k in ("since","until"))
        self.period = self.start is not None or self.end is not None
        if self.start is not None and self.end is not None and self.start > self.end:
            raise Fault("起始时间晚于截止时间")
        if not self.query and not (self.mode=="literal" and (self.period or self.field)):
            raise Fault("请输入检索词、指定字段或明确时间区间")
        self.message = _keys(MESSAGE | set(ALIASES["msg_id"]))
        self.user = _keys(USER | set(ALIASES["sender_id"]))
        self.amount_fields = _keys(AMOUNTS)

    def accepts(self, layer):
        if self.mode in ("filename","path"):
            return layer=="files" and self.scope in ("files","all")
        return self.scope in ("all",layer)

    def in_time(self, *times):
        return not self.period or any(n is not None and (self.start is None or n>=self.start)
                                      and (self.end is None or n<=self.end) for n in times)

    def match(self, key, value, is_key):
        mode = self.mode
        if is_key and mode not in ("literal","exact"):
            return False
        text = value if isinstance(value,str) else encode(value).decode()
        name = key.casefold()
        if mode=="phone":
            return any(self.phone in re.sub(r"\D","",m[0]) for m in PHONE.finditer(text))
        if mode=="hash":
            return bool(re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64}|[0-9a-fA-F]{96}|[0-9a-fA-F]{128}",
                                     text)) and self.needle in text.lower()
        if mode=="amount":
            if not self.field and name not in self.amount_fields and not name.endswith("_cents"):
                return False
            unit = "cents" if name=="cents" or name.endswith("_cents") else self.unit
            return _money(value,unit)==self.amount
        if mode=="msg_id" or mode=="user_id":
            columns = self.message if mode=="msg_id" else self.user
            return bool(self.field or name in columns) and type(value) in (str,int) and self.query==text
        if mode=="exact":
            return self.query == text
        return self.needle in text.casefold()

    def fields(self, data, ref, layer, *times):
        if not self.accepts(layer) or self.table and ref.get("table")!=self.table:
            return
        if self.clock:
            times = (timestamp(data.get(self.clock)),)
        if not self.in_time(*times):
            return
        if not self.query and not self.field:
            yield dict(ref, layer=layer, path=[], match="time", instants=[str(t) for t in times if t is not None])
            return
        for path, value, is_key in _walk(data):
            name = next((k for k in reversed(path) if isinstance(k,str)),"")
            if self.field and self.field not in path:
                continue
            if self.mode in ("filename","path") and name!=("name" if self.mode=="filename" else "relative"):
                continue
            if not self.match(name,value,is_key):
                continue
            row = dict(ref, layer=layer, path=list(path), value=value, match="key" if is_key else "value")
            if self.mode=="amount":
                row.update(cents=str(self.amount), unit="cents" if name.lower().endswith("_cents") or
                           name.lower()=="cents" else self.unit)
            if self.period:
                row["instants"] = [str(t) for t in times if t is not None]
            yield row
