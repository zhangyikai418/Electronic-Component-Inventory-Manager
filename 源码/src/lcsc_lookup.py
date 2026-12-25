"""Look up LCSC part numbers (Cxxxxx) for brand / package / description.

Uses the public LCSC international product page, which exposes structured
JSON-LD plus an embedded product record. Results are cached to a local JSON
file so repeated scans are instant and work offline afterwards.
"""
from __future__ import annotations

from threading import Lock
import json

_cache_lock = Lock()
import re
import urllib.request
from pathlib import Path
from typing import Any, Dict

_CACHE_NAME = "lcsc_cache.json"
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def _cache_path() -> Path:
    data_dir = Path(__file__).resolve().parent.parent / "data"
    data_dir.mkdir(exist_ok=True)
    return data_dir / _CACHE_NAME


def _load_cache() -> Dict[str, Any]:
    try:
        return json.loads(_cache_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cache(cache: Dict[str, Any]) -> None:
    try:
        tmp = _cache_path().with_suffix(".tmp")
        tmp.write_text(
            json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        tmp.replace(_cache_path())
    except Exception:
        pass


def _parse(html: str, part: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {"supplier_part": part}

    # 1) JSON-LD: name / sku / mpn / brand / description
    m = re.search(
        r'<script type="application/ld\+json">(\{.*?\})</script>', html, re.S
    )
    if m:
        try:
            ld = json.loads(m.group(1))
            info["name_en"] = ld.get("name") or ""
            info["value"] = ld.get("mpn") or ""
            brand = ld.get("brand") or {}
            info["manufacturer"] = brand.get("name", "") if isinstance(brand, dict) else str(brand)
            info["description"] = ld.get("description") or ""
        except Exception:
            pass

    # 2) 内嵌产品记录：品牌英文名 / 封装 / 中文名 / 目录
    for key, field in (
        ("brandNameEn", "manufacturer"),
        ("encapStandard", "footprint"),
        ("productNameEn", "name_en"),
        ("productIntroEn", "description"),
        ("catalogName", "category_en"),
    ):
        mm = re.search(r'"%s":"([^"]*)"' % key, html)
        if mm and mm.group(1):
            info[field] = mm.group(1)

    return info


def lookup(part: str, use_cache: bool = True) -> Dict[str, Any]:
    """查询立创料号信息。返回 dict；失败时返回带 error 的 dict，不抛异常。"""
    part = (part or "").strip()
    if not part.upper().startswith("C") or not part[1:].isdigit():
        return {"supplier_part": part, "error": "非立创料号格式（应为 C 开头+数字）"}

    cache = _load_cache()
    key = part.upper()
    if use_cache and key in cache and not cache[key].get("error"):
        return cache[key]

    url = f"https://www.lcsc.com/product-detail/{key}.html"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=5) as resp:
            html = resp.read().decode("utf-8", "ignore")
        info = _parse(html, key)
        if not info.get("manufacturer") and not info.get("name_en"):
            info["error"] = "页面未解析到物料信息"
        if not info.get("error"):
            with _cache_lock:
                cache = _load_cache()
                cache[key] = info
                _save_cache(cache)
        return info
    except Exception as exc:  # noqa: BLE001
        return {"supplier_part": key, "error": f"查询失败：{exc}"}


def apply_to_component(component: Dict[str, Any], info: Dict[str, Any]) -> Dict[str, Any]:
    """把查询结果填入物料行，只填补当前为空的字段，不覆盖已有值。"""
    if not info or info.get("error"):
        return component
    mapping = {
        "manufacturer": "manufacturer",
        "footprint": "footprint",
        "value": "value",
    }
    for src, dst in mapping.items():
        val = info.get(src)
        if val and not component.get(dst):
            component[dst] = val
    # 备注补描述/名称，便于检索
    desc = info.get("description") or info.get("name_en")
    if desc:
        old = component.get("notes") or ""
        if desc not in old:
            component["notes"] = (old + " | " if old else "") + str(desc)[:200]
    return component
