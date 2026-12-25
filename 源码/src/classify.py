"""元器件类别判定：R / L / C / D / Connect / U。

全项目只有这一份实现——库存、Excel 导入、扫码入库都调它，
避免出现「同一条料在两条路径上判出不同结果」。

判定顺序按「证据强度」排，而不是简单罗列：

  1. 连接器的结构件特征（电池座 / 排针 / FPC / TYPE-C …）
     必须排在「芯片」之前，否则“电池座”会被“电池”抢成 U。
  2. 芯片 / 模组（芯片、\\bIC\\b、MOSFET、模组、电池 …）
     必须排在「连接器」之前，否则“USB转串口芯片”会变成 Connect。
  3. 其余连接器词（连接器 / 插座 / 按键 / 开关 / USB …）
  4. 排针引脚描述（2x9P），要早于数值单位，否则料号里的 8.5H 会被当成电感
  5. 二极管（含 LED / 灯珠）
  6. 电感 / 磁珠 / 保险丝
  7. 电容
  8. 电阻（含电位器 / 排阻 / 热敏 / 压敏 / 光敏）
  9. 高置信料号前缀（CL10 / GRM / TCC / BLM / SS34 …）
 10. 封装前缀（C0402 / R0603 / FB0603 / D_…）
 11. 数值单位（10uH → L、100uF → C、10kΩ → R）
 12. 都判不出来 → U

「备注/商品描述」不是只在判不出时才看：立创订单里的料号
（TCC1206X5R107M6R3HT）本身不带类别，真正能判的 “Ceramic Capacitor”
写在商品描述里。所以描述里的类别名词与料号同级参与判断。
"""
from __future__ import annotations

import re
from typing import Any

CATEGORIES = ["R", "L", "C", "D", "Connect", "U"]

# ---------------------------------------------------------------- 词表

# 连接器的“结构件”特征：优先级最高（电池座不是电池，排母不是模块）
_CONN_STRUCT = (
    "电池座", "电池母座", "电池扣", "电池夹", "HOLDER",
    "排针", "排母", "方针", "排数", "P数",
    "端子", "插座", "母座", "座", "FPC", "FFC", "TYPE-C", "TYPEC",
)
_CONN_FP = (
    "CONN", "HEADER", "PINHD", "HDR", "FPC", "FFC", "SOCKET", "TERMINAL",
    "TYPE-C", "TYPEC", "PH2.", "XH2.", "SW-",
)
_CONN_TEXT = (
    "连接器", "接插件", "RJ45", "HDMI", "JACK", "PLUG", "USB",
    "按键", "开关", "轻触", "跷板",
)

# 芯片 / 模组：整词的 IC 必须用 \b 匹配，否则 CERAMIC、ELECTRIC 会被误杀
_CHIP_TEXT = (
    "芯片", "集成电路", "三极管", "场效应", "MOSFET", "NPN", "PNP", "沟道",
    "光耦", "稳压器", "基准源", "运放", "比较器", "单片机",
    "模组", "模块", "闪存", "FLASH", "MCU", "WIFI", "BLUETOOTH", "蓝牙",
    "天线", "电池",
    # 电源/时钟这类成品件，没有独立类别，归 U
    "开关电源", "晶振", "振荡器", "CRYSTAL",
    # 成品/配件/耗材：避免被内部的数值或“开关”“热敏”等词带偏
    "传感器", "接近开关", "喇叭", "扬声器", "麦克风", "咪头",
    "数码管", "显示屏", "风扇", "散热片", "电池盒", "适配器",
    "制冷片", "加热片", "螺丝", "铜柱", "螺母", "旋钮",
)
_CHIP_RE = re.compile(r"\bIC\b")
_OSC_RE = re.compile(r"\bOSC\b")

_DIODE_FP = ("SOD", "DO-214", "DO214", "SMA", "SMB", "SMC", "LED")
_DIODE_TEXT = (
    "二极管", "DIODE", "SCHOTTKY", "肖特基", "ZENER", "齐纳", "TVS",
    "整流", "ESD", "稳压管", "灯", "发光", "SBR", "MBR",
)
# LED 要整词匹配：OLED 里的 LED 不是发光二极管
_DIODE_LED_RE = re.compile(r"(?<![A-Z])LED(?![A-Z])")
_INDUCTOR_TEXT = (
    "电感", "INDUCTOR", "磁珠", "BEAD", "FERRITE",
    "保险丝", "FUSE", "熔断", "自恢复",
    # 注意：PTC 不能单独作为电感/保险丝特征——
    # “PTC 1kΩ”多为正温度系数热敏电阻，自恢复保险丝都带“保险丝”字样
)
_CAP_TEXT = ("电容", "CAPACITOR")
_RES_TEXT = ("电阻", "RESISTOR", "电位器", "排阻", "热敏", "压敏", "光敏")

# 高置信料号前缀：只用「一望即知」的，避免 RT9013（芯片）被 RT 抢成电阻
_PART_PREFIX = (
    (re.compile(r"^(?:CL\d{2}|GRM|GCM|TCC|CGA|KGM|JMK|LMK|UMK|EMK|TMK|EEU|ECA|C\d{4}[A-Z])"), "C"),
    (re.compile(r"^(?:RC\d{4}|CRCW|ERJ|RK73|WSL|MCR\d|AC\d{4})"), "R"),
    (re.compile(r"^(?:BLM|DFE|VLS|LQH|LQM|CDRH|SRN|MLZ|MPZ|B824)"), "L"),
    (re.compile(r"^(?:SS\d{2,3}|1N\d{3,4}|BAT\d|BAV\d|MBR\d|SBR\d|SMAJ|SMBJ|SMCJ|PESD)"), "D"),
)

