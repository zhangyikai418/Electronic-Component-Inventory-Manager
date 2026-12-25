"""Realtime camera QR scanner.

Camera capture/decoding runs in a background thread so an unreachable
network stream can never freeze the UI. Can be embedded as a QWidget
inside the scan dialog, or used standalone as a dialog.
"""
from __future__ import annotations

import os
import time

# 让 FFmpeg 网络流带超时，避免无效 RTSP/HTTP 地址长时间阻塞
os.environ.setdefault(
    "OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;5000000"
)

from PySide6.QtCore import QSettings, QThread, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import cv2
import numpy as np

# 常用网络摄像头地址模板（把 IP 改成自己设备的即可）
URL_PRESETS = [
    ("IP Webcam(WiFi)", "http://192.168.1.100:8080/video"),
    ("MJPEG 流", "http://192.168.1.100:8080/mjpegfeed?640x480"),
    ("RTSP 流", "rtsp://192.168.1.100:8554/stream"),
]


def detect_local_cameras(max_index: int = 8) -> list[int]:
    """列出能被系统打开的本地摄像头索引（含 iVCam 等虚拟摄像头）。

    优先用 DirectShow（Windows 上对大疆/USB 相机兼容性最好，MSMF 常打不开
    这类 UVC 设备），失败再退回系统默认后端。
    """
    found: list[int] = []
    for idx in range(max_index):
        opened = False
        for backend in (cv2.CAP_DSHOW, cv2.CAP_ANY):
            cap = cv2.VideoCapture(idx, backend)
            try:
                if cap.isOpened():
                    opened = True
                    break
            except Exception:
                pass
            finally:
                if not opened:
                    cap.release()
        try:
            if opened:
                found.append(idx)
        finally:
            try:
                cap.release()
            except Exception:
                pass
    return found


_ZXING = None


def _zxing_module():
    """可选依赖 zxing-cpp：识别率远高于 OpenCV 自带检测器，没装则跳过。"""
    global _ZXING
    if _ZXING is None:
        try:
            import zxingcpp  # noqa: F401

            _ZXING = zxingcpp
        except Exception:
            _ZXING = False
    return _ZXING or None


def _stretch(gray):
    """按 2%/98% 分位拉伸对比度，立创标签底色偏灰、对比低时很有用。"""
    try:
        lo = float(np.percentile(gray, 2))
        hi = float(np.percentile(gray, 98))
        if hi - lo < 8:
            return gray
        out = (gray.astype(np.float32) - lo) * (255.0 / (hi - lo))
        return np.clip(out, 0, 255).astype(np.uint8)
    except Exception:
        return gray


def _upscale(gray, target_width: int = 1100, max_scale: float = 4.0):
    h, w = gray.shape[:2]
    scale = min(max_scale, max(1.0, target_width / max(w, 1)))
    if scale <= 1.01:
        return gray
    return cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)


def _rois(gray, heavy: bool):
    """全图 + 中心裁剪（模拟数码变焦，镜头离得远时让二维码占更大像素）。"""
    h, w = gray.shape[:2]
    yield gray
    if not heavy:
        return
    for ratio in (0.7, 0.5):
        cw, ch = int(w * ratio), int(h * ratio)
        x0, y0 = (w - cw) // 2, (h - ch) // 2
        yield gray[y0:y0 + ch, x0:x0 + cw]


def decode_qr(frame, heavy: bool = False) -> str:
    """多尺度 + 多预处理 + 多旋转解码。

    大疆这类运动相机是定焦（最近约 0.35m），标签离得稍远二维码就只有几十像素，
    OpenCV 默认检测器直接失效。所以这里做：对比度拉伸 → 数码变焦裁剪 → 放大 →
    二值化 → 四个方向，逐级尝试；装了 zxing-cpp 时优先用它。
    """
    try:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    except Exception:
        return ""

    zx = _zxing_module()
    if zx is not None and not heavy:
        try:
            for code in zx.read_barcodes(gray, formats=zx.BarcodeFormat.QRCode):
                if code.text:
                    return code.text
            return ""
        except Exception:
            pass
    detector = cv2.QRCodeDetector()
    rotations = (None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE)

    def _try(img, allow_cv: bool = True):
        if zx is not None:
            try:
                results = zx.read_barcodes(img, formats=zx.BarcodeFormat.QRCode)
                for r in results:
                    if getattr(r, "text", ""):
                        return r.text
            except Exception:
                pass
            if not allow_cv:
                return ""
        try:
            text, _, _ = detector.detectAndDecode(img)
            if text:
                return text
        except Exception:
            pass
        return ""

    for roi in _rois(gray, heavy):
        base = _upscale(_stretch(roi), 1200 if heavy else 1000, 4.0)
        candidates = [base]
        try:
            candidates.append(
                cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(base)
            )
        except Exception:
            pass
        if heavy and zx is None:
            try:
                candidates.append(
                    cv2.adaptiveThreshold(base, 255,
                                          cv2.ADAPTIVE_THRESH_MEAN_C,
                                          cv2.THRESH_BINARY, 71, 7)
                )
            except Exception:
                pass

        for cand in candidates:
            # zxing 内部自带 90/180/270 旋转与反色尝试，不必再手动转；
            # 只有退回到 OpenCV 检测器时才逐个方向试。
            rots = (None,) if zx is not None else rotations
            for rot in rots:
                img = cand if rot is None else cv2.rotate(cand, rot)
                text = _try(img, allow_cv=(zx is None))
                if text:
                    return text
    return ""


