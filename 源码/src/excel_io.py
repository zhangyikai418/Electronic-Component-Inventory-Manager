"""Excel import/export with flexible header detection.

导入数量统一映射到 stock_qty 字段，再按 BOM 类型决定库存的增/减/设定。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from model import DISPLAY_FIELDS, EXPORT_HEADERS, FIELD_LABELS, FIELDS
from normalize import is_lcsc_header, normalize_component

# 导出列顺序：优先用户指定的排列规则，其余字段随后
EXPORT_FIELDS = DISPLAY_FIELDS + [f for f in FIELDS if f not in DISPLAY_FIELDS]

ALIASES: Dict[str, List[str]] = {
    "no": ["no.", "no", "序号", "编号"],
    "stock_qty": [
        "quantity", "qty", "数量", "用量", "bom用量", "bom qty", "bom quantity",
        "stock", "stock qty", "库存", "库存数量", "现货数量", "入库数量", "出库数量",
        # 立创商城订单详情（优先“订购数量”，避免“发货数量”列重复映射覆盖）
        "订购数量", "订购数量修改后", "订购数量(修改后)", "订购数量（修改后）",
        "购买数量", "采购数量", "订购数",
    ],
    "comment": [
        "comment", "名称", "品名", "元件名称", "描述", "型号", "物料名称",
        # 立创商城订单详情：商品名称即描述/名称
        "商品名称", "产品名称", "物料描述",
    ],
    "value": [
        "value", "值", "参数", "规格", "数值", "属性值",
        # 立创商城订单详情：厂家型号即具体型号
        "厂家型号", "制造商型号", "原厂型号", "产品型号", "型号规格",
    ],
    "footprint": ["footprint", "封装", "封装形式", "pcb封装", "封装规格", "商品封装"],
    "manufacturer": ["manufacturer", "制造商", "厂家", "品牌", "生产商", "生产厂家"],
    "supplier_part": [
        "supplier part", "supplier part number", "供应商料号", "商城料号",
        "立创料号", "供应商编号", "商品编号", "物料编号",
    ],
    "category": ["category", "类别", "分类", "品类"],
    "location": ["location", "存放位置", "位置", "库位"],
    "notes": ["notes", "note", "备注", "说明"],
}


def _norm_header(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip().lower().replace("\n", " ").replace("_", " ")
    # 去掉括号内容里的空白与全/半角差异，让“订购数量（修改后）”与别名一致
    text = text.replace("（", "(").replace("）", ")")
    return re.sub(r"\s+", " ", text)


def _compact(value: str) -> str:
    """Normalized header with all spaces removed (for alias matching)."""
    return value.replace(" ", "")


def detect_mapping(header_row: List[Any]) -> Dict[int, str]:
    """Map column index -> canonical field name."""
    mapping: Dict[int, str] = {}
    for idx, raw in enumerate(header_row):
        name = _norm_header(raw)
        if not name:
            continue
        compact = _compact(name)
        for field, aliases in ALIASES.items():
            if any(compact == _compact(_norm_header(a)) for a in aliases):
                mapping[idx] = field
                break
    return mapping


_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _clean_qty(value: Any) -> Any:
    """Turn '100个' / '1,200' / 100.0 into an int; leave other text untouched."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    match = _NUM_RE.search(text)
    if match:
        try:
            return int(float(match.group(0)))
        except ValueError:
            return None
    return None


HEADER_SCAN_ROWS = 60  # 立创商城订单的表头在第 18 行，需扩大扫描范围


def _iter_sheets(path: Path) -> Iterator[Tuple[str, List[List[Any]]]]:
    """Yield (sheet_name, rows) for each sheet, supporting both xlsx/xlsm and xls."""
    suffix = path.suffix.lower()
    if suffix == ".xls":
        try:
            import xlrd
        except ImportError as exc:
            raise ValueError(
                "读取 .xls 需要 xlrd 组件，当前程序缺少该依赖，请联系维护者重新打包。"
            ) from exc
        book = xlrd.open_workbook(str(path))
        try:
            for ws in book.sheets():
                rows = [
                    [ws.cell_value(r, c) for c in range(ws.ncols)]
                    for r in range(ws.nrows)
                ]
                yield ws.name, rows
        finally:
            book.release_resources()
        return
    if suffix not in (".xlsx", ".xlsm", ".xltx", ".xltm"):
        raise ValueError("仅支持 .xls / .xlsx / .xlsm 格式的 Excel 文件。")
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = [
                list(row)
                for row in ws.iter_rows(
                    min_row=1, max_row=min(ws.max_row or 1, 5000), values_only=True
                )
            ]
            yield ws.title, rows
    finally:
        wb.close()


