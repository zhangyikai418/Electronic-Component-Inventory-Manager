"""Unified light-theme stylesheet for the component manager UI."""

APP_STYLE = """
/* ===== 全局 ===== */
QWidget {
    color: #1f2937;
    font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 10pt;
}
QMainWindow, QDialog {
    background: #f5f7fa;
}

/* ===== 工具栏 ===== */
QToolBar {
    background: #ffffff;
    border: none;
    border-bottom: 1px solid #dde4ee;
    padding: 6px 8px;
    spacing: 4px;
}
QToolBar QToolButton {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 6px 12px;
    color: #243449;
}
QToolBar QToolButton:hover {
    background: #eaf1fd;
    border-color: #cfe0fb;
}
QToolBar QToolButton:pressed {
    background: #d9e8ff;
}

/* ===== 按钮 ===== */
QPushButton {
    background: #ffffff;
    border: 1px solid #cfd8e6;
    border-radius: 6px;
    padding: 6px 14px;
    color: #243449;
    min-height: 20px;
}
QPushButton:hover {
    background: #f0f5ff;
    border-color: #9dbdf5;
}
QPushButton:pressed {
    background: #e2ecff;
}
QPushButton:disabled {
    background: #f3f4f6;
    color: #9ca3af;
    border-color: #e5e7eb;
}
QPushButton#primaryButton, QPushButton[primary="true"] {
    background: #2f6fed;
    border: 1px solid #2f6fed;
    color: #ffffff;
    font-weight: bold;
}
QPushButton#primaryButton:hover, QPushButton[primary="true"]:hover {
    background: #4a80f0;
    border-color: #4a80f0;
}
QPushButton#primaryButton:pressed, QPushButton[primary="true"]:pressed {
    background: #2559c9;
}
QPushButton#primaryButton:disabled, QPushButton[primary="true"]:disabled {
    background: #a9c2f7;
    border-color: #a9c2f7;
    color: #ffffff;
}

/* ===== 输入控件 ===== */
QLineEdit, QSpinBox, QComboBox, QTextEdit {
    background: #ffffff;
    border: 1px solid #cfd8e6;
    border-radius: 6px;
    padding: 5px 8px;
    selection-background-color: #2f6fed;
    selection-color: #ffffff;
    min-height: 20px;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {
    border: 1px solid #2f6fed;
}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {
    background: #f3f4f6;
    color: #9ca3af;
}
QSpinBox::up-button, QSpinBox::down-button {
    border: none;
    background: transparent;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QComboBox QAbstractItemView {
    background: #ffffff;
    border: 1px solid #cfd8e6;
    border-radius: 6px;
    selection-background-color: #eaf1fd;
    selection-color: #1f2937;
    padding: 4px;
}

/* ===== 表格 ===== */
QTableView {
    background: #ffffff;
    alternate-background-color: #f8fafd;
    gridline-color: #e8edf4;
    border: 1px solid #dde4ee;
    border-radius: 8px;
    selection-background-color: #dbe9ff;
    selection-color: #1f2937;
    padding: 0px;
}
QTableView::item {
    padding: 4px 6px;
    border: none;
}
QTableView::item:selected {
    background: #dbe9ff;
}
QHeaderView::section {
    background: #eef3fb;
    color: #334155;
    font-weight: bold;
    border: none;
    border-right: 1px solid #dde4ee;
    border-bottom: 1px solid #d5deeb;
    padding: 6px 8px;
}
QHeaderView::section:hover {
    background: #e2ebfa;
}
QTableCornerButton::section {
    background: #eef3fb;
    border: none;
    border-right: 1px solid #dde4ee;
    border-bottom: 1px solid #d5deeb;
}

/* ===== 分组框 ===== */
QGroupBox {
    background: #ffffff;
    border: 1px solid #dde4ee;
    border-radius: 8px;
    margin-top: 14px;
    padding: 10px 10px 6px 10px;
    font-weight: bold;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    padding: 0 4px;
    color: #2f6fed;
}

/* ===== 复选 / 单选 ===== */
QCheckBox, QRadioButton {
    spacing: 6px;
    padding: 2px;
}
QCheckBox::indicator, QRadioButton::indicator {
    width: 15px;
    height: 15px;
}
QCheckBox::indicator:unchecked {
    border: 1px solid #b9c4d4;
    border-radius: 3px;
    background: #ffffff;
}
QCheckBox::indicator:checked {
    border: 1px solid #2f6fed;
    border-radius: 3px;
    background: #2f6fed;
}
QRadioButton::indicator:unchecked {
    border: 1px solid #b9c4d4;
    border-radius: 8px;
    background: #ffffff;
}
QRadioButton::indicator:checked {
    border: 3px solid #2f6fed;
    border-radius: 8px;
    background: #ffffff;
}

/* ===== 标签 ===== */
QLabel {
    color: #243449;
}

/* ===== 状态栏 ===== */
QStatusBar {
    background: #ffffff;
    border-top: 1px solid #dde4ee;
    color: #5b6675;
    padding: 2px 6px;
}

/* ===== 菜单 ===== */
QMenu {
    background: #ffffff;
    border: 1px solid #dde4ee;
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 22px;
    border-radius: 4px;
}
QMenu::item:selected {
    background: #eaf1fd;
}
QMenu::separator {
    height: 1px;
    background: #e8edf4;
    margin: 4px 8px;
}

/* ===== 滚动条 ===== */
QScrollBar:vertical {
    background: #f5f7fa;
    width: 10px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #c7d2e2;
    border-radius: 5px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: #a9b8cd;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar:horizontal {
    background: #f5f7fa;
    height: 10px;
}
QScrollBar::handle:horizontal {
    background: #c7d2e2;
    border-radius: 5px;
    min-width: 24px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}
"""