class CameraWorker(QThread):
    """后台打开摄像头并循环读帧/解码，任何阻塞都不影响界面线程。"""

    frame_ready = Signal(object)   # QImage
    qr_decoded = Signal(str)
    connected = Signal(str)
    error = Signal(str)

    def __init__(self, kind: str, value, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.value = value
        self._running = True
        self._cap = None

    def run(self) -> None:
        cap = None
        try:
            if self.kind == "network":
                cap = cv2.VideoCapture(str(self.value))
            else:
                # 大疆/USB 相机：MSMF 常常 isOpened=False 且不报错，
                # 必须优先 DirectShow，再退回 MSMF / 默认后端。
                for backend in (cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY):
                    cap = cv2.VideoCapture(int(self.value), backend)
                    if cap.isOpened():
                        break
                    cap.release()
                else:
                    cap = cv2.VideoCapture(int(self.value))
            if not cap.isOpened():
                self.error.emit(
                    "无法打开选中的摄像头。请点“刷新设备”，换一个“本地摄像头 N”再试；"
                    "若设备正被其他软件（相机、会议软件等）占用，请先关闭它们。"
                )
                return

            self._cap = cap
            # 优先请求 1920x1080：大疆 Action 系列 Webcam 模式支持，
            # 像素越多二维码模块越清晰；不支持则自动退回设备默认分辨率
            for _w, _h in ((1920, 1080), (1280, 720)):
                try:
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, _w)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, _h)
                    _ok, _f = cap.read()
                    if _ok and _f is not None and _f.shape[1] >= _w * 0.9:
                        break
                except Exception:
                    continue
            # 只保留最新一帧，避免预览和识别落后于真实画面
            try:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
            # 尝试开启自动对焦/自动曝光，提升“不用手动对焦”的识别率
            try:
                cap.set(cv2.CAP_PROP_AUTOFOCUS, 1)
            except Exception:
                pass
            try:
                cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.75)
            except Exception:
                pass
            label = self.value if self.kind == "network" else f"本地摄像头 {self.value}"
            real_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            real_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            res = f"，{real_w}×{real_h}" if real_w and real_h else ""
            self.connected.emit(
                f"已连接：{label}{res}。请让二维码占画面 1/5 以上、正对镜头，"
                "距离 30~50cm（运动相机定焦，太近会糊），避开塑料袋反光。"
            )

            last_decode = 0.0
            last_text, last_seen, last_preview = "", 0.0, 0.0
            fails = 0
            tick = 0
            while self._running:
                ok, frame = cap.read()
                if not ok or frame is None:
                    fails += 1
                    if fails > 40:
                        self.error.emit("摄像头信号中断，请检查连接后重新打开。")
                        break
                    self.msleep(60)
                    continue
                fails = 0
                now = time.monotonic()
                if now - last_preview < 0.04:
                    continue
                last_preview = now
                try:
                    preview = frame
                    if frame.shape[1] > 800:
                        preview = cv2.resize(frame, (800, int(800 * frame.shape[0] / frame.shape[1])))
                    rgb = cv2.cvtColor(preview, cv2.COLOR_BGR2RGB)
                    h, w = rgb.shape[:2]
                    qimg = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
                    self.frame_ready.emit(qimg)
                except Exception:
                    pass

                now = time.monotonic()
                if now - last_decode >= 0.12:
                    tick += 1
                    last_decode = now
                    # 每 4 帧做一次重活（裁剪变焦 + 多旋转），其余帧走快速路径，
                    # 兼顾预览流畅度和远距离小二维码的识别率
                    text = decode_qr(frame, heavy=(tick % 4 == 0))
                    if text:
                        if text != last_text or now - last_seen > 1.5:
                            self.qr_decoded.emit(text)
                        last_text, last_seen = text, now
        except Exception as exc:  # noqa: BLE001
            self.error.emit(f"摄像头出错：{exc}")
        finally:
            if cap is not None:
                cap.release()
            self._cap = None

    def stop(self) -> None:
        self._running = False
        self.wait(1500)
        if self.isRunning():
            self.terminate()
            self.wait(300)


