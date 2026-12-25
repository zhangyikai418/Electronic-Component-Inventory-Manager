"""立创商城物料字段规范化：分类 / 封装 / 名称 / 值·型号。

目标：导入后的字段风格与用户手工维护的库存一致——
    名称    R/C/L 用“值”，其它用“型号/料号”
    值·型号 U 用型号，R/C/L 用值（C 附加额定电压），D 写“二极管/LED”，
            Connect 写“按键 / 间距+引脚数 / FPC…”等便于检索的描述
    封装    纯数字贴片封装加类别前缀（0603 -> C0603/R0603），
            插件/异形封装转成可读名称
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional

from classify import classify_component, crystal_name

_CAP_RE = re.compile(r"(\d+(?:\.\d+)?\s*(?:p|n|u|µ|m)?f\b)", re.IGNORECASE)
_RES_RE = re.compile(r"(\d+(?:\.\d+)?\s*(?:k|m)?\s*(?:ω|ohm)\b)", re.IGNORECASE)
_IND_RE = re.compile(r"(\d+(?:\.\d+)?\s*(?:p|n|u|µ|m)?h\b)", re.IGNORECASE)
_VOLT_RE = re.compile(r"(\d+(?:\.\d+)?\s*v\b)", re.IGNORECASE)
_CURR_RE = re.compile(r"(\d+(?:\.\d+)?\s*ma\b)", re.IGNORECASE)
_PINS_RE = re.compile(
    r"(\d+\s*[xX]\s*\d+\s*p(?:in)?s?|\d+\s*p(?:in)?s?|\d+\s*[Pp]数)", re.IGNORECASE
)
_PITCH_RE = re.compile(
    r"(?:p\s*[=:：]?\s*|间距\s*[:：]?\s*)(\d+(?:\.\d+)?)\s*mm", re.IGNORECASE
)


def _s(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _tidy(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _compact_value(value: str) -> str:
    return re.sub(r"\s+", "", value).replace("µ", "u")


# ---------------------------------------------------------------- 分类
def derive_category(name: Any, model: Any, footprint: Any, hint: Any = "") -> str:
    """判定类别：委托 classify.py，与库存 / 扫码入库用同一套规则。"""
    return classify_component(name, model, footprint, hint)


# ---------------------------------------------------------------- 值提取
def _value_for(category: str, text: str, model: str, footprint: str) -> str:
    up = text.upper()
    if category == "C":
        cap = _CAP_RE.search(text)
        volt = _VOLT_RE.search(text)
        parts = []
        if cap:
            parts.append(_compact_value(cap.group(1)))
        if volt:
            parts.append(_compact_value(volt.group(1)))
        return " ".join(parts) or _s(model) or text
    if category == "R":
        res = _RES_RE.search(text)
        return _compact_value(res.group(1)) if res else (_s(model) or text)
    if category == "L":
        if any(k in text for k in ("自恢复", "保险丝", "熔断")) or "FUSE" in up:
            volt = _VOLT_RE.search(text)
            curr = _CURR_RE.search(text)
            parts = []
            if volt:
                parts.append(_compact_value(volt.group(1)))
            if curr:
                parts.append(_compact_value(curr.group(1)))
            return " ".join(parts) or _s(model) or text
        ind = _IND_RE.search(text)
        return _compact_value(ind.group(1)) if ind else (_s(model) or text)
    if category == "D":
        if "灯" in text or "LED" in up:
            return "LED"
        return "二极管"
    if category == "Connect":
        if "按键" in text or "轻触" in text or "开关" in text:
            return "按键"
        pitch_m = _PITCH_RE.search(text) or _PITCH_RE.search(_s(footprint))
        pins_m = _PINS_RE.search(text) or _PINS_RE.search(_s(model))
        pitch = pitch_m.group(1) if pitch_m else ""
        pins = _compact_value(pins_m.group(1)).upper() if pins_m else ""
        parts = []
        if "FPC" in up or "FPC" in _s(model).upper():
            parts.append("FPC")
        if pitch:
            parts.append(f"间距{pitch}mm")
        if pins:
            parts.append(pins)
        return " ".join(parts) or _s(model) or text
    # U 及其它：用型号/名称
    return _s(model) or text


def derive_name(name: Any, model: Any, category: str) -> str:
    n, m = _s(name), _s(model)
    if category in ("R", "C", "L"):
        text = n or m
        if category == "C":
            cap = _CAP_RE.search(text)
            if cap:
                return _compact_value(cap.group(1))
        elif category == "R":
            res = _RES_RE.search(text)
            if res:
                return _compact_value(res.group(1))
        else:
            if any(k in text for k in ("自恢复", "保险丝", "熔断")):
                return _s(model) or text
            ind = _IND_RE.search(text)
            if ind:
                return _compact_value(ind.group(1))
    return m or n


# ---------------------------------------------------------------- 封装
def derive_footprint(name: Any, model: Any, footprint: Any, category: str) -> Optional[str]:
    fp = _s(footprint)
    text = _tidy(_s(name) + " " + _s(model))
    up = text.upper()

    if not fp or fp == "-":
        if "天线" in text:
            return "ANT"
        return None

    # 纯数字贴片封装 -> 类别前缀
    if re.fullmatch(r"\d{3,4}", fp):
        if category == "L" and any(k in text for k in ("自恢复", "保险丝", "熔断")):
            return "F" + fp
        return category + fp if category in ("C", "R", "L", "D", "U") else fp

    # FPC 排线座
    if "FPC" in up or "FFC" in up:
        pitch_m = _PITCH_RE.search(text) or _PITCH_RE.search(fp)
        pins_m = _PINS_RE.search(text) or _PINS_RE.search(_s(model))
        parts = ["FPC"]
        if pitch_m:
            parts.append(pitch_m.group(1) + "mm")
        if pins_m:
            parts.append(_compact_value(pins_m.group(1)).upper())
        return "-".join(parts)

    # 排针 / 排母
    if category == "Connect" and any(k in text for k in ("排针", "方针", "排母", "排数", "P数")):
        pitch_m = _PITCH_RE.search(text) or _PITCH_RE.search(fp)
        pins_m = _PINS_RE.search(text) or _PINS_RE.search(_s(model))
        parts = ["CONN-TH"]
        if pins_m:
            parts.append(_compact_value(pins_m.group(1)).upper())
        if pitch_m:
            parts.append("P" + pitch_m.group(1))
        return "-".join(parts)

    # 按键 / 开关
    if any(k in text for k in ("按键", "开关", "轻触", "跷板")):
        size = re.search(r"(\d+(?:\.\d+)?\s*[xX*]\s*\d+(?:\.\d+)?)", text)
        prefix = "SW-SMD" if "贴" in text or "SMD" in fp.upper() else "SW-TH"
        return prefix + ("_" + _compact_value(size.group(1)) if size else "")

    # 直插 LED
    if category == "D" and ("灯" in text or "LED" in up):
        dia = re.search(r"(\d+(?:\.\d+)?)\s*mm", text)
        return ("LED-TH-" + dia.group(1) + "mm") if dia else "LED-TH"

    # SMD 异形（模组等）
    m = re.search(r"SMD\s*[,，]\s*([\d.]+x[\d.]+)\s*mm", text, re.IGNORECASE)
    if m:
        return "SMD-" + _compact_value(m.group(1))

    # 去掉括号备注，如 SMA(DO-214AC) -> SMA
    cleaned = re.sub(r"[（(].*?[）)]", "", fp).strip()
    return cleaned or fp


# ---------------------------------------------------------------- 主入口
def normalize_component(item: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize one component row in place and return it."""
    name = item.get("comment")
    model = item.get("value")
    footprint = item.get("footprint")

    category = derive_category(name, model, footprint, item.get("notes"))
    item["category"] = category
    # 名称/型号不明显时（如料号 TCC1206X5R107M6R3HT），用备注里的商品描述
    # 提取容值/阻值等，得到「100uF」「100uF 6.3V」这种可检索的写法
    desc = _tidy(_s(name) + " " + _s(item.get("notes")))
    item["value"] = _value_for(category, desc, _s(model), _s(footprint))
    item["comment"] = derive_name(desc, model, category)
    clock = crystal_name(desc, model, footprint) if category == "U" else ""
    if clock:
        item["comment"] = clock
        if not _s(model) or re.fullmatch(r"\d+(?:\.\d+)?\s*pF", _s(model), re.I):
            item["value"] = clock.removeprefix("晶振 ") if " " in clock else _s(name)
    item["footprint"] = derive_footprint(name, model, footprint, category)

    # 原商品名称较长时保留到备注，避免信息丢失
    original = _s(name)
    if original and original != item["comment"] and original != item["value"]:
        notes = _s(item.get("notes"))
        if original not in notes:
            item["notes"] = (notes + "；" + original).strip("；") if notes else original
    return item


def is_lcsc_header(header_row: list) -> bool:
    """Detect LCSC order export by its distinctive column names."""
    cells = [_norm(h) for h in header_row if h is not None]
    return any(
        "商品编号" in c or "厂家型号" in c or "订购数量" in c or "商品名称" in c
        for c in cells
    )


def _norm(value: Any) -> str:
    return _s(value).lower().replace(" ", "")
