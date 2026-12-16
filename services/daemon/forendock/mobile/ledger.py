"""Reconcile agreed amounts and statement transactions without inferring payments from receipts."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from decimal import Decimal, localcontext

from ..protocol import Fault

_UNITS = {"cents": 1, "yuan": 100, "wan": 1_000_000}
_CONFIRMED = ("succeeded", "posted", "completed", "confirmed")
_VOUCHERS = ("screenshot", "notification", "voucher", "ocr", "chat", "message", "oral", "notice")
_FIELDS = {"agreement": "agreed_cents", "payment": "confirmed_payment_cents",
           "refund": "confirmed_refund_cents", "reversal": "unreflected_reversal_cents"}
_FORMULA = ("outstanding_cents = agreed_cents - confirmed_payment_cents "
            "+ confirmed_refund_cents + unreflected_reversal_cents")


def _cents(amount, unit):
    if not isinstance(unit, str) or unit not in _UNITS or type(amount) not in (int, str, Decimal):
        raise Fault("金额须为整数或十进制文本，单位须为 cents、yuan 或 wan")
    # Bound both the coefficient and the exponent before expanding a Decimal.
    if isinstance(amount, Decimal):
        if not amount.is_finite() or abs(amount.as_tuple().exponent) > 64 or amount.adjusted() > 63:
            raise Fault("金额超出精算范围")
        text = format(amount, "f")
    else:
        text = str(amount)
    if not re.fullmatch(r"[0-9]{1,64}(?:\.[0-9]{1,64})?", text):
        raise Fault("金额须为非负十进制数，资金方向由交易类型指定")
    # as_integer_ratio avoids rounding when the ambient Decimal context has low precision.
    numerator, denominator = Decimal(text).as_integer_ratio()
    cents, fraction = divmod(numerator * _UNITS[unit], denominator)
    if fraction:
        raise Fault("金额精度不足一分，不能舍入计入")
    return cents


def _display(cents, unit):
    if unit == "cents":
        return str(cents)
    with localcontext() as ctx:
        ctx.prec = len(str(abs(cents))) + 8
        value = Decimal(cents) / _UNITS[unit]
        return format(value, ".2f") if unit == "yuan" else format(value, ".6f").rstrip("0").rstrip(".")


def _digest(doc):
    try:
        content = json.dumps(doc, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
        return hashlib.sha256(content.encode()).hexdigest()
    except (TypeError, ValueError, RecursionError) as exc:
        raise Fault("流水和来源须为可序列化的 JSON") from exc


def _entry(index, raw):
    if not isinstance(raw, dict):
        raise Fault("每条账目须为对象")
    kind, project, currency = raw.get("kind"), raw.get("project"), raw.get("currency", "CNY")
    if not isinstance(kind, str) or kind not in (*_FIELDS, "voucher"):
        raise Fault("账目类型须为 agreement、payment、refund、reversal 或 voucher")
    if (project is not None and (not isinstance(project, str) or not project.strip())
            or not isinstance(currency, str) or not currency.strip()):
        raise Fault("项目和币种须为非空文本")
    for flag in ("already_reflected_in_net", "tx_id_reliable"):
        if flag in raw and type(raw[flag]) is not bool:
            raise Fault(f"{flag} 须为布尔值")
    amount = raw.get("amount")
    cents = None if kind == "voucher" and "amount" not in raw else _cents(amount, raw.get("unit", "yuan"))
    original = dict(raw)
    if isinstance(amount, Decimal):
        original["amount"] = str(amount)
    return dict(index=index, raw=original, kind=kind, project=project, currency=currency, amount_cents=cents,
                included=False, exclusion_reason=None)


def _identify(item, transactions):
    raw, kind = item["raw"], item["kind"]
    voucher = kind == "voucher" or any(raw.get(key) in _VOUCHERS for key in ("source_kind", "source"))
    status = raw.get("status", "confirmed" if kind == "agreement" else None)
    if kind == "agreement":
        if status in _CONFIRMED:
            item["included"] = True
        else:
            item["exclusion_reason"] = "unconfirmed_status"
        return
    if not voucher and status not in _CONFIRMED:
        item["exclusion_reason"] = "unconfirmed_status"
        return
    identity = tuple(raw.get(field) for field in ("channel", "account", "tx_id"))
    if not raw.get("tx_id_reliable", True) or any(
            type(value) not in (str, int) or not str(value).strip() for value in identity):
        item["exclusion_reason"] = "unreliable_identity"
        return
    direction = raw.get("direction")
    allowed = ("out", "outgoing", "debit", "payment") if kind == "payment" else ("in", "incoming", "credit", kind)
    if not voucher and direction is not None and direction not in allowed:
        item["exclusion_reason"] = "direction_mismatch"
        return
    statements, vouchers = transactions[identity]
    (vouchers if voucher else statements).append(item)


def _match(statements, vouchers):
    # Resolve as a group so a screenshot arriving first cannot become the counted record.
    facts = {(row["kind"], row["amount_cents"], row["raw"].get("already_reflected_in_net", False))
             for row in statements}
    if len(facts) != 1:
        for item in statements + vouchers:
            item["exclusion_reason"] = "conflicting_transaction" if facts else "missing_statement"
        return
    primary = statements[0]
    if primary["kind"] == "reversal" and primary["raw"].get("already_reflected_in_net"):
        primary["exclusion_reason"] = "already_reflected_in_net"
    else:
        primary["included"] = True
    primary["voucher_indices"] = []
    for item in statements[1:]:
        item.update(attached_to=primary["index"], exclusion_reason="duplicate_transaction")
    for item in vouchers:
        item["attached_to"] = primary["index"]
        if item["amount_cents"] not in (None, primary["amount_cents"]):
            item["exclusion_reason"] = "conflicting_voucher"
        else:
            item["exclusion_reason"] = "duplicate_voucher"
            primary["voucher_indices"].append(item["index"])


def _total(project, currency, items, display_unit):
    transactions = defaultdict(lambda: ([], []))
    for item in items:
        _identify(item, transactions)
    for statements, vouchers in transactions.values():
        _match(statements, vouchers)

    values = dict.fromkeys(_FIELDS.values(), 0)
    kinds = set()
    for item in items:
        if item["included"]:
            kinds.add(item["kind"])
            values[_FIELDS[item["kind"]]] += item["amount_cents"]
    total = dict(project=project, currency=currency, **values, status="pending_evidence",
                 outstanding_cents=None, display_amount=None, calculation=None)
    if {"agreement", "payment"} <= kinds:
        agreed, paid = values["agreed_cents"], values["confirmed_payment_cents"]
        refunded, reversed_amount = values["confirmed_refund_cents"], values["unreflected_reversal_cents"]
        outstanding = agreed - paid + refunded + reversed_amount
        total.update(status="computed", outstanding_cents=outstanding, display_amount=_display(outstanding, display_unit),
                     calculation=f"{agreed} - {paid} + {refunded} + {reversed_amount} = {outstanding}")
    return total


def reconcile_ledger(entries, *, display_unit="yuan", project=None):
    """Use non-negative amounts from the payer's perspective, retaining every input and its decision.

    The payment/refund/reversal kinds denote statement rows. Receipts and notifications are
    evidence links only. Each included, excluded or pending row has a zero-based input index.
    """
    if not isinstance(entries, (list, tuple)) or display_unit not in ("yuan", "wan"):
        raise Fault("请提供账目数组，显示单位须为 yuan 或 wan")
    if project is not None and (not isinstance(project, str) or not project.strip()):
        raise Fault("项目须为非空文本")
    items = [_entry(index, raw) for index, raw in enumerate(entries)]
    groups = defaultdict(list)
    for item in items:
        if project is not None and item["project"] != project:
            item["exclusion_reason"] = "out_of_scope"
        else:
            groups[item["project"], item["currency"]].append(item)
    totals = [_total(*scope, rows, display_unit) for scope, rows in groups.items()]
    status = "computed" if totals and all(group["status"] == "computed" for group in totals) else "pending_evidence"
    included, excluded, pending = [], [], []
    for item in items:
        if item["included"]:
            included.append(item)
        elif item["exclusion_reason"] in ("unreliable_identity", "missing_statement", "conflicting_transaction",
                                          "conflicting_voucher", "direction_mismatch"):
            pending.append(item)
        else:
            excluded.append(item)
    inputs = dict(entries=[row["raw"] for row in items], project=project, display_unit=display_unit)
    result = dict(status=status, project=project, display_unit=display_unit, formula=_FORMULA, totals=totals,
                  included=included, excluded=excluded, pending_review=pending, input_digest=_digest(inputs))
    result["digest"] = _digest(result)
    return result