class CameraProbe(QThread):
    found = Signal(list)

    def wait_for_finish(self):
        self.wait()

    def run(self):
        try:
            self.found.emit(detect_local_cameras())
        except Exception:
            self.found.emit([])


class CameraWidget(QWidget):
    """可内嵌的摄像头扫码控件。"""

    qr_decoded = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._settings = QSettings("ComponentManager", "CameraScanner")
        self._worker: CameraWorker | None = None
        self._connected = False

        self.source_combo = QComboBox()
        saved = self._saved_source()
        indices = [0]
        if saved and saved[0] == "local" and saved[1] != 0:
            indices.append(saved[1])
        for idx in indices:
            self.source_combo.addItem(f"本地摄像头 {idx}", ("local", idx))
        self.source_combo.addItem("网络摄像头（手机 IP Webcam / IP 相机）", ("network", None))

        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("例如 http://192.168.1.5:8080/video")
        self.preset_row = QHBoxLayout()
        for label, url in URL_PRESETS:
            btn = QPushButton(label)
            btn.setToolTip(url)
            btn.clicked.connect(lambda _=False, u=url: self.url_edit.setText(u))
            self.preset_row.addWidget(btn)

        self.hint = QLabel(
            "手机 iVCam → 选“本地摄像头”；手机 IP Webcam → 选“网络摄像头”填地址；"
            "相机 USB → 选对应的“本地摄像头”。地址里的 IP 换成设备实际 IP。"
        )
        self.hint.setWordWrap(True)

        self.open_btn = QPushButton("打开摄像头")
        self.open_btn.setObjectName("primaryButton")
        self.open_btn.clicked.connect(self.toggle)
        self.refresh_btn = QPushButton("刷新设备")
        self.refresh_btn.clicked.connect(self.refresh_combo)
        btn_row = QHBoxLayout()
        btn_row.addWidget(self.open_btn, 1)
        btn_row.addWidget(self.refresh_btn)

        source_form = QFormLayout()
        source_form.addRow("摄像头来源", self.source_combo)

        self.view = QLabel("选择摄像头来源后点“打开摄像头”。")
        self.view.setMinimumSize(480, 300)
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setStyleSheet("background:#0f172a; color:#cbd5e1;")

        self.status = QLabel("将二维码对准镜头，识别后自动填入列表。")
        self.status.setWordWrap(True)
        pending = getattr(self, "_pending_status", "")
        if pending:
            self.status.setText(pending)
            self._pending_status = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(source_form)
        layout.addWidget(self.url_edit)
        layout.addLayout(self.preset_row)
        layout.addWidget(self.hint)
        layout.addLayout(btn_row)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.status)

        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        self._load_settings()
        self._on_source_changed()

    # ---------- 设备与设置 ----------
    def _saved_source(self):
        """读取上次使用的来源（本机摄像头会被记住，不用每次重新选）。"""
        kind = self._settings.value("source_kind", "", type=str)
        raw = self._settings.value("source_value", "", type=str)
        if kind == "network":
            return ("network", None)
        if kind == "local" and raw not in ("", None):
            try:
                return ("local", int(raw))
            except (TypeError, ValueError):
                return None
        return None

    def refresh_combo(self) -> None:
        if self._worker and self._worker.isRunning():
            self.status.setText("请先关闭摄像头再刷新。")
            return
        from PySide6.QtWidgets import QApplication
        probe = CameraProbe(QApplication.instance())
        QApplication.instance().aboutToQuit.connect(probe.wait_for_finish)
        probe.found.connect(self._populate)
        probe.finished.connect(probe.deleteLater)
        self.refresh_btn.setEnabled(False)
        self.open_btn.setEnabled(False)
        self.status.setText("正在查找摄像头…")
        probe.start()

    def _populate(self, devices):
        self.refresh_btn.setEnabled(True)
        self.open_btn.setEnabled(True)
        self.status.setText(f"找到 {len(devices)} 个本地摄像头")
        current = self.source_combo.currentData() if self.source_combo.count() else None
        target = current or self._saved_source()
        self.source_combo.clear()
        for idx in devices:
            self.source_combo.addItem(f"本地摄像头 {idx}", ("local", idx))
        self.source_combo.addItem("网络摄像头（手机 IP Webcam / IP 相机）", ("network", None))
        wanted = target if target in (None, ("network", None)) else None
        if target is not None:
            for i in range(self.source_combo.count()):
                if self.source_combo.itemData(i) == target:
                    self.source_combo.setCurrentIndex(i)
                    wanted = target
                    break
        if target is not None and wanted is None and target[0] == "local":
            # 上次用的摄像头这次没枚举到（没插/被占用），留在第一项并提示
            avail = [self.source_combo.itemText(i) for i in range(self.source_combo.count() - 1)]
            msg = (
                f"上次使用的本地摄像头 {target[1]} 当前不可用；"
                f"已枚举到：{'、'.join(avail) if avail else '无'}，请重新选择。"
            )
            if hasattr(self, "status"):
                self.status.setText(msg)
            else:
                self._pending_status = msg

    def _load_settings(self) -> None:
        saved_url = self._settings.value("network_url", "", type=str)
        if saved_url:
            self.url_edit.setText(saved_url)
        saved = self._saved_source()
        if saved is not None:
            for i in range(self.source_combo.count()):
                if self.source_combo.itemData(i) == saved:
                    self.source_combo.setCurrentIndex(i)
                    break

    def _save_settings(self, kind: str, value) -> None:
        if kind == "network" and value:
            self._settings.setValue("network_url", str(value))
        self._settings.setValue("source_kind", kind)
        self._settings.setValue("source_value", "" if value is None else str(value))

    def _on_source_changed(self) -> None:
        data = self.source_combo.currentData() or ("local", 0)
        is_network = data[0] == "network"
        self.url_edit.setVisible(is_network)
        self.hint.setVisible(is_network)
        for i in range(self.preset_row.count()):
            item = self.preset_row.itemAt(i)
            if item.widget():
                item.widget().setVisible(is_network)

    def _selected_source(self):
        data = self.source_combo.currentData() or ("local", 0)
        kind, value = data
        if kind == "network":
            url = self.url_edit.text().strip()
            return ("network", url) if url else None
        return ("local", int(value))

    # ---------- 打开 / 停止 ----------
    def toggle(self) -> None:
        if self._connected:
            self.stop()
        else:
            self.start_selected()

    def start_selected(self) -> bool:
        if not self.refresh_btn.isEnabled():
            return False
        source = self._selected_source()
        if source is None:
            self.status.setText("请先填写网络摄像头地址。")
            return False
        return self.start(source[0], source[1])

    def start(self, kind_or_index="local", value=None) -> bool:
        if isinstance(kind_or_index, int):
            kind, value = "local", kind_or_index
        else:
            kind, value = kind_or_index, value
        if kind == "network" and not value:
            self.status.setText("网络摄像头地址为空。")
            return False

        self.stop()
        self.status.setText("正在连接摄像头…")
        self.view.setText("正在连接…")
        self._worker = CameraWorker(kind, value, self)
        self._worker.frame_ready.connect(self._show_frame)
        self._worker.qr_decoded.connect(self._on_decoded)
        self._worker.connected.connect(self._on_connected)
        self._worker.error.connect(self._on_error)
        self._worker.finished.connect(self._on_worker_finished)
        self._worker.start()
        self._save_settings(kind, value)
        return True  # 非阻塞，连接结果由信号通知

    def stop(self) -> None:
        if self._worker is not None:
            self._worker.stop()
            self._worker = None
        self._connected = False
        self.open_btn.setText("打开摄像头")

    # ---------- 信号槽 ----------
    def _show_frame(self, qimg: QImage) -> None:
        if self.sender() is not self._worker or self._worker is None:
            return
        if self.view.width() <= 1 or self.view.height() <= 1:
            return
        self.view.setPixmap(
            QPixmap.fromImage(qimg).scaled(
                self.view.width(), self.view.height(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def _on_connected(self, text: str) -> None:
        if self.sender() is not self._worker or self._worker is None:
            return
        self._connected = True
        self.open_btn.setText("停止摄像头")
        self.status.setText(text)

    def _on_decoded(self, text: str) -> None:
        if self.sender() is not self._worker or self._worker is None:
            return
        self.status.setText("已识别二维码：" + text[:120])
        self.qr_decoded.emit(text)

    def _on_error(self, text: str) -> None:
        if self.sender() is not self._worker or self._worker is None:
            return
        self.status.setText(text)
        self.view.setText("连接失败")
        self._connected = False
        self.open_btn.setText("打开摄像头")

    def _on_worker_finished(self) -> None:
        if self.sender() is not self._worker or self._worker is None:
            return
        self._connected = False
        self.open_btn.setText("打开摄像头")

    def closeEvent(self, event):
        self.stop()
        super().closeEvent(event)


class CameraScanDialog(QDialog):
    """独立窗口形式的摄像头扫码（兼容旧调用）。"""

    qr_decoded = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("摄像头扫码")
        self.resize(720, 620)
        self.widget = CameraWidget(self)
        self.widget.qr_decoded.connect(self.qr_decoded)
        layout = QVBoxLayout(self)
        layout.addWidget(self.widget)

    def start(self, *args, **kwargs) -> bool:
        return self.widget.start(*args, **kwargs)

    def done(self, result):
        self.widget.stop()
        super().done(result)

    def closeEvent(self, event):
        self.widget.stop()
        super().closeEvent(event)
