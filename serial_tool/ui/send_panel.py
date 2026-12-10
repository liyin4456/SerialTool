"""底部面板：串口行 + 选项行 + 发送区（第四节 4.1 下半部）。

控件全部公开属性，由主窗口统一接线；本面板只负责布局与少量自洽行为。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

BAUD_ITEMS = [9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1500000, 2000000]
PARITY_ITEMS = [("None", "N"), ("Odd", "O"), ("Even", "E"), ("Mark", "M"), ("Space", "S")]
STOPBITS_ITEMS = [("1", 1), ("1.5", 1.5), ("2", 2)]
FLOW_ITEMS = [("None", "none"), ("RTS-CTS", "rtscts"), ("XON-XOFF", "xonxoff")]


class SendPanel(QWidget):
    send_clicked = Signal()
    open_clicked = Signal()
    refresh_clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)

        # ---- 串口行 ----
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(180)
        self.btn_refresh = QPushButton("刷新")
        self.btn_open = QPushButton("● 打开串口")
        self.btn_open.setStyleSheet("color:#0A7A2F;font-weight:bold;")
        self.btn_open.setMinimumWidth(110)
        self.baud_combo = QComboBox()
        self.baud_combo.setEditable(True)
        self.baud_combo.setMinimumWidth(90)
        for b in BAUD_ITEMS:
            self.baud_combo.addItem(str(b))
        self.baud_combo.setCurrentText("115200")
        self.btn_more = QPushButton("更多串口设置")
        self.btn_more.setCheckable(True)
        self.btn_more.setChecked(True)

        row_port = QHBoxLayout()
        row_port.setContentsMargins(4, 2, 4, 2)
        row_port.addWidget(QLabel("串口号"))
        row_port.addWidget(self.port_combo)
        row_port.addWidget(self.btn_refresh)
        row_port.addWidget(self.btn_open)
        row_port.addWidget(QLabel("波特率"))
        row_port.addWidget(self.baud_combo)
        row_port.addWidget(self.btn_more)
        row_port.addStretch(1)

        self.chk_rts = QCheckBox("RTS")
        self.chk_dtr = QCheckBox("DTR")
        self.bytesize_combo = QComboBox()
        for n in range(5, 9):
            self.bytesize_combo.addItem(str(n))
        self.bytesize_combo.setCurrentText("8")
        self.parity_combo = QComboBox()
        for label, _ in PARITY_ITEMS:
            self.parity_combo.addItem(label)
        self.stopbits_combo = QComboBox()
        for label, _ in STOPBITS_ITEMS:
            self.stopbits_combo.addItem(label)
        self.flow_combo = QComboBox()
        for label, _ in FLOW_ITEMS:
            self.flow_combo.addItem(label)

        self.advanced_row = QWidget()
        row_adv = QHBoxLayout(self.advanced_row)
        row_adv.setContentsMargins(4, 0, 4, 2)
        row_adv.addWidget(self.chk_rts)
        row_adv.addWidget(self.chk_dtr)
        row_adv.addWidget(QLabel("数据位"))
        row_adv.addWidget(self.bytesize_combo)
        row_adv.addWidget(QLabel("校验"))
        row_adv.addWidget(self.parity_combo)
        row_adv.addWidget(QLabel("停止位"))
        row_adv.addWidget(self.stopbits_combo)
        row_adv.addWidget(QLabel("流控"))
        row_adv.addWidget(self.flow_combo)
        row_adv.addStretch(1)

        # ---- 显示选项行 ----
        self.chk_show_hex = QCheckBox("HEX显示")
        self.chk_show_hex.setChecked(True)
        self.chk_timestamp = QCheckBox("加时间戳和分包显示")
        self.chk_timestamp.setChecked(True)
        self.spin_gap = QSpinBox()
        self.spin_gap.setRange(1, 2000)
        self.spin_gap.setValue(20)
        self.spin_gap.setSuffix("ms")
        self.spin_gap.setToolTip("接收分包空闲超时（B4）：连续字节间隔超过该值视为两个包")
        self.chk_log_file = QCheckBox("接收数据到文件")

        row_disp = QHBoxLayout()
        row_disp.setContentsMargins(4, 0, 4, 2)
        row_disp.addWidget(self.chk_show_hex)
        row_disp.addWidget(self.chk_timestamp)
        row_disp.addWidget(QLabel("超时"))
        row_disp.addWidget(self.spin_gap)
        row_disp.addWidget(self.chk_log_file)
        row_disp.addStretch(1)

        # ---- 发送选项行 ----
        self.chk_hex_send = QCheckBox("HEX发送")
        self.chk_hex_send.setChecked(True)
        self.chk_crlf = QCheckBox("发送加回车(\\r\\n)")
        self.chk_crlf.setChecked(True)
        self.chk_crlf.setToolTip(
            "勾选后，ASCII 发送（底部发送框与命令表非 HEX 行）在帧尾追加 \\r\\n；\n"
            "追加在校验之后，HEX 发送不受影响"
        )
        self.chk_timed = QCheckBox("定时发送")
        self.spin_interval = QSpinBox()
        self.spin_interval.setRange(10, 600000)
        self.spin_interval.setValue(1000)
        self.spin_interval.setSuffix("ms/次")
        self.chk_crc = QCheckBox("加校验")
        self.crc_combo = QComboBox()

        row_send_opt = QHBoxLayout()
        row_send_opt.setContentsMargins(4, 0, 4, 2)
        row_send_opt.addWidget(self.chk_hex_send)
        row_send_opt.addWidget(self.chk_crlf)
        row_send_opt.addSpacing(16)
        row_send_opt.addWidget(self.chk_timed)
        row_send_opt.addWidget(self.spin_interval)
        row_send_opt.addSpacing(16)
        row_send_opt.addWidget(self.chk_crc)
        row_send_opt.addWidget(self.crc_combo)
        row_send_opt.addStretch(1)

        # ---- 发送区 ----
        self.send_edit = QPlainTextEdit()
        self.send_edit.setPlaceholderText("支持 \\x 转义（ASCII 模式）：\\r \\n \\t \\xHH \\\\；Ctrl+Enter 发送")
        self.send_edit.setFixedHeight(64)
        self.btn_send = QPushButton("发送")
        self.btn_send.setMinimumHeight(48)
        self.btn_send.setStyleSheet("font-weight:bold;")
        self.btn_ext = QPushButton("扩展▾")
        self.btn_ext.setFixedHeight(48)

        row_send = QHBoxLayout()
        row_send.addWidget(self.send_edit, 1)
        row_send.addWidget(self.btn_send)
        row_send.addWidget(self.btn_ext)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        lay.addLayout(row_port)          # 1. 串口行
        lay.addWidget(self.advanced_row)  # 2. 参数行（更多串口设置）
        lay.addLayout(row_disp)           # 3. 显示选项
        lay.addLayout(row_send_opt)       # 4. 发送选项
        lay.addLayout(row_send)           # 5. 发送区

        self.btn_more.toggled.connect(self.advanced_row.setVisible)
        self.btn_refresh.clicked.connect(self.refresh_clicked)
        self.btn_open.clicked.connect(self.open_clicked)
        self.btn_send.clicked.connect(self.send_clicked)

    # -- 状态同步 -----------------------------------------------------------

    def set_open_state(self, opened: bool) -> None:
        if opened:
            self.btn_open.setText("● 关闭串口")
            self.btn_open.setStyleSheet("color:#B00020;font-weight:bold;")
        else:
            self.btn_open.setText("● 打开串口")
            self.btn_open.setStyleSheet("color:#0A7A2F;font-weight:bold;")
        self.set_params_enabled(not opened)

    def set_params_enabled(self, enabled: bool) -> None:
        for widget in (
            self.port_combo,
            self.baud_combo,
            self.bytesize_combo,
            self.parity_combo,
            self.stopbits_combo,
            self.flow_combo,
        ):
            widget.setEnabled(enabled)

    def fill_ports(self, ports: list[tuple[str, str]], keep: str = "") -> None:
        current = keep or self.current_port()
        self.port_combo.clear()
        for device, display in ports:
            self.port_combo.addItem(display, device)
        index = self.port_combo.findData(current)
        if index >= 0:
            self.port_combo.setCurrentIndex(index)

    def current_port(self) -> str:
        return self.port_combo.currentData() or ""

    def current_baud(self) -> int:
        try:
            return int(self.baud_combo.currentText().strip())
        except ValueError:
            return 115200

    def parity_code(self) -> str:
        return PARITY_ITEMS[self.parity_combo.currentIndex()][1]

    def stopbits_value(self) -> float:
        return STOPBITS_ITEMS[self.stopbits_combo.currentIndex()][1]

    def flow_code(self) -> str:
        return FLOW_ITEMS[self.flow_combo.currentIndex()][1]
