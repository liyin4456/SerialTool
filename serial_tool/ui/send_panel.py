"""快速发送编辑器和发送选项。"""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QHBoxLayout, QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout,
)

from serial_tool.ui.appearance import label


class SendPanel(QFrame):
    send_clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setProperty("panel", True)
        self.chk_hex_send = QCheckBox("HEX 发送")
        self.chk_hex_send.setChecked(True)
        self.chk_crlf = QCheckBox("追加 CRLF")
        self.chk_crlf.setChecked(True)
        self.chk_crlf.setToolTip(
            "快速发送和命令表中的 ASCII 内容在校验后追加 \\r\\n。HEX 发送不受影响。"
        )
        self.chk_timed = QCheckBox("定时发送")
        self.spin_interval = QSpinBox()
        self.spin_interval.setRange(10, 600000)
        self.spin_interval.setValue(1000)
        self.spin_interval.setSuffix(" ms")
        self.spin_interval.setAccessibleName("定时发送间隔")
        self.chk_crc = QCheckBox("加校验")
        self.crc_combo = QComboBox()
        self.crc_combo.setAccessibleName("发送校验算法")
        self.btn_ext = QPushButton("更多")

        options = QHBoxLayout()
        options.setSpacing(8)
        options.addWidget(label("快速发送", "heading"))
        options.addSpacing(4)
        options.addWidget(self.chk_hex_send)
        options.addWidget(self.chk_crlf)
        options.addSpacing(8)
        options.addWidget(self.chk_crc)
        options.addWidget(self.crc_combo)
        options.addSpacing(8)
        options.addWidget(self.chk_timed)
        options.addWidget(self.spin_interval)
        options.addStretch(1)
        options.addWidget(self.btn_ext)

        self.send_edit = QPlainTextEdit()
        self.send_edit.setProperty("console", True)
        self.send_edit.setAccessibleName("发送内容")
        self._update_placeholder(True)
        self.btn_send = QPushButton("发送")
        self.btn_send.setProperty("role", "primary")
        self.btn_send.setMinimumWidth(104)
        self.btn_send.setToolTip("发送输入框中的内容（Ctrl+Enter）")

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.send_edit, 1)
        row.addWidget(self.btn_send)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 10)
        layout.setSpacing(8)
        layout.addLayout(options)
        layout.addLayout(row)
        self.set_console_font_size(10)
        self.chk_hex_send.toggled.connect(self._update_placeholder)
        self.btn_send.clicked.connect(self.send_clicked)

    def _update_placeholder(self, hex_mode: bool) -> None:
        hint = (
            "输入 HEX 字节，例如 A5 5A 00 1F"
            if hex_mode else "输入 ASCII 文本，支持 \\r、\\n、\\t、\\xHH 转义"
        )
        self.send_edit.setPlaceholderText(hint)

    def set_console_font_size(self, size: int) -> None:
        self.send_edit.setFont(QFont("Consolas", size))
        self.send_edit.setFixedHeight(max(58, 2 * self.send_edit.fontMetrics().lineSpacing() + 16))
        self.btn_send.setFixedHeight(self.send_edit.height())
