"""PySide6 user interface for the component inventory manager."""
from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot, QSettings, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QKeySequence,
    QShortcut,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QTableView,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

import excel_io
import model
import scan_io

# 表格显示列：在“供应商料号”与“存放位置”之间插入“分类”
TABLE_COLUMNS = [
    f for f in model.DISPLAY_FIELDS[:model.DISPLAY_FIELDS.index("supplier_part") + 1]
] + ["category"] + [
    f for f in model.DISPLAY_FIELDS[model.DISPLAY_FIELDS.index("supplier_part") + 1:]
]

# 编辑对话框字段顺序：No. 放最后，库存数量显示为“数量”
DIALOG_FIELDS = [f for f in model.FIELDS if f != "no"] + ["no"]
DIALOG_LABELS = dict(model.FIELD_LABELS)
DIALOG_LABELS["stock_qty"] = "数量"
# 表格表头同样显示“数量”（导出仍使用 Quantity，保证可再次导入）
TABLE_LABELS = dict(model.FIELD_LABELS)
TABLE_LABELS["stock_qty"] = "数量"


class SortableItem(QStandardItem):
    """Table item that sorts numbers numerically and text alphabetically."""

    def __lt__(self, other):
        a, b = self.text().strip(), other.text().strip() if isinstance(other, QStandardItem) else ""
        def key(value, item):
            uid = item.data(Qt.UserRole) or 0
            try:
                return (0, float(value), uid)
            except ValueError:
                return (1, value.casefold(), uid)
        return key(a, self) < key(b, other)


def _item(value, row_id=None, color=None) -> QStandardItem:
    item = SortableItem("" if value is None else str(value))
    if row_id is not None:
        item.setData(int(row_id), Qt.UserRole)
        item.setEditable(True)
    if color is not None:
        item.setForeground(color)
    return item


def _sort_categories(cats: list[str]) -> list[str]:
    order = {c: i for i, c in enumerate(model.CATEGORIES)}
    return sorted(cats, key=lambda c: (order.get(c, len(order)), c))


def _readonly(value) -> QStandardItem:
    item = QStandardItem("" if value is None else str(value))
    item.setEditable(False)
    return item


def _editable(value) -> QStandardItem:
    item = QStandardItem("" if value is None else str(value))
    item.setEditable(True)
    return item


