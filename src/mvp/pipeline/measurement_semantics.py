"""Pure observed-measurement safeguards shared across collector generations.

This module has no collector, service, network, filesystem or model dependency.
Keeping it independent lets freshly loaded analysis validate raw measurements
when a long-lived worker still has an older collector module cached.
"""
from __future__ import annotations

import math
import re
from typing import Any
import unicodedata

POLICY_VERSION = "observed_measurement_semantics_v1"


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) and value >= 0 else None
    raw = unicodedata.normalize("NFKC", str(value)).strip().replace("−", "-")
    # Only genuine thousands separators may disappear.  Removing every comma
    # would turn an ambiguous pair such as '19,29' into an invented 1,929.
    for group in re.findall(r"\d[\d,]*", raw):
        if "," in group and not re.fullmatch(r"\d{1,3}(?:,\d{3})+", group):
            return None
    raw = raw.replace(",", "")
    # Require one whole numeric token, including scientific notation.  This
    # rejects ranges even when currency/unit text surrounds either endpoint,
    # compound Chinese magnitudes, and multi-price promotional expressions.
    matches = list(re.finditer(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", raw))
    if len(matches) != 1:
        return None
    match = matches[0]
    remainder = raw[:match.start()] + raw[match.end():]
    if re.search(r"[-~～至到–—]", remainder) or re.search(r"[eE]\s*$", raw[match.end():]):
        return None
    suffix = raw[match.end():]
    magnitude = re.match(r"\s*([十百千万亿萬億kKwWmM])", suffix)
    if magnitude:
        tail = suffix[magnitude.end():]
        # Do not consume the first magnitude in 千万/万亿/million-like text.
        if re.match(r"\s*[十百千万亿萬億kKwWmM]", tail) or (tail and tail[0].isascii() and tail[0].isalpha()):
            return None
    elif re.match(r"\s*[A-Za-z]", suffix) and not re.match(r"\s*(?:CNY|RMB|USD|EUR|GBP|units?|pieces?|orders?|buyers?|views?|likes?)\b", suffix, re.I):
        return None
    factor = {"十": 10, "百": 100, "千": 1000, "万": 10000, "萬": 10000,
              "亿": 100000000, "億": 100000000, "k": 1000, "w": 10000, "m": 1000000}.get(magnitude.group(1).lower(), 1) if magnitude else 1
    result = float(match.group()) * factor
    return result if result >= 0 and math.isfinite(result) else None

def _point_price(value: Any) -> float | None:
    """Accept an explained, whole point-amount expression, never a fragment."""
    if not isinstance(value, str):
        return _number(value)
    raw = unicodedata.normalize("NFKC", value).strip().replace("−", "-")
    numeric = r"[+]?(?:\d+(?:,\d{3})*(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
    currency = r"CNY|RMB|人民币|USD|EUR|GBP|[¥￥$€£]"
    match = re.fullmatch(
        r"\s*(?:(?:价格|售价|现价|单价|当前售价|到手价|券后价|券后|优惠价|活动价|折后价)\s*[:：]?\s*)?"
        rf"(?P<before>{currency})?\s*(?P<amount>{numeric})\s*(?P<magnitude>[十百千万亿萬億])?\s*"
        rf"(?P<after>元|{currency})?\s*(?:/(?:件|个|只|套|本|包|袋))?\s*", raw, re.I)
    if not match:
        return None
    aliases = {"cny": "CNY", "rmb": "CNY", "人民币": "CNY", "元": "CNY", "¥": "CNY", "￥": "CNY",
               "$": "USD", "usd": "USD", "€": "EUR", "eur": "EUR", "£": "GBP", "gbp": "GBP"}
    before = aliases.get((match["before"] or "").casefold())
    after = aliases.get((match["after"] or "").casefold())
    if before and after and before != after:
        return None
    return _number(match["amount"] + (match["magnitude"] or ""))

def _price_currency_audit(value: Any, declared=None, secondary_declared=None) -> dict:
    """Cross-check literal currency declarations without converting amounts."""
    aliases = {"cny": "CNY", "rmb": "CNY", "人民币": "CNY", "元": "CNY",
               "美元": "USD", "欧元": "EUR", "英镑": "GBP", "日元": "JPY", "€": "EUR"}
    def code(item):
        raw = unicodedata.normalize("NFKC", str(item or "")).strip()
        return aliases.get(raw.casefold()) or (raw.upper() if re.fullmatch(r"[a-zA-Z]{3}", raw) else None)
    raw = unicodedata.normalize("NFKC", str(value or "")) if isinstance(value, str) else ""
    tokens = re.findall(r"(?<![A-Za-z])(?:CNY|RMB|USD|EUR|GBP|JPY|HKD|CAD|AUD|NZD|SGD)(?![A-Za-z])|人民币|美元|欧元|英镑|日元|元|[¥$€£]", raw, re.I)
    displayed = {code(token) for token in tokens if code(token) is not None}
    declarations = {code(item) for item in (declared, secondary_declared) if code(item) is not None}
    symbols = {token for token in tokens if token in {"¥", "$", "£"}}
    reasons = []
    if len(displayed | declarations) > 1:
        reasons.append("price_currency_conflict")
    # ¥ is compatible with an explicit CNY/JPY declaration, but establishes
    # neither by itself.  $/£ are kept unresolved instead of guessed as USD/GBP.
    if "¥" in symbols and (not declarations or not declarations <= {"CNY", "JPY"}):
        reasons.append("price_currency_symbol_unresolved" if not declarations else "price_currency_conflict")
    if symbols.intersection({"$", "£"}):
        reasons.append("price_currency_symbol_unresolved")
    return {"policy": "literal_currency_crosscheck_no_conversion_v1",
            "status": "conflicting" if "price_currency_conflict" in reasons else "unresolved" if reasons else "no_conflict_detected",
            "declared_currency": declared, "secondary_declared_currency": secondary_declared,
            "display_currency_markers": sorted([*displayed, *symbols]), "reasons": list(dict.fromkeys(reasons)),
            "currency_inferred": False}

def _count_display_match(value: Any):
    """Share one whole-display grammar for numbers and their stated units."""
    if not isinstance(value, str):
        return None
    raw = unicodedata.normalize("NFKC", value).strip().replace("−", "-")
    numeric = r"[-+]?(?:\d+(?:,\d{3})*(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
    label = r"累计|总计|总|本月|月销|月|已售|售出|销量|售|付款人数|订单数|成交|销售|sold|sales|total"
    limit = (r"[<>≤≥≦≧]=?|至少|不少于|不低于|不小于|超过|高于|大于|至多|不足|不到|不超过|不高于|不大于|不多于|"
             r"少于|低于|小于|约|大概|at\s+least|at\s+most|more\s+than|less\s+than|up\s+to|minimum|maximum|over|under|about|approximately|around|from|~")
    noun = r"人(?:已)?付款|人购买|已付款|付款|件|人|单|笔|个|套|条|份|units?|pieces?|orders?|buyers?|people"
    return re.fullmatch(rf"\s*(?P<labels>(?:(?:{label})\s*[:：]?\s*)*)(?:(?:{limit})\s*)*"
        rf"(?P<number>{numeric})\s*(?P<magnitude>[十百千万亿萬億kKwWmM])?\s*\+?\s*"
        rf"(?P<noun>{noun})?\s*(?:已售)?\s*(?:(?:以上|以下|左右|起|onwards|minimum|maximum)\s*)*", raw, re.I)

def _count_number(value: Any) -> float | None:
    """Parse a whole count display; percentages/money/weight are not counts."""
    if not isinstance(value, str):
        return _number(value)
    match = _count_display_match(value)
    return _number(match["number"] + (match["magnitude"] or "")) if match else None

def _sales_display_units(value: Any) -> list[str]:
    """Read only explicit count nouns; bare numbers do not establish a unit."""
    match = _count_display_match(value)
    if match is None:
        return []
    units = set()
    labels, noun = match["labels"] or "", (match["noun"] or "").casefold()
    if "付款人数" in labels:
        units.add("purchasers")
    if "订单数" in labels:
        units.add("orders")
    if noun in {"件", "个", "套", "条", "份", "unit", "units", "piece", "pieces"}:
        units.add("units")
    elif noun in {"单", "笔", "order", "orders"}:
        units.add("orders")
    elif noun.startswith("人") or noun in {"buyer", "buyers", "people"}:
        units.add("purchasers")
    return sorted(units)

def _sales_display_constraints(value: Any) -> dict:
    """Separate lower/upper bounds and approximation from a displayed count."""
    raw = unicodedata.normalize("NFKC", str(value or "")).casefold()
    lower = (r"(?:\d|[十百千万亿萬億kwm])\s*\+(?!\d)|以上|至少|不少于|不低于|不小于|"
             r"(?<!不)(?:超过|高于|大于)|[>≥≧]|(?<![a-z])(?:at\s+least|minimum|more\s+than|over|from|onwards)(?![a-z])")
    upper = (r"以下|至多|不足|不到|不超过|不高于|不大于|不多于|"
             r"(?<!不)(?:少于|低于|小于)|[<≤≦]|(?<![a-z])(?:at\s+most|maximum|less\s+than|under|up\s+to)(?![a-z])")
    approximate = r"约|左右|大概|差不多|(?<![a-z])(?:about|approx(?:imately)?|around|circa)(?![a-z])|~"
    return {"lower_bound": bool(re.search(lower, raw)), "upper_bound": bool(re.search(upper, raw)),
            "approximate": bool(re.search(approximate, raw))}
