# 元器件库存管理系统

基于 Python + PySide6 的电子元器件库存管理工具，支持 BOM 导入/导出、出入库记录、立创商城料号补全，以及**摄像头扫码入库**。

## 目录结构

```
元器件管理系统-发布包/
├── 程序/                    # 可直接运行，无需装 Python
│   ├── 元器件管理系统.exe
│   ├── _internal/           # 运行时依赖（不要删）
│   ├── data/               # 运行时用户数据（不随仓库分发）
│   └── 使用说明.md
├── 源码/                    # 源码工程
│   ├── src/
│   │   ├── main.py          # 入口
│   │   ├── ui.py            # 主界面 / 扫码入库 / BOM 导入
│   │   ├── camera_scan.py   # 摄像头扫码（取流 + 二维码解码）
│   │   ├── model.py         # SQLite 数据模型
│   │   ├── normalize.py     # 物料字段归一化（名称 / 值 / 封装）
│   │   ├── classify.py      # 类别判定（R/L/C/D/Connect/U），全项目唯一实现
│   │   ├── scan_io.py       # 二维码内容解析
│   │   ├── lcsc_lookup.py   # 立创商城信息补全
│   │   ├── excel_io.py      # Excel 导入导出
│   │   └── style.py         # 界面样式
│   ├── requirements.txt
│   ├── 元器件管理系统.spec
│   └── build.bat
└── 使用说明.md
```

## 直接使用

双击 `程序/元器件管理系统.exe`。首次启动会在程序目录下自动创建 `data/components.db`（空库）。

## 自动分类

导入或扫码后自动判定类别（可在表格里手动改）：

| 类别 | 判定依据（按优先级） |
|---|---|
| Connect | 电池座 / 排针 / 排母 / FPC / TYPE-C / 插座 / 端子 / 按键 / 开关 / `2x9P` |
| U | 芯片、IC、三极管、MOSFET、模组、晶振、继电器、传感器、屏幕等成品件 |
| D | 二极管 / 肖特基 / 稳压管 / TVS / 整流桥 / LED |
| L | 电感 / 磁珠 / 保险丝 |
| C | 电容（含 Ceramic Capacitor 等英文描述） |
| R | 电阻 / 电位器 / 排阻 / 热敏·压敏·光敏电阻 |

料号（如 `TCC1206X5R107M6R3HT`）本身看不出类别时，会用**备注里的商品描述**兜底，
所以从立创订单导入时请保留“商品名称”列。实在判不出来一律归 U，手动改即可。

## 从源码运行

```bash
pip install -r requirements.txt
cd 源码
python src/main.py
```

## 重新打包

```bash
cd 源码
python -m PyInstaller --noconfirm --clean --windowed --name "元器件管理系统" src/main.py
```

产物在 `dist/元器件管理系统/`，把 `_internal` 和 exe 一起拷走即可分发。

## 扫码功能说明

- 支持：本地 USB 摄像头 / 运动相机 Webcam(UVC) 模式 / 手机虚拟摄像头（iVCam、EV）/ 网络流（IP Webcam、MJPEG、RTSP）
- 解码引擎：优先使用 `zxing-cpp`（识别率显著高于 OpenCV 自带检测器），未安装时自动回退到 OpenCV `QRCodeDetector`
- 取流后端：优先 DirectShow，再回退 MSMF / 默认后端（部分 UVC 设备在 MSMF 下无法打开）
- 采集分辨率：优先 1920×1080
- 运动相机（如大疆 Action 系列）为定焦镜头，最近对焦约 0.35m：**标签放在 30~50cm**，让二维码占画面 1/5 以上，避免塑料袋反光；贴太近会整体失焦

## 注意事项

- `data/` 目录存放用户自己的库存数据库和查询缓存，**不包含在仓库中**；首次启动会自动创建空库，升级时请勿覆盖现有数据
- 打包好的 `程序/`（exe 与 `_internal`）同样不入库，需要分发时请通过 GitHub Release 上传
- 二维码格式：`{on:订单号,pc:料号,pm:型号,qty:数量,mc:品牌}`
