"""配置数据结构（默认值即首次启动的初始状态）。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

__all__ = [
    "SerialCfg",
    "RttCfg",
    "DisplayCfg",
    "SendCfg",
    "WindowCfg",
    "AppearanceCfg",
    "RowData",
    "PageData",
    "AppSettings",
    "CONFIG_VERSION",
]

CONFIG_VERSION = 1


@dataclass
class SerialCfg:
    port: str = ""
    baud: int = 115200
    bytesize: int = 8
    parity: str = "N"          # N/O/E/M/S
    stopbits: float = 1        # 1 / 1.5 / 2
    flow: str = "none"         # none / rtscts / xonxoff
    rts: bool = False
    dtr: bool = False


@dataclass
class RttCfg:
    device: str = ""
    interface: str = "SWD"
    speed_khz: int = 4000
    probe_serial: str = ""
    dll_path: str = ""
    up_channel: int = 0
    down_channel: int = 0  # -1 表示只接收
    block_address: str = ""
    device_history: list[str] = field(default_factory=list)


@dataclass
class DisplayCfg:
    show_hex: bool = True
    show_ascii: bool = False   # 与 show_hex 同时为 True 时进入双栏
    timestamp: bool = True
    pack_gap_ms: int = 20      # B4 接收空闲超时（界面上的"超时[20]ms"）
    max_lines: int = 5000      # B5 环形缓冲
    encoding: str = "utf-8"    # gbk / utf-8 / ascii
    tx_color: str = "#5B7C99"  # B2 发送蓝灰
    rx_color: str = "#1F7A33"  # B2 接收深绿
    clear_reset_counters: bool = True
    log_enabled: bool = False
    log_dir: str = "logs"


@dataclass
class SendCfg:
    hex_send: bool = True
    append_crlf: bool = True     # 发送加回车：ASCII 发送（底部框/命令表非 HEX 行）末尾追加 \r\n
    timed_send: bool = False
    timed_interval_ms: int = 1000
    crc_mode: str = "none"
    crc_lo_first: bool = True
    crc_scope: str = "all"     # all / skip_n
    crc_skip_n: int = 0
    crc_custom: dict = field(default_factory=dict)  # 自定义 CRC 参数（poly/init/refin/…）
    expect_enabled: bool = False      # D9 全局"等应答"开关（新行默认）
    expect_timeout_ms: int = 1000
    fail_policy: str = "skip"  # skip / abort / retry
    retry_max: int = 1
    loop_gap_ms: int = 0


@dataclass
class WindowCfg:
    x: int = 80
    y: int = 60
    w: int = 1280
    h: int = 800
    splitter_ratio: float = 0.55  # 左侧收发记录占比
    stacked_ratio: float = 0.48
    maximized: bool = False
    command_columns: str = "auto"
    show_empty_command_rows: bool = False


@dataclass
class AppearanceCfg:
    theme: str = "system"     # system / light / dark
    layout: str = "split"     # split / stacked / console
    console_font_size: int = 10
    wrap_lines: bool = False
    auto_scroll: bool = True


@dataclass
class RowData:
    idx: int = 0
    enabled: bool = True
    data: str = ""
    is_hex: bool = False
    comment: str = ""
    delay_ms: int = 0
    crc: str = "inherit"       # inherit 或校验算法名
    expect: str = ""
    expect_timeout_ms: int = 1000

    def is_empty(self) -> bool:
        return not (self.data or self.comment)


@dataclass
class PageData:
    name: str = "命令组 1"
    rows: list[RowData] = field(default_factory=list)
    default_hex: bool = False


@dataclass
class AppSettings:
    version: int = CONFIG_VERSION
    serial: SerialCfg = field(default_factory=SerialCfg)
    display: DisplayCfg = field(default_factory=DisplayCfg)
    send: SendCfg = field(default_factory=SendCfg)
    window: WindowCfg = field(default_factory=WindowCfg)
    commands_file: str = "commands.json"
    current_page: int = 0
    appearance: AppearanceCfg = field(default_factory=AppearanceCfg)
    connection_mode: str = "serial"
    rtt: RttCfg = field(default_factory=RttCfg)

    def to_dict(self) -> dict:
        return asdict(self)