# ---------------------------------------------------------------- 数值单位
# 末尾用 (?![a-z0-9]) 防止料号里的编码被误读：
#   TCC1206X5R107M6R3HT 的 “5R107”“7M6” 都不算电阻
_CAP_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:p|n|u|µ|m)?f(?![a-z0-9])", re.IGNORECASE)
_IND_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:p|n|u|µ)?h(?![a-z0-9])", re.IGNORECASE)
_RES_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:r|k|m|ω|ohm)(?![a-z0-9])", re.IGNORECASE)

# 标准贴片封装（纯数字时，只能作为弱证据）
_SMD_FP_RE = re.compile(r"^(?:0201|0402|0603|0805|1206|1210|1812|2010|2512)$")


def _s(value: Any) -> str:
    return "" if value is None else str(value).strip()


def classify_component(
    comment: Any = None,
    value: Any = None,
    footprint: Any = None,
    notes: Any = None,
) -> str:
    """按 名称 / 型号 / 封装 / 备注 判定类别，返回 R、L、C、D、Connect 或 U。"""
    return _classify(_s(comment), _s(value), _s(footprint), _s(notes))


_FREQUENCY = re.compile(r"(\d+(?:\.\d+)?)\s*([KM])HZ", re.I)
_CLOCK = re.compile(r"晶振|石英晶体|谐振器|振荡器|CRYSTAL|XTAL|OSCILLATOR|RESONATOR|TCXO|VCXO|OCXO|HC[- ]?49", re.I)


def crystal_name(*fields):
    text = " ".join(_s(f) for f in fields)
    freq = _FREQUENCY.search(text)
    if re.search(r"晶振负载电容|晶振匹配电容|CRYSTAL LOAD CAPACITOR", text, re.I):
        return ""
    if not _CLOCK.search(text):
        if not freq or re.search(r"电容器|CAPACITOR|MLCC|磁珠|电感|滤波器|FILTER|MCU|处理器", text, re.I):
            return ""
        if not re.search(r"\d\s*PPM|\d\s*PF|SMD[- ]?(?:1612|2016|2520|3225|5032|7050)", text, re.I):
            return ""
    if not freq:
        return "晶振"
    number, scale = freq.groups()
    if "." in number:
        number = number.rstrip("0").rstrip(".")
    return "晶振 " + number + ("MHz" if scale.upper() == "M" else "kHz")


def _classify(comment: str, value: str, footprint: str, notes: str) -> str:
    fp = footprint.upper()
    # 描述性文本（含备注）用于识别“Ceramic Capacitor / 贴片电阻”这类字眼；
    # 料号单独放，避免料号里的字符干扰单位判断
    desc = " ".join(x for x in (comment, value, notes) if x)
    up = desc.upper()
    part = f"{comment} {value}".upper()

    # 1. 连接器结构件（先于“电池”，电池座是连接器不是电池）
    if any(t in up for t in _CONN_STRUCT) or any(t in fp for t in _CONN_FP):
        return "Connect"

    # 2. 芯片 / 模组（先于 USB、开关等连接器词）
    if re.search(r"晶振负载电容|晶振匹配电容|CRYSTAL LOAD CAPACITOR", desc, re.I):
        return "C"
    if crystal_name(desc, fp) or _CHIP_RE.search(up) or _OSC_RE.search(up) or any(t in up for t in _CHIP_TEXT):
        return "U"

    # 2.5 复合词例外：「开关二极管」是二极管，不是开关
    if "开关二极管" in up:
        return "D"

    # 3. 其余连接器词
    if any(t in up for t in _CONN_TEXT):
        return "Connect"

    # 4. 排针引脚描述 2x9P（早于数值单位，避开料号里的高度 8.5H）
    if re.search(r"\d+\s*[xX]\s*\d+\s*P(?![0-9])", part):
        return "Connect"

    # 5. 二极管 / LED
    if (any(t in fp for t in _DIODE_FP)
            or _DIODE_LED_RE.search(up)
            or any(t in up for t in _DIODE_TEXT)):
        return "D"

    # 6. 电感 / 磁珠 / 保险丝
    if any(t in up for t in _INDUCTOR_TEXT):
        return "L"

    # 7. 电容
    if any(t in up for t in _CAP_TEXT):
        return "C"

    # 8. 电阻
    if any(t in up for t in _RES_TEXT):
        return "R"

    # 9. 高置信料号前缀（仅在标准贴片封装或没有封装时启用）
    if not fp or _SMD_FP_RE.match(fp):
        for pattern, cat in _PART_PREFIX:
            if pattern.search(part):
                return cat

    # 10. 封装前缀 C0402 / R0603 / L0805 / F0603 / D_…
    if fp.startswith("FB"):
        return "L"
    if len(fp) > 1 and fp[1].isdigit():
        head = {"C": "C", "R": "R", "L": "L", "F": "L", "D": "D"}.get(fp[0])
        if head:
            return head
    if fp.startswith("D_"):
        return "D"

    # 11. 数值单位（先剔除频率：8MHz / 16kHz 不能当成 8MΩ）
    unit_text = re.sub(r"\d+(?:\.\d+)?\s*[mk]?hz", " ", desc, flags=re.IGNORECASE)
    if _IND_RE.search(unit_text):
        return "L"
    if _CAP_RE.search(unit_text):
        return "C"
    if _RES_RE.search(unit_text):
        return "R"

    return "U"
