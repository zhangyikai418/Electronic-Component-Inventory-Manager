"""SQLite data layer for the component inventory manager.

三种 BOM 的管理方式：
  - inventory  库存：导入的“数量”直接设定为当前库存（用于初始化/盘点）
  - purchase   入库：库存 += 导入数量（新买）
  - solder     出库：库存 -= 导入数量（焊接使用）
"""
from __future__ import annotations

import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from classify import CATEGORIES, classify_component


def app_base_dir() -> Path:
    """Return the folder that should hold data files (works in dev and PyInstaller)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


DATA_DIR = app_base_dir() / "data"
DB_PATH = DATA_DIR / "components.db"

# Canonical field names used across the app (字段已按需求精简).
FIELDS = [
    "no",
    "comment",
    "value",
    "footprint",
    "manufacturer",
    "supplier_part",
    "stock_qty",
    "category",
    "location",
    "notes",
]

# 界面/导出的优先排列规则：Comment > 封装 > Value > 库存数量 > 供应商料号 > 存放位置 > 备注
DISPLAY_FIELDS = [
    "comment",
    "footprint",
    "value",
    "stock_qty",
    "supplier_part",
    "location",
    "notes",
]

FIELD_LABELS = {
    "no": "No.",
    "comment": "名称",
    "value": "值/型号",
    "footprint": "封装",
    "manufacturer": "制造商",
    "supplier_part": "供应商料号",
    "stock_qty": "库存数量",
    "category": "类别",
    "location": "存放位置",
    "notes": "备注",
}

# 导出用的精简 BOM 表头（兼容英文常见列名）
EXPORT_HEADERS = {
    "no": "No.",
    "comment": "Comment",
    "value": "Value",
    "footprint": "Footprint",
    "manufacturer": "Manufacturer",
    "supplier_part": "Supplier Part",
    "stock_qty": "Quantity",
    "category": "Category",
    "location": "Location",
    "notes": "Notes",
}

# 分类规则见 classify.py：库存、Excel 导入、扫码入库共用同一份实现



IMPORT_KINDS = {
    "inventory": "库存",
    "purchase": "入库",
    "solder": "出库",
}

RESULT_LABELS = {
    "added": "新增",
    "updated": "更新",
    "missing": "缺料新增",
    "shortage": "库存不足",
    "unchanged": "无变化",
}

CREATE_COMPONENTS = """
CREATE TABLE IF NOT EXISTS components (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    no TEXT,
    comment TEXT,
    value TEXT,
    footprint TEXT,
    manufacturer TEXT,
    supplier_part TEXT,
    stock_qty INTEGER DEFAULT 0,
    category TEXT,
    location TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

CREATE_BATCHES = """
CREATE TABLE IF NOT EXISTS import_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    source_file TEXT,
    sets INTEGER DEFAULT 1,
    row_count INTEGER DEFAULT 0,
    added INTEGER DEFAULT 0,
    updated INTEGER DEFAULT 0,
    shortage INTEGER DEFAULT 0,
    total_delta INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
)
"""

CREATE_ITEMS = """
CREATE TABLE IF NOT EXISTS import_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    no TEXT,
    comment TEXT,
    value TEXT,
    footprint TEXT,
    unit_qty INTEGER DEFAULT 0,
    sets INTEGER DEFAULT 1,
    qty INTEGER DEFAULT 0,
    delta INTEGER DEFAULT 0,
    result TEXT,
    component_id INTEGER,
    created_at TEXT NOT NULL
)
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _migrate_legacy(conn: sqlite3.Connection) -> None:
    """Upgrade an old-schema database in place, keeping compatible columns."""
    cols = [row["name"] for row in conn.execute("PRAGMA table_info(components)")]
    legacy = {"bom_qty", "designator", "mpn", "supplier", "unit_price"}
    if cols and legacy.intersection(cols):
        keep = [f for f in FIELDS if f in cols]
        conn.execute("ALTER TABLE components RENAME TO components_old")
        conn.execute(CREATE_COMPONENTS)
        col_sql = ",".join(keep)
        if col_sql:
            conn.execute(
                f"INSERT INTO components ({col_sql}, created_at, updated_at) "
                f"SELECT {col_sql}, "
                f"COALESCE(created_at, datetime('now')), COALESCE(updated_at, datetime('now')) "
                f"FROM components_old"
            )
        conn.execute("DROP TABLE components_old")
    # 旧版记录表补充“套数”列
    for table in ("import_batches", "import_items"):
        tcols = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]
        if tcols and "sets" not in tcols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN sets INTEGER DEFAULT 1")
    icols = [row["name"] for row in conn.execute("PRAGMA table_info(import_items)")]
    if icols and "unit_qty" not in icols:
        conn.execute("ALTER TABLE import_items ADD COLUMN unit_qty INTEGER DEFAULT 0")


def init_db() -> None:
    with connect() as conn:
        _migrate_legacy(conn)
        conn.execute(CREATE_COMPONENTS)
        conn.execute(CREATE_BATCHES)
        conn.execute(CREATE_ITEMS)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_components_supplier_part ON components(supplier_part)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_components_comment ON components(comment)"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sp_lower ON components(LOWER(COALESCE(supplier_part,'')))")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_comment_lower ON components(LOWER(COALESCE(comment,'')))")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_batch ON import_items(batch_id)")


def _clean(data: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key in FIELDS:
        val = data.get(key)
        if isinstance(val, str):
            val = val.strip()
            if val == "":
                val = None
        out[key] = val
    try:
        out["stock_qty"] = int(out["stock_qty"]) if out["stock_qty"] not in (None, "") else 0
    except (TypeError, ValueError):
        out["stock_qty"] = 0
    return out


def list_components(
    keyword: str = "",
    category: str = "",
    low_stock_threshold: Optional[int] = None,
    sort_column: str = "id",
    sort_order: str = "ASC",
) -> List[Dict[str, Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if keyword:
        like = f"%{keyword}%"
        searchable = ["no", "comment", "value", "footprint", "manufacturer",
                      "supplier_part", "category", "location", "notes"]
        clauses.append("(" + " OR ".join(f"COALESCE({c},'') LIKE ?" for c in searchable) + ")")
        params.extend([like] * len(searchable))
    if category:
        clauses.append("category = ?")
        params.append(category)
    if low_stock_threshold is not None:
        clauses.append("COALESCE(stock_qty,0) < ?")
        params.append(low_stock_threshold)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    allowed_sort = set(FIELDS + ["id", "created_at", "updated_at"])
    if sort_column not in allowed_sort:
        sort_column = "id"
    order = "DESC" if str(sort_order).upper() == "DESC" else "ASC"
    sql = f"SELECT * FROM components{where} ORDER BY {sort_column} {order}"
    with connect() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def get_component(component_id: int) -> Optional[Dict[str, Any]]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM components WHERE id = ?", (component_id,)).fetchone()
    return dict(row) if row else None


def _insert_component(conn: sqlite3.Connection, data: Dict[str, Any]) -> int:
    clean = _clean(data)
    if not clean.get("category"):
        clean["category"] = classify_component(
            clean.get("comment"), clean.get("value"),
            clean.get("footprint"), clean.get("notes")
        )
    now = _now()
    cols = FIELDS + ["created_at", "updated_at"]
    vals = [clean[f] for f in FIELDS] + [now, now]
    placeholders = ",".join("?" for _ in cols)
    cur = conn.execute(
        f"INSERT INTO components ({','.join(cols)}) VALUES ({placeholders})", vals
    )
    return int(cur.lastrowid)


def _update_component(conn: sqlite3.Connection, component_id: int, data: Dict[str, Any]) -> bool:
    clean = _clean(data)
    assignments = ",".join(f"{f}=?" for f in FIELDS)
    vals = [clean[f] for f in FIELDS] + [_now(), component_id]
    cur = conn.execute(f"UPDATE components SET {assignments}, updated_at=? WHERE id=?", vals)
    return cur.rowcount > 0


def add_component(data: Dict[str, Any]) -> int:
    with connect() as conn:
        return _insert_component(conn, data)


def update_component(component_id: int, data: Dict[str, Any]) -> bool:
    with connect() as conn:
        return _update_component(conn, component_id, data)


def update_field(component_id: int, field: str, value: Any) -> bool:
    """Update a single column (used by in-table cell editing)."""
    if field not in FIELDS:
        raise ValueError(f"未知字段：{field}")
    clean = _clean({field: value})
    with connect() as conn:
        cur = conn.execute(
            f"UPDATE components SET {field}=?, updated_at=? WHERE id=?",
            (clean[field], _now(), component_id),
        )
        return cur.rowcount > 0


def update_cells(changes):
    """Validate and commit the entire paste in one transaction."""
    with connect() as conn:
        for row_id, field, value in changes:
            if field not in FIELDS:
                raise ValueError("未知字段")
            if field == "stock_qty":
                value = int(value or 0)
            cur = conn.execute(f"UPDATE components SET {field}=?, updated_at=? WHERE id=?",
                               (_clean({field: value})[field], _now(), row_id))
            if cur.rowcount != 1:
                raise ValueError("库存行已变化，请刷新后重试")


def crystal_repairs():
    """Only recover rows where the load capacitance replaced the name."""
    import re
    from classify import crystal_name
    changes = []
    for row in list_components():
        name = crystal_name(row["notes"], row["footprint"])
        if not name.startswith("晶振 ") or row["category"] not in ("C", "U", None, ""):
            continue
        if not re.fullmatch(r"\d+(?:\.\d+)?\s*pF", row["comment"] or "", re.I):
            continue
        changes.append((row["id"], "comment", name))
        if re.fullmatch(r"\d+(?:\.\d+)?\s*pF", row["value"] or "", re.I):
            changes.append((row["id"], "value", name.split()[1]))
        changes.append((row["id"], "category", "U"))
    return changes


def auto_classify(overwrite: bool = False) -> int:
    """Assign R/L/C/D/Connect/U categories; return the number of changed rows."""
    changed = 0
    for row in list_components():
        if not overwrite and (row.get("category") or "").strip():
            continue
        cat = classify_component(
            row.get("comment"), row.get("value"),
            row.get("footprint"), row.get("notes")
        )
        if cat != (row.get("category") or ""):
            update_field(int(row["id"]), "category", cat)
            changed += 1
    return changed


def set_stock(component_id: int, qty: int) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE components SET stock_qty=?, updated_at=? WHERE id=?",
            (int(qty), _now(), component_id),
        )


def delete_components(ids: Iterable[int]) -> int:
    ids = list(ids)
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    with connect() as conn:
        cur = conn.execute(f"DELETE FROM components WHERE id IN ({placeholders})", ids)
        return cur.rowcount


EMPTY_INFO_FIELDS = ("comment", "value", "footprint", "manufacturer", "supplier_part")


def empty_component_ids() -> List[int]:
    """IDs of rows that carry no real material info (only No./qty placeholders)."""
    clauses = " AND ".join(f"COALESCE({f},'')=''" for f in EMPTY_INFO_FIELDS)
    with connect() as conn:
        return [int(r[0]) for r in conn.execute(
            f"SELECT id FROM components WHERE {clauses}"
        ).fetchall()]


def clean_empty_components() -> int:
    """Delete placeholder rows that have no name/value/footprint/part/brand. Return count."""
    ids = empty_component_ids()
    return delete_components(ids) if ids else 0


def stats(low_stock_threshold: int = 5) -> Dict[str, int]:
    with connect() as conn:
        total_kinds = conn.execute("SELECT COUNT(*) FROM components").fetchone()[0]
        total_stock = conn.execute(
            "SELECT COALESCE(SUM(stock_qty),0) FROM components"
        ).fetchone()[0]
        low = conn.execute(
            "SELECT COUNT(*) FROM components WHERE COALESCE(stock_qty,0) < ?",
            (low_stock_threshold,),
        ).fetchone()[0]
        categories = conn.execute(
            "SELECT COUNT(DISTINCT category) FROM components "
            "WHERE category IS NOT NULL AND category<>''"
        ).fetchone()[0]
        batches = conn.execute("SELECT COUNT(*) FROM import_batches").fetchone()[0]
    return {
        "total_kinds": int(total_kinds),
        "total_stock": int(total_stock),
        "low_stock": int(low),
        "categories": int(categories),
        "batches": int(batches),
    }


def distinct_values(column: str) -> List[str]:
    if column not in FIELDS:
        return []
    with connect() as conn:
        rows = conn.execute(
            f"SELECT DISTINCT {column} AS v FROM components "
            f"WHERE {column} IS NOT NULL AND {column}<>'' ORDER BY {column}"
        ).fetchall()
    return [str(row["v"]) for row in rows]


def find_match(data: Dict[str, Any], exclude_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Match by supplier part first, then by comment+value+footprint."""
    clean = _clean(data)
    sp = (clean.get("supplier_part") or "").strip().lower()
    with connect() as conn:
        if sp:
            row = conn.execute(
                "SELECT * FROM components WHERE LOWER(COALESCE(supplier_part,''))=? "
                "ORDER BY id LIMIT 1",
                (sp,),
            ).fetchone()
            if row and (exclude_id is None or row["id"] != exclude_id):
                return dict(row)
        comment = (clean.get("comment") or "").strip().lower()
        value = (clean.get("value") or "").strip().lower()
        footprint = (clean.get("footprint") or "").strip().lower()
        if comment:
            rows = conn.execute(
                "SELECT * FROM components WHERE LOWER(COALESCE(comment,''))=? "
                "AND LOWER(COALESCE(value,''))=? AND LOWER(COALESCE(footprint,''))=? "
                "ORDER BY id LIMIT 1",
                (comment, value, footprint),
            ).fetchall()
            for row in rows:
                if sp and row["supplier_part"] and row["supplier_part"].strip().lower() != sp:
                    continue
                if exclude_id is None or row["id"] != exclude_id:
                    return dict(row)
    return None


def _merge_row(existing: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Fill empty fields of the existing record with imported values."""
    merged = dict(existing)
    for field in FIELDS:
        if field == "stock_qty":
            continue
        val = incoming.get(field)
        cur = existing.get(field)
        if val in (None, ""):
            continue
        if cur in (None, ""):
            merged[field] = val
    return merged


def plan_import(kind: str, rows: List[Dict[str, Any]], sets: int = 1) -> List[Dict[str, Any]]:
    """Calculate stock changes for an import without writing to the DB."""
    if kind not in IMPORT_KINDS:
        raise ValueError("未知的 BOM 类型")
    sets = max(1, int(sets or 1))
    details: List[Dict[str, Any]] = []
    seen: Dict[str, int] = {}
    for row in rows:
        clean = _clean(row)
        if not clean.get("category"):
            # 必须带上 notes：立创订单的类别信息（Ceramic Capacitor）只在备注里
            clean["category"] = classify_component(
                clean.get("comment"), clean.get("value"),
                clean.get("footprint"), clean.get("notes")
            )
        unit_qty = int(clean.get("stock_qty") or 0)
        qty = unit_qty * sets
        existing = find_match(clean)
        key = (clean.get("supplier_part") or "").lower()
        if not key:
            key = "|".join([
                (clean.get("comment") or "").lower(),
                (clean.get("value") or "").lower(),
                (clean.get("footprint") or "").lower(),
            ])

        if existing is not None:
            key = ("id", existing["id"])
        elif not any((clean.get("supplier_part"), clean.get("comment"), clean.get("value"))):
            key = ("anonymous", len(details))
        if existing is not None or key in seen:
            current = int((existing or {}).get("stock_qty") or 0)
            # 同一批次内重复物料，后续行基于前面行的预计库存计算
            if key in seen:
                current = seen[key]
            if kind == "inventory":
                delta = qty - current
            elif kind == "purchase":
                delta = qty
            else:
                delta = -qty
            new_qty = current + delta
            if kind == "solder" and current < qty:
                result = "shortage"
            elif kind == "inventory" and delta == 0:
                result = "unchanged"
            else:
                result = "updated"
            record = dict(existing or clean)
        else:
            current = 0
            if kind == "solder":
                new_qty = -qty
                delta = -qty
                result = "missing"
            else:
                new_qty = qty
                delta = qty
                result = "added"
            record = clean

        seen[key] = new_qty
        details.append({
            "batch_key": key,
            "row": clean,
            "existing": existing,
            "record": record,
            "current": current,
            "unit_qty": unit_qty,
            "sets": sets,
            "qty": qty,
            "delta": delta,
            "new_qty": new_qty,
            "result": result,
        })
    return details


def apply_import(
    kind: str, rows: List[Dict[str, Any]], source_file: str = "", sets: int = 1
) -> Dict[str, Any]:
    """Apply an import batch: update stock and write an audit trail."""
    details = plan_import(kind, rows, sets)
    sets = max(1, int(sets or 1))
    added = updated = shortage = 0
    total_delta = 0
    now = _now()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO import_batches "
            "(kind, source_file, sets, row_count, created_at) VALUES (?,?,?,?,?)",
            (kind, source_file, sets, len(rows), now),
        )
        batch_id = int(cur.lastrowid)
        inserted = {}
        for d in details:
            result = d["result"]
            new_qty = d["new_qty"]
            existing = d["existing"]
            if existing is None and d["batch_key"] in inserted:
                existing = inserted[d["batch_key"]]
            if existing is not None:
                merged = _merge_row(existing, d["row"])
                merged["stock_qty"] = new_qty
                _update_component(conn, existing["id"], merged)
                component_id = int(existing["id"])
                inserted[d["batch_key"]] = merged
            else:
                data = dict(d["row"])
                data["stock_qty"] = new_qty
                component_id = _insert_component(conn, data)
                inserted[d["batch_key"]] = dict(data, id=component_id)
            if result == "added":
                added += 1
            elif result == "shortage":
                shortage += 1
                updated += 1
            elif result != "unchanged":
                updated += 1
            total_delta += d["delta"]
            conn.execute(
                "INSERT INTO import_items "
                "(batch_id, no, comment, value, footprint, unit_qty, sets, qty, delta, result, component_id, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (batch_id, d["row"].get("no"), d["row"].get("comment"),
                 d["row"].get("value"), d["row"].get("footprint"),
                 d["unit_qty"], sets, d["qty"], d["delta"], result, component_id, now),
            )
        conn.execute(
            "UPDATE import_batches SET added=?, updated=?, shortage=?, total_delta=? WHERE id=?",
            (added, updated, shortage, total_delta, batch_id),
        )
    return {
        "batch_id": batch_id, "kind": kind, "rows": len(rows), "sets": sets,
        "added": added, "updated": updated, "shortage": shortage,
        "total_delta": total_delta,
    }


def list_batches(kind: str = "") -> List[Dict[str, Any]]:
    if kind:
        with connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM import_batches WHERE kind=? ORDER BY id DESC", (kind,)
            ).fetchall()]
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM import_batches ORDER BY id DESC"
        ).fetchall()]


def list_batch_items(batch_id: int) -> List[Dict[str, Any]]:
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM import_items WHERE batch_id=? ORDER BY id", (batch_id,)
        ).fetchall()]


def backup_db(dest: Path) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with connect() as src:
        dst = sqlite3.connect(str(dest))
        src.backup(dst)
        dst.close()


def restore_db(src: Path) -> None:
    if not src.exists():
        raise FileNotFoundError(src)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(src), str(DB_PATH))


def database_path() -> Path:
    return DB_PATH
