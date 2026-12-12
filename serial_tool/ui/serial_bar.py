"""顶部串口连接与参数。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from serial_tool.config.schema import SerialCfg
from serial_tool.ui.appearance import label, set_role

BAUD_ITEMS = (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1500000, 2000000)
PARITY_ITEMS = (("None", "N"), ("Odd", "O"), ("Even", "E"), ("Mark", "M"), ("Space", "S"))
STOPBITS_ITEMS = (("1", 1), ("1.5", 1.5), ("2", 2))
FLOW_ITEMS = (("无流控", "none"), ("RTS-CTS", "rtscts"), ("XON-XOFF", "xonxoff"))


class SerialBar(QFrame):
    open_clicked = Signal()
    refresh_clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.port_combo = QComboBox()
        self.port_combo.setAccessibleName("串口号")
        self.port_combo.setPlaceholderText("未检测到串口")
        self.port_combo.setMaxVisibleItems(9)
        self.port_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.port_combo.setMinimumWidth(156)
        self.port_combo.setMaximumWidth(460)
        self.port_combo.currentTextChanged.connect(self.port_combo.setToolTip)
        self.baud_combo = QComboBox()
        self.baud_combo.setAccessibleName("波特率")
        self.baud_combo.setEditable(True)
        self.baud_combo.setMinimumWidth(95)
        self.baud_combo.addItems([str(baud) for baud in BAUD_ITEMS])

        self._refresh = QPushButton("刷新")
        self._refresh.setToolTip("刷新可用串口")
        self._status = label("● 未连接", "idle")
        self._btn_open = QPushButton("打开串口")
        self._btn_open.setProperty("role", "primary")
        self._btn_open.setToolTip("打开或关闭串口（F5）")
        self._btn_open.setMinimumWidth(104)
        self._btn_more = QPushButton("串口参数")
        self._btn_more.setCheckable(True)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.port_combo, 1)
        row.addWidget(self._refresh)
        row.addSpacing(4)
        row.addWidget(QLabel("波特率"))
        row.addWidget(self.baud_combo)
        row.addWidget(self._btn_more)
        row.addStretch(1)
        row.addWidget(self._status)
        row.addWidget(self._btn_open)

        self.chk_rts = QCheckBox("RTS")
        self.chk_dtr = QCheckBox("DTR")
        self._bytesize = QComboBox()
        self._parity = QComboBox()
        self._stopbits = QComboBox()
        self._flow = QComboBox()
        for combo, items in (
            (self._bytesize, [(str(n), n) for n in range(5, 9)]),
            (self._parity, PARITY_ITEMS),
            (self._stopbits, STOPBITS_ITEMS),
            (self._flow, FLOW_ITEMS),
        ):
            for text, value in items:
                combo.addItem(text, value)

        self._advanced = QWidget()
        options = QHBoxLayout(self._advanced)
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(8)
        for name, combo in (
            ("数据位", self._bytesize), ("校验", self._parity),
            ("停止位", self._stopbits), ("流控", self._flow),
        ):
            caption = QLabel(name)
            caption.setBuddy(combo)
            options.addWidget(caption)
            options.addWidget(combo)
        options.addSpacing(12)
        options.addWidget(self.chk_rts)
        options.addWidget(self.chk_dtr)
        options.addStretch(1)
        self._advanced.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(row)
        layout.addWidget(self._advanced)
        self._btn_more.toggled.connect(self._advanced.setVisible)
        self._refresh.clicked.connect(self.refresh_clicked)
        self._btn_open.clicked.connect(self.open_clicked)
        self.apply_config(SerialCfg())

    def show_parameters(self) -> None:
        self._btn_more.setChecked(True)
        target = self._bytesize if self._bytesize.isEnabled() else self.chk_rts
        target.setFocus()

    def apply_config(self, config: SerialCfg) -> None:
        self.baud_combo.setCurrentText(str(config.baud))
        for combo, value in (
            (self._bytesize, config.bytesize), (self._parity, config.parity),
            (self._stopbits, config.stopbits), (self._flow, config.flow),
        ):
            combo.setCurrentIndex(max(0, combo.findData(value)))
        self.chk_rts.setChecked(config.rts)
        self.chk_dtr.setChecked(config.dtr)

    def config(self) -> SerialCfg:
        try:
            baud = int(self.baud_combo.currentText().strip())
        except ValueError:
            baud = 115200
        return SerialCfg(
            port=self.current_port(), baud=baud, bytesize=self._bytesize.currentData(),
            parity=self._parity.currentData(), stopbits=self._stopbits.currentData(),
            flow=self._flow.currentData(), rts=self.chk_rts.isChecked(), dtr=self.chk_dtr.isChecked(),
        )

    def set_open_state(self, opened: bool, *, connecting: bool = False) -> None:
        self._status.setText("● 连接中" if connecting else "● 已连接" if opened else "● 未连接")
        set_role(self._status, "online" if opened else "idle")
        self._btn_open.setText("取消连接" if connecting else "关闭串口" if opened else "打开串口")
        set_role(self._btn_open, "danger" if opened else "primary")
        for widget in (
            self.port_combo, self.baud_combo, self._bytesize, self._parity, self._stopbits, self._flow, self._refresh,
        ):
            widget.setEnabled(not (opened or connecting))
        self.chk_rts.setEnabled(not connecting)
        self.chk_dtr.setEnabled(not connecting)

    def fill_ports(self, ports: list[tuple[str, str]], keep: str) -> None:
        self.port_combo.clear()
        for device, display in ports:
            self.port_combo.addItem(display, device)
            self.port_combo.setItemData(self.port_combo.count() - 1, display, Qt.ItemDataRole.ToolTipRole)
        if ports:
            view = self.port_combo.view()
            width = view.sizeHintForColumn(0) + view.verticalScrollBar().sizeHint().width() + 2 * view.frameWidth()
            view.setMinimumWidth(min(540, width))
            self.port_combo.setCurrentIndex(max(0, self.port_combo.findData(keep)))

    def current_port(self) -> str:
        return self.port_combo.currentData() or ""
