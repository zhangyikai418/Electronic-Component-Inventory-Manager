"""Parse LCSC (立创商城) material-label QR codes.

Typical payload scanned from a component reel/bag label::

    {on:SO26030650621,pc:C6067470,pm:E1G,qty:50,mc:,cc:1,pdi:201930339,hp:null}

The fields we care about:
    on  - order number
    pc  - LCSC part number (商品编号) -> supplier_part
    pm  - manufacturer part number / model (厂家型号) -> value
    qty - quantity -> stock_qty
    mc  - manufacturer / brand (品牌) -> manufacturer (may be empty)
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional

_FIELD_RE = re.compile(r"[\"']?([A-Za-z_]+)[\"']?\s*:\s*([^,}\]]*)")
_QTY_RE = re.compile(r"-?\d+(?:\.\d+)?")


def parse_scan(text: str) -> Dict[str, Any]:
    """Parse a scanned QR payload into a component dict.

    Returns a dict with keys: supplier_part, value, manufacturer, stock_qty,
    order_no, raw. Raises ValueError on unrecognised input.
    """
    if text is None:
        raise ValueError("扫码内容为空")
    raw = str(text).strip()
    if not raw:
        raise ValueError("扫码内容为空")

    # 支持 {on:..,pc:..,qty:..} 以及 JSON 形式 {"pc":"C123","qty":50}
    cleaned = raw.strip("{}[] \t\r\n")
    fields: Dict[str, str] = {}
    for key, value in _FIELD_RE.findall(cleaned):
        v = value.strip().strip('"').strip("'")
        fields[key.lower()] = v

    part = (
        fields.get("pc")
        or fields.get("part")
        or fields.get("supplier_part")
        or fields.get("scu")
        or ""
    )
    model = (
        fields.get("pm")
        or fields.get("model")
        or fields.get("mpn")
        or ""
    )
    brand = fields.get("mc") or fields.get("manufacturer") or ""
    order = fields.get("on") or fields.get("order") or ""

    qty_raw = fields.get("qty") or fields.get("quantity") or "0"
    if not re.fullmatch(r"[0-9]{1,15}(?:[.]0+)?", qty_raw):
        raise ValueError("扫码数量须为非负整数，请核对标签。")
    qty = int(qty_raw.split(".")[0])

    if not part and not model:
        raise ValueError(
            "未识别到料号（pc）或型号（pm）。\n扫码内容：" + raw[:200]
        )

    return {
        "supplier_part": part or None,
        "value": model or None,
        "manufacturer": brand or None,
        "stock_qty": qty,
        "order_no": order or None,
        "raw": raw,
    }


def to_component(data: Dict[str, Any], enrich: bool = True) -> Dict[str, Any]:
    """Convert parsed scan data to a component row compatible with model.plan_import.

    若开启 enrich，会根据立创料号联网补全品牌/封装/描述（带本地缓存，
    查询失败不影响主流程）。订单号只留作内部参考，不写进备注。
    """
    component = {
        "no": None,
        "comment": data.get("value") or data.get("supplier_part"),
        "value": data.get("value") or None,
        "footprint": None,
        "manufacturer": data.get("manufacturer") or None,
        "supplier_part": data.get("supplier_part") or None,
        "stock_qty": data.get("stock_qty") or 0,
        "category": None,
        "location": None,
        "notes": None,
    }
    if enrich and component.get("supplier_part"):
        try:
            import lcsc_lookup
            info = lcsc_lookup.lookup(component["supplier_part"])
            if info and not info.get("error"):
                lcsc_lookup.apply_to_component(component, info)
                component["_lcsc_info"] = info
        except Exception:
            pass
    # 与 Excel 导入保持同一套字段风格（名称→100uF、封装→C1206 等），
    # 否则扫码入库会留下“料号当名称、1206 当封装”的原始数据
    try:
        from normalize import normalize_component
        normalize_component(component)
    except Exception:
        pass
    return component
