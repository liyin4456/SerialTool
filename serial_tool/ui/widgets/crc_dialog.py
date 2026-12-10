"""F1 CRC 计算器：输入 HEX，选算法/范围，输出 CRC，可一键填入发送框。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from serial_tool.core import checksum
from serial_tool.core.framing import HexParseError, bytes_to_hex, parse_hex

__all__ = ["CrcCalculatorDialog"]


class CrcCalculatorDialog(QDialog):
    fill_send_box = Signal(str)  # 发出待追加的 HEX 字符串

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("CRC 计算器（F1）")
        self.resize(560, 320)

        self._input = QLineEdit()
        self._input.setPlaceholderText("输入 HEX，如 A5 5A 00 1F（空格/换行/- 可忽略）")
        self._algo = QComboBox()
        for name, display in checksum.display_names():
            self._algo.addItem(display, name)
        self._algo.setCurrentIndex(1)  # 默认 MODBUS CRC16（0 是 None）

        self._lo_first = QCheckBox("低字节先发")
        self._lo_first.setChecked(True)
        self._scope = QComboBox()
        self._scope.addItem("全部字节", "all")
        self._scope.addItem("跳过前 N 字节", "skip_n")
        self._skip_n = QSpinBox()
        self._skip_n.setRange(0, 4096)

        self._out_hex = QLineEdit()
        self._out_hex.setReadOnly(True)
        self._out_dec = QLineEdit()
        self._out_dec.setReadOnly(True)
        self._out_frame = QLineEdit()
        self._out_frame.setReadOnly(True)

        form = QFormLayout()
        form.addRow("输入数据", self._input)
        form.addRow("算法", self._algo)
        form.addRow("字节序", self._lo_first)
        row = QHBoxLayout()
        row.addWidget(self._scope)
        row.addWidget(QLabel("N="))
        row.addWidget(self._skip_n)
        row.addStretch(1)
        form.addRow("计算范围", row)
        form.addRow("CRC（HEX）", self._out_hex)
        form.addRow("CRC（DEC）", self._out_dec)
        form.addRow("完整帧", self._out_frame)

        self._btn_calc = QPushButton("计算")
        self._btn_fill = QPushButton("填入发送框")
        self._btn_close = QPushButton("关闭")
        btns = QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(self._btn_calc)
        btns.addWidget(self._btn_fill)
        btns.addWidget(self._btn_close)

        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addLayout(btns)

        self._btn_calc.clicked.connect(self._calc)
        self._btn_fill.clicked.connect(self._fill)
        self._btn_close.clicked.connect(self.reject)
        self._input.returnPressed.connect(self._calc)

    def _calc(self) -> bool:
        try:
            data = parse_hex(self._input.text())
        except HexParseError as exc:
            QMessageBox.warning(self, "输入非法", str(exc))
            return False
        if not data:
            QMessageBox.warning(self, "输入为空", "请先输入 HEX 数据。")
            return False
        name = self._algo.currentData()
        scope = self._scope.currentData()
        try:
            payload = checksum.select_scope(data, scope, self._skip_n.value())
            crc_bytes = checksum.compute(name, payload, lo_first=self._lo_first.isChecked())
        except checksum.ChecksumError as exc:
            QMessageBox.warning(self, "计算失败", str(exc))
            return False
        self._out_hex.setText(bytes_to_hex(crc_bytes))
        self._out_dec.setText(str(int.from_bytes(crc_bytes, "little")) if crc_bytes else "0")
        self._out_frame.setText(bytes_to_hex(data + crc_bytes))
        return True

    def _fill(self) -> None:
        if not self._calc():
            return
        crc_bytes = parse_hex(self._out_hex.text().replace(" ", ""))
        self.fill_send_box.emit(bytes_to_hex(crc_bytes))
        self.accept()