class ComponentDialog(QDialog):
    def __init__(self, parent=None, data: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("元器件信息")
        self.setMinimumWidth(460)
        data = data or {}
        self.editors: dict[str, QWidget] = {}

        form = QFormLayout()
        for field in DIALOG_FIELDS:
            label = QLabel(DIALOG_LABELS[field])
            if field == "stock_qty":
                editor = QSpinBox()
                editor.setRange(-10_000_000, 10_000_000)
                editor.setValue(int(data.get(field) or 0))
            elif field == "category":
                editor = QComboBox()
                editor.setEditable(True)
                editor.addItem("")
                for cat in model.CATEGORIES:
                    editor.addItem(cat)
                idx = editor.findText(str(data.get(field) or ""))
                if idx >= 0:
                    editor.setCurrentIndex(idx)
                else:
                    editor.setEditText(str(data.get(field) or ""))
            elif field == "notes":
                editor = QLineEdit(str(data.get(field) or ""))
                editor.setPlaceholderText("可选备注")
            else:
                editor = QLineEdit(str(data.get(field) or ""))
            self.editors[field] = editor
            form.addRow(label, editor)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def get_data(self) -> dict:
        out = {}
        for field, editor in self.editors.items():
            if isinstance(editor, QSpinBox):
                out[field] = editor.value()
            elif isinstance(editor, QComboBox):
                out[field] = editor.currentText().strip()
            else:
                out[field] = editor.text()
        return out


class ImportDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("导入 BOM")
        self.resize(1050, 640)
        self.rows: list[dict] = []
        self.mapping: dict[int, str] = {}
        self.file_path = ""
        self.details: list[dict] = []

        self.file_label = QLabel("尚未选择文件")
        choose_btn = QPushButton("选择 Excel 文件…")
        choose_btn.clicked.connect(self.choose_file)

        self.map_label = QLabel("列映射：—")
        self.map_label.setWordWrap(True)

        self.radio_inventory = QRadioButton(model.IMPORT_KINDS["inventory"])
        self.radio_purchase = QRadioButton(model.IMPORT_KINDS["purchase"])
        self.radio_solder = QRadioButton(model.IMPORT_KINDS["solder"])
        self.radio_purchase.setChecked(True)
        kind_group = QButtonGroup(self)
        for i, r in enumerate((self.radio_inventory, self.radio_purchase, self.radio_solder)):
            kind_group.addButton(r, i)
            r.toggled.connect(self.refresh_preview)
        kind_box = QGroupBox("类型（决定库存如何变化）")
        kl = QVBoxLayout(kind_box)
        kl.addWidget(self.radio_inventory)
        kl.addWidget(self.radio_purchase)
        kl.addWidget(self.radio_solder)

        self.sets_spin = QSpinBox()
        self.sets_spin.setRange(1, 10000)
        self.sets_spin.setValue(1)
        self.sets_spin.valueChanged.connect(self.refresh_preview)
        sets_box = QGroupBox("套数")
        sl = QHBoxLayout(sets_box)
        sl.addWidget(QLabel("本次导入套数："))
        sl.addWidget(self.sets_spin)
        sl.addWidget(QLabel("（实际数量 = 表中数量 × 套数）"))
        sl.addStretch()

        self.preview = QTableView()
        self.preview_model = QStandardItemModel()
        self.preview.setModel(self.preview_model)
        self.preview.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.preview.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.preview.verticalHeader().setVisible(False)

        self.summary_label = QLabel("预览：—")
        self.summary_label.setWordWrap(True)

        self.import_btn = QPushButton("确认导入")
        self.import_btn.setObjectName("primaryButton")
        self.import_btn.setEnabled(False)
        self.import_btn.clicked.connect(self.do_import)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.reject)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        btn_layout.addWidget(self.import_btn)
        btn_layout.addWidget(close_btn)

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(choose_btn)
        top.addWidget(self.file_label, 1)
        layout.addLayout(top)
        layout.addWidget(self.map_label)
        controls = QHBoxLayout()
        controls.addWidget(kind_box, 2)
        controls.addWidget(sets_box, 1)
        layout.addLayout(controls)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.summary_label)
        layout.addLayout(btn_layout)

    def current_kind(self) -> str:
        if self.radio_inventory.isChecked():
            return "inventory"
        if self.radio_solder.isChecked():
            return "solder"
        return "purchase"

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Excel 文件", "",
            "Excel 文件 (*.xlsx *.xlsm *.xls);;所有文件 (*)"
        )
        if not path:
            return
        try:
            rows, mapping, sheet = excel_io.read_excel(path)
        except Exception as exc:
            QMessageBox.critical(self, "读取失败", f"无法读取文件：\n{exc}")
            return
        self.rows = rows
        self.mapping = mapping
        self.file_path = path
        self.file_label.setText(f"{Path(path).name}  [{sheet}]  共 {len(rows)} 行")
        map_text = "，".join(
            f"{model.FIELD_LABELS[field]}←第{idx + 1}列" for idx, field in sorted(mapping.items())
        )
        self.map_label.setText("识别到的列映射：" + map_text)
        self.import_btn.setEnabled(True)
        self.refresh_preview()

    def refresh_preview(self, *_args):
        self.preview_model.clear()
        if not self.rows:
            self.summary_label.setText("预览：—")
            return
        headers = ["名称", "值/型号", "封装", "分类", "单套数量", "套数", "总数量",
                   "当前库存", "变动", "变动后", "结果"]
        self.preview_model.setHorizontalHeaderLabels(headers)
        self.details = model.plan_import(
            self.current_kind(), self.rows, self.sets_spin.value()
        )
        for d in self.details[:200]:
            row = d["row"]
            cells = [
                row.get("comment"), row.get("value"), row.get("footprint"),
                row.get("category"), d["unit_qty"], d["sets"], d["qty"],
                d["current"], f"{d['delta']:+d}", d["new_qty"],
                model.RESULT_LABELS[d["result"]],
            ]
            self.preview_model.appendRow([_readonly(v) for v in cells])
        if len(self._pending) == 1:
            self.preview.resizeColumnsToContents()
        self.preview.scrollToBottom()
        added = sum(1 for d in self.details if d["result"] == "added")
        shortage = sum(1 for d in self.details if d["result"] in ("shortage", "missing"))
        total_delta = sum(d["delta"] for d in self.details)
        self.summary_label.setText(
            f"预览：共 {len(self.details)} 行，新增 {added} 条，"
            f"缺料/不足 {shortage} 条，库存总变动 {total_delta:+d}。"
            + ("（仅显示前 200 行）" if len(self.details) > 200 else "")
        )

    def do_import(self):
        if not self.rows:
            return
        kind = self.current_kind()
        sets = self.sets_spin.value()
        if "stock_qty" not in self.mapping.values():
            reply = QMessageBox.question(
                self, "未识别到数量列",
                "表格里没有识别到“数量/Quantity”列，导入的数量都会是 0。\n仍要继续吗？",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
        if kind == "solder":
            shortage = sum(1 for d in self.details if d["result"] in ("shortage", "missing"))
            if shortage:
                reply = QMessageBox.question(
                    self, "库存不足提醒",
                    f"有 {shortage} 条物料库存不足或不存在，导入后会出现负库存（表示缺料）。\n仍要继续吗？",
                    QMessageBox.Yes | QMessageBox.No,
                )
                if reply != QMessageBox.Yes:
                    return
        result = model.apply_import(kind, self.rows, self.file_path, sets)
        QMessageBox.information(
            self, "导入完成",
            f"新增 {result['added']} 条，更新 {result['updated']} 条，"
            f"缺料/不足 {result['shortage']} 条。\n库存总变动：{result['total_delta']:+d}",
        )
        if self.parent():
            self.parent().load_data()
        self.accept()


class ExportDialog(QDialog):
    def __init__(self, parent=None, row_count: int = 0):
        super().__init__(parent)
        self.setWindowTitle("导出 Excel")
        self.resize(460, 240)
        self.radio_inventory = QRadioButton("库存 BOM（英文表头，可再导入）")
        self.radio_full = QRadioButton("库存 BOM（中文字段标签）")
        self.radio_inventory.setChecked(True)
        box = QGroupBox("导出格式")
        v = QVBoxLayout(box)
        v.addWidget(self.radio_inventory)
        v.addWidget(self.radio_full)
        self.chk_current = QCheckBox("仅导出当前筛选结果")
        self.chk_current.setChecked(True)
        self.chk_current.setEnabled(row_count > 0)
        label = QLabel(f"当前表格共 {row_count} 行（取消勾选则导出全部）")
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(box)
        layout.addWidget(self.chk_current)
        layout.addWidget(label)
        layout.addWidget(buttons)

    def options(self):
        return ("full" if self.radio_full.isChecked() else "inventory",
                self.chk_current.isChecked())


class _LookupSignals(QObject):
    ready = Signal(object, object)


_lookup_pool = QThreadPool()
_lookup_pool.setMaxThreadCount(3)


class _Lookup(QRunnable):
    def __init__(self, entry):
        super().__init__()
        self.entry = entry
        self.signals = _LookupSignals()

    def run(self):
        if self.entry.get("loading"):
            result = scan_io.to_component(self.entry["parsed"], enrich=True)
            self.signals.ready.emit(self.entry, result)


class ScanDialog(QDialog):
    """扫码入库：扫码枪扫描物料标签二维码（或粘贴内容），解析料号与数量并入库。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("扫码入库")
        self.resize(1120, 620)
        self._pending: list[dict] = []
        self._committing = False


        tip = QLabel(
            "用扫码枪扫描立创商城物料标签二维码，或直接粘贴二维码内容后按回车。\n"
            "识别格式：{on:订单号,pc:料号,pm:型号,qty:数量,mc:品牌}"
        )
        tip.setWordWrap(True)

        self.scan_edit = QLineEdit()
        self.scan_edit.setPlaceholderText("扫码 / 粘贴二维码内容，按回车解析…")
        self.scan_edit.returnPressed.connect(self.parse_current)
        self.parse_btn = QPushButton("解析")
        self.parse_btn.clicked.connect(self.parse_current)
        self.camera_btn = QPushButton("摄像头扫码")
        self.camera_btn.setObjectName("primaryButton")
        self.camera_btn.clicked.connect(self.open_camera)
        scan_row = QHBoxLayout()
        scan_row.addWidget(self.scan_edit, 1)
        scan_row.addWidget(self.parse_btn)
        scan_row.addWidget(self.camera_btn)

        self.info = QLabel("解析结果：—")
        self.info.setWordWrap(True)

        self.preview = QTableView()
        self.preview_model = QStandardItemModel()
        self.preview.setModel(self.preview_model)
        # 双击可编辑物料参数；匹配状态列只读
        self.preview.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
        )
        self.preview.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.preview.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.preview.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.preview.customContextMenuRequested.connect(self._preview_menu)
        self.preview.verticalHeader().setVisible(False)
        # Delete 键删除选中行
        QShortcut(QKeySequence.Delete, self.preview, self.delete_selected)
        QShortcut(QKeySequence("Backspace"), self.preview, self.delete_selected)
        self.SCAN_COLUMNS = ["料号", "型号", "品牌", "封装", "数量", "匹配状态"]
        self.preview_model.setHorizontalHeaderLabels(self.SCAN_COLUMNS)
        self.preview_model.itemChanged.connect(self._on_preview_edited)
        self.preview.selectionModel().selectionChanged.connect(
            lambda *_: self.delete_btn.setEnabled(bool(self._selected_rows()))
        )
        self._editing = False

        self.kind_combo = QComboBox()
        for key in ("purchase", "inventory", "solder"):
            self.kind_combo.addItem(model.IMPORT_KINDS[key], key)
        self.kind_combo.setCurrentIndex(0)
        kind_row = QHBoxLayout()
        kind_row.addWidget(QLabel("入库方式："))
        kind_row.addWidget(self.kind_combo)
        kind_row.addStretch()

        self.delete_btn = QPushButton("删除选中行")
        self.delete_btn.setEnabled(False)
        self.delete_btn.clicked.connect(self.delete_selected)
        self.clear_btn = QPushButton("清空列表")
        self.clear_btn.clicked.connect(self.clear_list)
        self.ok_btn = QPushButton("确认入库")
        self.ok_btn.setObjectName("primaryButton")
        self.ok_btn.setEnabled(False)
        self.ok_btn.clicked.connect(self.do_import)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.reject)
        btn_row = QHBoxLayout()
        btn_row.addWidget(self.delete_btn)
        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch()
        btn_row.addWidget(self.ok_btn)
        btn_row.addWidget(close_btn)

        # 左侧：扫码列表；右侧：内嵌摄像头（同窗口可同时操作列表）
        from camera_scan import CameraWidget
        self.camera_widget = CameraWidget(self)
        self.camera_widget.qr_decoded.connect(self.on_camera_decoded)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(tip)
        left_layout.addLayout(scan_row)
        left_layout.addWidget(self.info)
        left_layout.addWidget(self.preview, 1)
        left_layout.addLayout(kind_row)
        left_layout.addLayout(btn_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(left)
        splitter.addWidget(self.camera_widget)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)

        layout = QVBoxLayout(self)
        layout.addWidget(splitter)

    def open_camera(self):
        """切换到摄像头面板并自动打开上次来源，不再弹出遮挡窗口。"""
        self.camera_widget.start_selected() if self.camera_widget.source_combo.count() else None

    def on_camera_decoded(self, text: str):
        """Fill the decoded QR payload and parse it into the list."""
        if self._committing or self.scan_edit.text():
            return
        self.scan_edit.setText(text)
        self.parse_current(from_camera=True)

    def parse_current(self, from_camera: bool = False):
        text = self.scan_edit.text().strip()
        if not text:
            return
        try:
            parsed = scan_io.parse_scan(text)
        except ValueError as exc:
            if from_camera:
                self.info.setText(str(exc))
                self.scan_edit.clear()
                return
            QMessageBox.warning(self, "解析失败", str(exc))
            return
        part_no = parsed.get("supplier_part")
        qty = parsed.get("stock_qty")
        # 去重：只要列表里已有相同「料号+数量」就不再重复添加（不依赖时间窗，
        # 避免联网查询耗时导致 3 秒窗口过期后重复入库）。放在联网查询之前，
        # 重复扫码也不触发无谓的网络请求。
        if any(
            (p["component"].get("supplier_part") or p["component"].get("value"), p["component"].get("stock_qty"))
            == (part_no or parsed.get("value"), qty)
            for p in self._pending
        ):
            self.info.setText(
                f"已跳过重复：料号 {part_no or '—'}，"
                f"数量 {qty} 已在列表中（如需修改请双击单元格）。"
            )
            self.scan_edit.clear()
            return
        component = scan_io.to_component(parsed, enrich=False)

        existing = model.find_match(component)
        status = (
            f"已存在库存 {existing.get('stock_qty', 0)}（将更新）"
            if existing else "新物料（将新增）"
        )
        entry = dict(component=component, status=status, parsed=parsed, loading=bool(part_no), edited=set())
        self._pending.append(entry)
        if part_no:
            job = _Lookup(entry)
            job.signals.ready.connect(self._enriched, Qt.QueuedConnection)
            _lookup_pool.start(job)
            status += " · 补全中"
        lcsc = component.get("_lcsc_info") or {}
        self._editing = True
        self.preview_model.appendRow([
            _editable(component.get("supplier_part")),
            _editable(component.get("value")),
            _editable(component.get("manufacturer")),
            _editable(component.get("footprint")),
            _editable(component.get("stock_qty")),
            _readonly(status),  # 匹配状态只读
        ])
        self._editing = False
        extra = f"，已补全 {lcsc.get('manufacturer')}/{lcsc.get('footprint')}" if lcsc else ""
        self.info.setText(
            f"已解析：料号 {component.get('supplier_part') or '—'}，"
            f"型号 {component.get('value') or '—'}，"
            f"数量 {component.get('stock_qty')}，{status}{extra}。"
        )
        self.scan_edit.clear()
        self.preview.resizeColumnsToContents()
        self.ok_btn.setEnabled(True)
        if not from_camera:
            self.scan_edit.setFocus()

    @Slot(object, object)
    def _enriched(self, entry, data):
        row = next((i for i, p in enumerate(self._pending) if p is entry), None)
        if row is None or not entry["loading"]:
            return
        if self.preview.state() == QAbstractItemView.EditingState:
            QTimer.singleShot(150, self, lambda: self._enriched(entry, data))
            return
        entry["loading"] = False
        comp = entry["component"]
        if data.get("_lcsc_info"):
            for key in entry["edited"]:
                data[key] = comp[key]
            comp.update(data)
        self._editing = True
        try:
            for col, key in enumerate(("supplier_part", "value", "manufacturer", "footprint", "stock_qty")):
                self.preview_model.item(row, col).setText(str(comp[key] if comp[key] is not None else ""))
            self._match_status(row, "" if data.get("_lcsc_info") else " · 未补全")
        finally:
            self._editing = False

    def _match_status(self, row, suffix=""):
        entry = self._pending[row]
        found = model.find_match(entry["component"])
        status = f"已存在库存 {found['stock_qty']}（将更新）" if found else "新物料（将新增）"
        entry["status"] = status
        self.preview_model.item(row, 5).setText(status + suffix)

    def _on_preview_edited(self, item):
        """把表格里手动修改的料号/型号/品牌/封装/数量写回待入库数据。"""
        if self._editing:
            return
        row, col = item.row(), item.column()
        if row < 0 or row >= len(self._pending) or col >= 5:
            return
        key = ("supplier_part", "value", "manufacturer", "footprint", "stock_qty")[col]
        value = item.text().strip()
        if key == "stock_qty":
            try:
                value = int(value)
                if value < 0:
                    raise ValueError
            except ValueError:
                self._editing = True
                item.setText(str(self._pending[row]["component"][key]))
                self._editing = False
                self.info.setText("数量须为非负整数，已恢复原值。")
                return
        entry = self._pending[row]
        entry["edited"].add(key)
        if key == "supplier_part":
            entry["loading"] = False
        entry["component"][key] = value
        # 数量变化后重新计算匹配状态
        if key in ("supplier_part", "stock_qty", "value", "footprint"):
            comp = self._pending[row]["component"]
            existing = model.find_match(comp)
            status = (
                f"已存在库存 {existing.get('stock_qty', 0)}（将更新）"
                if existing else "新物料（将新增）"
            )
            self._pending[row]["status"] = status
            self._editing = True
            self.preview_model.setItem(row, 5, _readonly(status))
            self._editing = False

    def _selected_rows(self) -> list[int]:
        idxs = self.preview.selectionModel().selectedRows()
        return sorted({i.row() for i in idxs}, reverse=True)

    def _sync_actions(self):
        has_rows = self.preview_model.rowCount() > 0
        self.delete_btn.setEnabled(bool(self._selected_rows()))
        self.ok_btn.setEnabled(has_rows)
        if not has_rows:
            self.info.setText("解析结果：—")

    def delete_selected(self):
        """删除列表中选中的行（支持多行），并同步待入库数据。"""
        rows = self._selected_rows()
        if not rows:
            return
        self._editing = True
        for row in rows:
            if 0 <= row < len(self._pending):
                self._pending.pop(row)["loading"] = False
            self.preview_model.removeRow(row)
        self._editing = False
        self.info.setText(f"已删除 {len(rows)} 行，剩余 {len(self._pending)} 行待入库。")
        self._sync_actions()

    def _preview_menu(self, pos):
        rows = self._selected_rows()
        menu = QMenu(self)
        act_del = menu.addAction(f"删除选中行（{len(rows)}）" if rows else "删除选中行")
        act_del.setEnabled(bool(rows))
        act_clear = menu.addAction("清空全部")
        act_clear.setEnabled(self.preview_model.rowCount() > 0)
        chosen = menu.exec(self.preview.viewport().mapToGlobal(pos))
        if chosen == act_del:
            self.delete_selected()
        elif chosen == act_clear:
            self.clear_list()

    def clear_list(self):
        for entry in self._pending:
            entry["loading"] = False
        self._pending.clear()

        self.preview_model.clear()
        self.preview_model.setHorizontalHeaderLabels(self.SCAN_COLUMNS)
        self.info.setText("解析结果：—")
        self.ok_btn.setEnabled(False)
        self.delete_btn.setEnabled(False)

    def do_import(self):
        if not self._pending:
            return
        if any(not p["component"].get("stock_qty") for p in self._pending):
            if QMessageBox.question(self, "数量为零", "部分标签数量为 0，盘点可能清空库存。确认继续？",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        self._committing = True
        try:
            if any(p["loading"] for p in self._pending) and QMessageBox.question(
                self, "资料补全中", "部分物料仍在查询，是否直接使用当前资料入库？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            ) != QMessageBox.Yes:
                return
            self._commit_scan()
        finally:
            self._committing = False

    def _commit_scan(self):
        kind = self.kind_combo.currentData() or "purchase"
        rows = [dict(p["component"]) for p in self._pending]
        details = model.plan_import(kind, rows, sets=1)
        if kind == "solder":
            shortage = sum(1 for d in details if d["result"] in ("shortage", "missing"))
            if shortage and QMessageBox.question(
                self, "库存不足提醒",
                f"有 {shortage} 条物料库存不足或不存在，导入后会出现负库存。\n仍要继续吗？",
                QMessageBox.Yes | QMessageBox.No,
            ) != QMessageBox.Yes:
                return
        result = model.apply_import(
            kind, rows, source_file="扫码入库", sets=1
        )
        QMessageBox.information(
            self, "扫码入库完成",
            f"共处理 {len(rows)} 条：新增 {result['added']}，更新 {result['updated']}，"
            f"缺料/不足 {result['shortage']}。\n库存总变动：{result['total_delta']:+d}",
        )
        self.clear_list()
        if self.parent() and hasattr(self.parent(), "load_data"):
            self.parent().load_data()

    def done(self, result):
        self.camera_widget.stop()
        self.clear_list()
        super().done(result)

    def closeEvent(self, event):
        if hasattr(self, "camera_widget"):
            self.camera_widget.stop()
        super().closeEvent(event)


class RecordsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("出入库记录（三种类型导入历史）")
        self.resize(1000, 620)

        self.kind_combo = QComboBox()
        self.kind_combo.addItem("全部类型", "")
        for key, label in model.IMPORT_KINDS.items():
            self.kind_combo.addItem(label, key)
        self.kind_combo.currentIndexChanged.connect(self.load_batches)

        self.batch_table = QTableView()
        self.batch_model = QStandardItemModel()
        self.batch_table.setModel(self.batch_model)
        self.batch_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.batch_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.batch_table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.batch_table.clicked.connect(self.load_items)

        self.item_table = QTableView()
        self.item_model = QStandardItemModel()
        self.item_table.setModel(self.item_model)
        self.item_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.item_table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)

        export_batch_btn = QPushButton("导出批次汇总")
        export_batch_btn.clicked.connect(self.export_batches)
        export_item_btn = QPushButton("导出当前批次明细")
        export_item_btn.clicked.connect(self.export_items)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.reject)

        btn = QHBoxLayout()
        btn.addStretch()
        btn.addWidget(export_batch_btn)
        btn.addWidget(export_item_btn)
        btn.addWidget(close_btn)

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("类型筛选"))
        top.addWidget(self.kind_combo)
        top.addStretch()
        layout.addLayout(top)
        layout.addWidget(QLabel("导入批次"))
        layout.addWidget(self.batch_table, 1)
        layout.addWidget(QLabel("选中批次的明细"))
        layout.addWidget(self.item_table, 2)
        layout.addLayout(btn)
        self.load_batches()

    def load_batches(self, *_args):
        self.batches = model.list_batches(self.kind_combo.currentData() or "")
        self.batch_model.clear()
        self.batch_model.setHorizontalHeaderLabels(
            ["批次", "类型", "套数", "行数", "新增", "更新", "缺料/不足", "库存变动", "来源文件", "时间"]
        )
        for b in self.batches:
            self.batch_model.appendRow([
                _readonly(b["id"]), _readonly(model.IMPORT_KINDS.get(b["kind"], b["kind"])),
                _readonly(b.get("sets", 1)), _readonly(b["row_count"]), _readonly(b["added"]),
                _readonly(b["updated"]), _readonly(b["shortage"]),
                _readonly(f"{b['total_delta']:+d}"), _readonly(b["source_file"]),
                _readonly(b["created_at"]),
            ])
        self.batch_table.resizeColumnsToContents()
        if self.batches:
            self.batch_table.selectRow(0)
            self.load_items(self.batch_table.currentIndex())
        else:
            self.item_model.clear()

    def load_items(self, index):
        row = index.row()
        if not (0 <= row < len(self.batches)):
            return
        items = model.list_batch_items(self.batches[row]["id"])
        self.current_items = items
        self.item_model.clear()
        self.item_model.setHorizontalHeaderLabels(
            ["名称", "值/型号", "封装", "单套数量", "套数", "总数量", "库存变动", "结果", "时间"]
        )
        for it in items:
            self.item_model.appendRow([
                _readonly(it["comment"]), _readonly(it["value"]), _readonly(it["footprint"]),
                _readonly(it.get("unit_qty", it["qty"])), _readonly(it.get("sets", 1)),
                _readonly(it["qty"]), _readonly(f"{it['delta']:+d}"),
                _readonly(model.RESULT_LABELS.get(it["result"], it["result"])),
                _readonly(it["created_at"]),
            ])
        self.item_table.resizeColumnsToContents()

    def export_batches(self):
        if not self.batches:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出批次汇总", f"BOM导入记录_{datetime.now():%Y%m%d_%H%M}.xlsx", "Excel 文件 (*.xlsx)"
        )
        if path:
            excel_io.export_batches(path, self.batches)
            QMessageBox.information(self, "导出完成", path)

    def export_items(self):
        if not getattr(self, "current_items", None):
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出批次明细", f"BOM导入明细_{datetime.now():%Y%m%d_%H%M}.xlsx", "Excel 文件 (*.xlsx)"
        )
        if path:
            excel_io.export_items(path, self.current_items)
            QMessageBox.information(self, "导出完成", path)


class InventoryTable(QTableView):
    copyRequested = Signal()
    pasteRequested = Signal()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.Copy):
            self.copyRequested.emit()
        elif event.matches(QKeySequence.Paste):
            self.pasteRequested.emit()
        else:
            super().keyPressEvent(event)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("元器件库存管理系统 · 优化版 1.1")
        self.resize(1280, 760)
        self._loading = False
        self._current_rows: list[dict] = []
        model.init_db()
        self._build_ui()
        self._restore_geometry()
        self.load_data()

    def _build_ui(self):
        toolbar = QToolBar("主工具栏")
        toolbar.setFont(QFont("Microsoft YaHei", 10))
        self.addToolBar(toolbar)
        actions = [
            ("新增", self.add_item),
            ("编辑", self.edit_item),
            ("复制", self.copy_selection),
            ("删除", self.delete_items),
            ("导入 BOM", self.import_excel),
            ("导出 Excel", self.export_excel),
            ("扫码入库", self.scan_import),
            ("自动分类", self.auto_classify),
            ("清理空行", self.clean_empty),
            ("出入库记录", self.show_records),
            ("自适应列宽", self.fit_columns),
            ("备份数据库", self.backup),
            ("恢复数据库", self.restore),
            ("刷新", self.load_data),
        ]
        for text, slot in actions:
            act = QAction(text, self)
            act.triggered.connect(slot)
            toolbar.addAction(act)

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        filter_layout = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索名称/封装/值/料号/类别/位置…")
        # 输入防抖：停止输入 300ms 后才查询，避免每敲一个字就重建表格
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self.load_data)
        self.search_edit.textChanged.connect(lambda _t: self._search_timer.start())
        self.category_combo = QComboBox()
        self.category_combo.addItem("全部分类", "")
        self.category_combo.currentIndexChanged.connect(self.load_data)
        self.low_check = QCheckBox("只看低库存")
        self.low_check.stateChanged.connect(self.load_data)
        self.low_spin = QSpinBox()
        self.low_spin.setRange(0, 100000)
        self.low_spin.setValue(5)
        self.low_spin.valueChanged.connect(self.load_data)
        filter_layout.addWidget(QLabel("关键词"))
        filter_layout.addWidget(self.search_edit, 2)
        filter_layout.addWidget(QLabel("分类"))
        filter_layout.addWidget(self.category_combo)
        filter_layout.addWidget(self.low_check)
        filter_layout.addWidget(QLabel("<"))
        filter_layout.addWidget(self.low_spin)
        layout.addLayout(filter_layout)

        self.table = InventoryTable()
        self.table_model = QStandardItemModel()
        self.table.setModel(self.table_model)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(30)
        # 单元格级选择：单击只选中一个格子，便于复制/编辑
        self.table.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
        )
        self.table.setSortingEnabled(True)
        # 列宽可拖拽（Interactive），行高同样可拖拽
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setStretchLastSection(False)
        header.setSectionsMovable(False)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        self.table_model.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.table, 1)

        self.table.copyRequested.connect(self.copy_selection)
        self.table.pasteRequested.connect(self.paste_selection)

        self.status = QStatusBar()
        self.setStatusBar(self.status)
        self.stat_labels = {
            k: QLabel("") for k in ("total_kinds", "total_stock", "low_stock", "categories", "batches")
        }
        for label in self.stat_labels.values():
            self.status.addWidget(label)
            self.status.addWidget(QLabel("  |  "))

        self._restore_header_state()

    # ---------- 表格状态 ----------
    def _settings(self) -> QSettings:
        return QSettings("ComponentManager", "Inventory")

    def _restore_header_state(self):
        raw = self._settings().value("column_widths")
        self._saved_widths: list[int] = []
        if isinstance(raw, str) and raw.strip():
            try:
                self._saved_widths = [int(x) for x in raw.split(",") if x.strip()]
            except ValueError:
                self._saved_widths = []

    def _save_header_state(self):
        widths = [self.table.columnWidth(i) for i in range(len(TABLE_COLUMNS))]
        self._settings().setValue("column_widths", ",".join(str(w) for w in widths))

    def _restore_geometry(self):
        geo = self._settings().value("geometry")
        if geo:
            self.restoreGeometry(geo)

    def closeEvent(self, event):
        self._save_header_state()
        self._settings().setValue("geometry", self.saveGeometry())
        super().closeEvent(event)

    def fit_columns(self):
        self.table.resizeColumnsToContents()
        self._saved_widths = [self.table.columnWidth(i) for i in range(len(TABLE_COLUMNS))]

    def _apply_column_widths(self, widths: list[int]) -> None:
        if len(widths) != len(TABLE_COLUMNS):
            self.table.resizeColumnsToContents()
        else:
            for i, width in enumerate(widths):
                if width > 20:
                    self.table.setColumnWidth(i, width)

    # ---------- 数据加载 ----------
    def load_data(self, *_args):
        # 刷新前先记住用户拖好的列宽，刷新后原样恢复
        if self.table_model.columnCount() == len(TABLE_COLUMNS):
            widths = [self.table.columnWidth(i) for i in range(len(TABLE_COLUMNS))]
            if any(w > 20 for w in widths):
                self._saved_widths = widths

        self._loading = True
        try:
            current_cat = self.category_combo.currentData() or ""
            categories = _sort_categories(model.distinct_values("category"))
            if categories != [self.category_combo.itemData(i) for i in range(1, self.category_combo.count())]:
                self.category_combo.blockSignals(True)
                self.category_combo.clear()
                self.category_combo.addItem("全部分类", "")
                for c in categories:
                    self.category_combo.addItem(c, c)
                self.category_combo.setCurrentIndex(max(self.category_combo.findData(current_cat), 0))
                self.category_combo.blockSignals(False)

            threshold = self.low_spin.value()
            rows = model.list_components(
                keyword=self.search_edit.text().strip(),
                category=self.category_combo.currentData() or "",
                low_stock_threshold=threshold if self.low_check.isChecked() else None,
            )
            self._current_rows = rows
            header = self.table.horizontalHeader()
            column, order = header.sortIndicatorSection(), header.sortIndicatorOrder()
            self.table.setSortingEnabled(False)
            self.table_model.clear()
            self.table_model.setHorizontalHeaderLabels([TABLE_LABELS[f] for f in TABLE_COLUMNS])
            for row in rows:
                items = []
                for field in TABLE_COLUMNS:
                    color = None
                    if field == "stock_qty":
                        qty = row.get(field) or 0
                        if qty < 0:
                            color = QColor("#c62828")      # 负库存（缺料）红色
                        elif qty < threshold:
                            color = QColor("#e07b00")      # 低库存橙色
                    items.append(_item(row.get(field), row["id"], color))
                self.table_model.appendRow(items)
            header.setSortIndicator(column, order)
            self.table.setSortingEnabled(True)
            self.table_model.sort(column, order)
            self._apply_column_widths(self._saved_widths)
        finally:
            self._loading = False
        self._update_stats()

    def _update_stats(self):
        stats = model.stats(self.low_spin.value())
        self.stat_labels["total_kinds"].setText(f"种类 {stats['total_kinds']}")
        self.stat_labels["total_stock"].setText(f"库存总量 {stats['total_stock']}")
        self.stat_labels["low_stock"].setText(f"低库存 {stats['low_stock']}")
        self.stat_labels["categories"].setText(f"分类 {stats['categories']}")
        self.stat_labels["batches"].setText(f"BOM导入批次 {stats['batches']}")

    # ---------- 单元格编辑 ----------
    def _on_item_changed(self, item: QStandardItem):
        if self._loading:
            return
        component_id = item.data(Qt.UserRole)
        if component_id is None:
            return
        field = TABLE_COLUMNS[item.column()]
        text = item.text().strip()
        if field == "stock_qty":
            if text == "":
                value = 0
            else:
                try:
                    value = int(text)
                except ValueError:
                    QMessageBox.warning(self, "输入无效", "库存数量必须是整数。")
                    self.load_data()
                    return
        else:
            value = text
        try:
            model.update_field(int(component_id), field, value)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            self.load_data()
            return
        for row in self._current_rows:
            if row["id"] == int(component_id):
                row[field] = value
                break
        if field == "category":
            self._refresh_category_combo()
        self._update_stats()

    def _refresh_category_combo(self):
        current = self.category_combo.currentData() or ""
        cats = _sort_categories(model.distinct_values("category"))
        self.category_combo.blockSignals(True)
        self.category_combo.clear()
        self.category_combo.addItem("全部分类", "")
        for c in cats:
            self.category_combo.addItem(c, c)
        self.category_combo.setCurrentIndex(max(self.category_combo.findData(current), 0))
        self.category_combo.blockSignals(False)

    # ---------- 选择与复制 ----------
    def _selected_indexes(self):
        return self.table.selectionModel().selectedIndexes()

    def _selected_ids(self) -> list[int]:
        rows = sorted({i.row() for i in self._selected_indexes()})
        if not rows:
            idx = self.table.currentIndex()
            if idx.isValid():
                rows = [idx.row()]
        ids = []
        for r in rows:
            item = self.table_model.item(r, 0)
            if item is not None:
                cid = item.data(Qt.UserRole)
                if cid is not None:
                    ids.append(int(cid))
        return ids

    def copy_selection(self):
        indexes = self._selected_indexes()
        if not indexes:
            idx = self.table.currentIndex()
            if not idx.isValid():
                return
            indexes = [idx]
        rows = sorted({i.row() for i in indexes})
        cols = sorted({i.column() for i in indexes})
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter="\t", lineterminator="\r\n")
        selected = {(i.row(), i.column()) for i in indexes}
        for r in rows:
            writer.writerow([self.table_model.item(r, c).text() if (r, c) in selected else "" for c in cols])
        QApplication.clipboard().setText(output.getvalue().removesuffix("\r\n"))
        self.status.showMessage(f"已复制 {len(rows)} 行 × {len(cols)} 列", 2000)

    def paste_selection(self):
        index = self.table.currentIndex()
        text = QApplication.clipboard().text()
        if not index.isValid() or not text:
            return
        try:
            grid = list(csv.reader(io.StringIO(text, newline=""), delimiter="\t", strict=True))
        except csv.Error:
            QMessageBox.warning(self, "粘贴失败", "剪贴板表格格式不正确。")
            return
        if not grid or not grid[0]:
            return
        selected = self._selected_indexes() or [index]
        r, c = min(i.row() for i in selected), min(i.column() for i in selected)
        if len(self.table.selectionModel().selection()) > 1:
            r, c = index.row(), index.column()
        if len(grid) == len(grid[0]) == 1:
            targets = [(i.row(), i.column(), grid[0][0]) for i in selected]
        else:
            if len({len(line) for line in grid}) != 1:
                QMessageBox.warning(self, "粘贴失败", "每行列数必须一致。")
                return
            targets = [(r+y, c+x, v) for y, line in enumerate(grid) for x, v in enumerate(line)]
        changes = []
        for y, x, value in targets:
            item = self.table_model.item(y, x)
            if item is None or not item.isEditable():
                QMessageBox.warning(self, "粘贴失败", "超出可编辑范围，未写入任何数据。")
                return
            changes.append((item.data(Qt.UserRole), TABLE_COLUMNS[x], value.strip()))
        if len(changes) > 1 and QMessageBox.question(
            self, "批量粘贴", f"将覆盖 {len(changes)} 个单元格，空格会清空内容，数量空值按 0 处理。继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        try:
            model.update_cells(changes)
        except Exception as exc:
            QMessageBox.warning(self, "粘贴失败", f"未写入数据，请检查数量是否为整数。\n{exc}")
            return
        self.load_data()
        self.status.showMessage(f"已粘贴 {len(changes)} 个单元格", 2000)

    def _table_menu(self, pos):
        index = self.table.indexAt(pos)
        if index.isValid() and not self.table.selectionModel().isSelected(index):
            self.table.setCurrentIndex(index)
        menu = QMenu(self)
        menu.addAction("复制  Ctrl+C", self.copy_selection)
        menu.addAction("粘贴  Ctrl+V", self.paste_selection)
        menu.addAction("编辑该行…", self.edit_item)
        cat_menu = menu.addMenu("设为分类")
        for cat in model.CATEGORIES:
            cat_menu.addAction(cat, lambda checked=False, c=cat: self._set_category(c))
        menu.addSeparator()
        menu.addAction("删除选中行", self.delete_items)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _set_category(self, category: str):
        ids = self._selected_ids()
        if not ids:
            return
        for cid in ids:
            model.update_field(cid, "category", category)
        self.load_data()
        self.status.showMessage(f"已将 {len(ids)} 条设为分类 {category}", 2500)

    # ---------- 增删改 ----------
    def add_item(self):
        dlg = ComponentDialog(self)
        if dlg.exec() == QDialog.Accepted:
            model.add_component(dlg.get_data())
            self.load_data()

    def edit_item(self):
        ids = self._selected_ids()
        if len(ids) != 1:
            QMessageBox.information(self, "编辑", "请先选中一行。")
            return
        data = model.get_component(ids[0])
        if not data:
            return
        dlg = ComponentDialog(self, data)
        if dlg.exec() == QDialog.Accepted:
            model.update_component(ids[0], dlg.get_data())
            self.load_data()

    def delete_items(self):
        ids = self._selected_ids()
        if not ids:
            QMessageBox.information(self, "删除", "请先选中要删除的记录。")
            return
        if QMessageBox.question(
            self, "确认删除", f"确定删除选中的 {len(ids)} 条记录吗？",
            QMessageBox.Yes | QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        model.delete_components(ids)
        deleted = set(ids)
        for r in range(self.table_model.rowCount() - 1, -1, -1):
            if self.table_model.item(r, 0).data(Qt.UserRole) in deleted:
                self.table_model.removeRow(r)
        self._current_rows = [row for row in self._current_rows if row["id"] not in deleted]
        active = self.category_combo.currentData()
        self._refresh_category_combo()
        if active and self.category_combo.currentData() != active:
            self.load_data()
        else:
            self._update_stats()

    # ---------- 分类 ----------
    def auto_classify(self):
        box = QMessageBox(self)
        box.setWindowTitle("自动分类")
        box.setText("按 R / L / C / D / Connect / U 规则自动分类。")
        box.setInformativeText(
            "R=电阻，L=电感/磁珠/保险丝，C=电容，D=二极管，Connect=连接器，U=其他。\n"
            "“全部重新分类”会覆盖已手动修改的类别。"
        )
        repairs = model.crystal_repairs()
        count = sum(field == "comment" for _, field, _ in repairs)
        btn_clock = box.addButton(f"仅修复晶振（{count} 条）", QMessageBox.ActionRole)
        btn_clock.setEnabled(bool(count))
        btn_all = box.addButton("全部重新分类", QMessageBox.AcceptRole)
        btn_empty = box.addButton("仅填充空类别", QMessageBox.ActionRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_clock:
            names = "、".join(value for _, field, value in repairs if field == "comment")
            if QMessageBox.question(self, "确认修复", f"将修复 {count} 条记录的名称、误写为电容的值及分类（U）。数量不变。\n{names}",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                model.update_cells(repairs)
                self.load_data()
            return
        if clicked not in (btn_all, btn_empty):
            return
        changed = model.auto_classify(overwrite=(clicked is btn_all))
        self.load_data()
        QMessageBox.information(self, "分类完成", f"已更新 {changed} 条记录的分类。")

    # ---------- 导入导出 ----------
    def import_excel(self):
        ImportDialog(self).exec()

    def scan_import(self):
        dialog = ScanDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def clean_empty(self):
        ids = model.empty_component_ids()
        if not ids:
            QMessageBox.information(self, "清理空行", "没有需要清理的空行。")
            return
        if QMessageBox.question(
            self, "清理空行",
            f"发现 {len(ids)} 条只有编号、没有物料信息的空行，是否删除？",
            QMessageBox.Yes | QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        removed = model.clean_empty_components()
        self.load_data()
        self.status.showMessage(f"已清理 {removed} 条空行", 3000)

    def export_excel(self):
        dlg = ExportDialog(self, len(self._current_rows))
        if dlg.exec() != QDialog.Accepted:
            return
        mode, current_only = dlg.options()
        path, _ = QFileDialog.getSaveFileName(
            self, "保存 Excel", f"库存BOM_{datetime.now():%Y%m%d_%H%M}.xlsx",
            "Excel 文件 (*.xlsx)",
        )
        if not path:
            return
        rows = self._current_rows if current_only else model.list_components()
        try:
            excel_io.export_excel(path, rows, mode)
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        QMessageBox.information(self, "导出完成", f"已导出 {len(rows)} 条到：\n{path}")

    def show_records(self):
        RecordsDialog(self).exec()

    def backup(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "备份数据库", f"components_backup_{datetime.now():%Y%m%d_%H%M}.db",
            "数据库文件 (*.db)",
        )
        if not path:
            return
        try:
            model.backup_db(Path(path))
        except Exception as exc:
            QMessageBox.critical(self, "备份失败", str(exc))
            return
        QMessageBox.information(self, "备份完成", f"已备份到：\n{path}")

    def restore(self):
        path, _ = QFileDialog.getOpenFileName(self, "恢复数据库", "", "数据库文件 (*.db)")
        if not path:
            return
        if QMessageBox.question(
            self, "确认恢复", "恢复数据库会覆盖当前所有数据，确定继续吗？",
            QMessageBox.Yes | QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        try:
            model.restore_db(Path(path))
            model.init_db()  # 若备份来自旧版本，恢复后自动升级表结构
        except Exception as exc:
            QMessageBox.critical(self, "恢复失败", str(exc))
            return
        self.load_data()
        QMessageBox.information(self, "恢复完成", "数据库已恢复。")