def read_excel(path: str | Path) -> Tuple[List[Dict[str, Any]], Dict[int, str], str]:
    """Read the best usable sheet; return (rows, mapping, sheet_name).

    Supports modern .xlsx/.xlsm and legacy .xls (e.g. LCSC order exports).
    The header row is auto-detected within the first HEADER_SCAN_ROWS rows.
    """
    path = Path(path)
    best_rows: List[List[Any]] = []
    best_sheet_name = ""
    best_header_idx = -1
    best_mapping: Dict[int, str] = {}

    for sheet_name, rows in _iter_sheets(path):
        for i, row in enumerate(rows[:HEADER_SCAN_ROWS]):
            mapping = detect_mapping(list(row))
            score = len(mapping)
            # 必须识别到“名称”或“数量”，避免误判说明文字行为表头
            if "comment" in mapping.values() or "stock_qty" in mapping.values():
                score += 3
            if score > len(best_mapping) + (3 if _is_strong(best_mapping) else 0):
                best_rows = rows
                best_sheet_name = sheet_name
                best_header_idx = i
                best_mapping = mapping
        if (
            "comment" in best_mapping.values()
            and "stock_qty" in best_mapping.values()
        ):
            break

    if not best_rows or not best_mapping or not _is_strong(best_mapping):
        raise ValueError(
            "未在文件中识别到有效的 BOM 表头，请检查表格是否包含“名称/Comment”或“数量/Quantity”列。"
        )

    # 判断一行是否含有真实物料信息（排除只有 No./数量 的预置空白编号行）
    info_fields = ("comment", "value", "footprint", "supplier_part", "manufacturer")

    def _has_material(item: Dict[str, Any]) -> bool:
        return any(
            item.get(f) not in (None, "") for f in info_fields
        )

    # 立创商城订单：规范化分类/封装/名称/值型号，风格与手工库存一致
    lcsc = is_lcsc_header(best_rows[best_header_idx])

    result: List[Dict[str, Any]] = []
    for row in best_rows[best_header_idx + 1:]:
        values = list(row)
        if all(v is None or str(v).strip() == "" for v in values):
            continue
        item: Dict[str, Any] = {field: None for field in FIELDS}
        for idx, field in best_mapping.items():
            if idx < len(values):
                val = values[idx]
                if isinstance(val, str):
                    val = val.strip()
                    if val == "":
                        val = None
                if field == "stock_qty":
                    val = _clean_qty(val)
                item[field] = val
        # 跳过既无名称/型号/封装/料号/品牌的占位空行
        if not _has_material(item):
            continue
        if lcsc:
            normalize_component(item)
        result.append(item)
    return result, best_mapping, best_sheet_name


def _is_strong(mapping: Dict[int, str]) -> bool:
    fields = set(mapping.values())
    return "comment" in fields or "stock_qty" in fields


def _excel_value(item: Dict[str, Any], field: str) -> Any:
    val = item.get(field)
    return "" if val is None else val


def _write_table(
    path: Path, headers: List[str], columns: List[str], rows: List[Dict[str, Any]]
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    header_fill = PatternFill("solid", fgColor="DCE6F1")
    header_font = Font(bold=True, color="1F3864")
    for col, title in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for r, item in enumerate(rows, 2):
        for c, field in enumerate(columns, 1):
            ws.cell(row=r, column=c, value=_excel_value(item, field))
    for c, title in enumerate(headers, 1):
        max_len = len(str(title))
        for r in range(2, min(len(rows) + 2, 102)):
            v = ws.cell(row=r, column=c).value
            if v is not None:
                max_len = max(max_len, min(len(str(v)), 40))
        ws.column_dimensions[get_column_letter(c)].width = max(10, min(max_len + 3, 42))
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(1, len(rows) + 1)}"
    wb.save(path)


def export_excel(path: str | Path, rows: List[Dict[str, Any]], mode: str = "inventory") -> None:
    """Export inventory rows with English BOM headers or Chinese labels."""
    path = Path(path)
    if mode == "full":
        headers = [FIELD_LABELS[f] for f in EXPORT_FIELDS]
    else:
        headers = [EXPORT_HEADERS[f] for f in EXPORT_FIELDS]
    _write_table(path, headers, EXPORT_FIELDS, rows)


def export_batches(path: str | Path, batches: List[Dict[str, Any]]) -> None:
    from model import IMPORT_KINDS
    rows = []
    for b in batches:
        item = dict(b)
        item["kind_name"] = IMPORT_KINDS.get(b.get("kind"), b.get("kind", ""))
        rows.append(item)
    headers = ["批次", "类型", "来源文件", "套数", "行数", "新增", "更新", "缺料/不足", "库存变动", "时间"]
    columns = ["id", "kind_name", "source_file", "sets", "row_count", "added", "updated",
               "shortage", "total_delta", "created_at"]
    _write_table(path, headers, columns, rows)


def export_items(path: str | Path, items: List[Dict[str, Any]]) -> None:
    from model import RESULT_LABELS
    rows = []
    for it in items:
        item = dict(it)
        item["result_name"] = RESULT_LABELS.get(it.get("result"), it.get("result", ""))
        rows.append(item)
    headers = ["批次", "名称", "值/型号", "封装", "单套数量", "套数", "总数量", "库存变动", "结果", "时间"]
    columns = ["batch_id", "comment", "value", "footprint", "unit_qty", "sets", "qty",
               "delta", "result_name", "created_at"]
    _write_table(path, headers, columns, rows)
