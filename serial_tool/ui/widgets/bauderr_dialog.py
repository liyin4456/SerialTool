"""F3 波特率误差表：输入主频与目标波特率，列出常见分频误差。"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from PySide6.QtCore import Qt

__all__ = ["BaudErrorDialog"]

COMMON_BAUDS = [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1500000, 2000000]


class BaudErrorDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("波特率误差表（F3）")
        self.resize(560, 460)

        self._clock = QDoubleSpinBox()
        self._clock.setRange(0.1, 200.0)
        self._clock.setDecimals(3)
        self._clock.setValue(16.000)
        self._clock.setSuffix(" MHz")
        self._target = QComboBox()
        self._target.setEditable(True)
        for b in COMMON_BAUDS:
            self._target.addItem(str(b))
        self._target.setCurrentText("115200")
        self._div_mode = QComboBox()
        self._div_mode.addItem("16 分频（标准 UART）", 16)
        self._div_mode.addItem("8 分频", 8)

        head = QFormLayout()
        head.addRow("主频", self._clock)
        head.addRow("目标波特率", self._target)
        head.addRow("分频系数", self._div_mode)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(["波特率", "分频值(取整)", "实际波特率", "误差", "评价"])
        self._table.horizontalHeader().setStretchLastSection(True)

        btn = QPushButton("重新计算")
        close = QPushButton("关闭")
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(btn)
        row.addWidget(close)

        lay = QVBoxLayout(self)
        lay.addLayout(head)
        lay.addWidget(self._table, 1)
        lay.addLayout(row)

        btn.clicked.connect(self._calc)
        close.clicked.connect(self.accept)
        self._clock.valueChanged.connect(self._calc)
        self._target.currentTextChanged.connect(self._calc)
        self._div_mode.currentIndexChanged.connect(self._calc)
        self._calc()

    def _calc(self) -> None:
        try:
            target = int(float(self._target.currentText().strip()))
        except ValueError:
            return
        if target <= 0:
            return
        clock_hz = self._clock.value() * 1_000_000.0
        div_base = self._div_mode.currentData()
        bauds = COMMON_BAUDS if target in COMMON_BAUDS else [target] + COMMON_BAUDS
        self._table.setRowCount(len(bauds))
        for row, baud in enumerate(bauds):
            divisor = clock_hz / (div_base * baud)
            nearest = max(1, round(divisor))
            actual = clock_hz / (div_base * nearest)
            err = (actual - baud) / baud * 100.0
            comment = "合格（<±2%）" if abs(err) < 2.0 else ("偏大" if err > 0 else "偏小")
            if abs(err) >= 3.0:
                comment = "不可靠（≥±3%）"
            values = [str(baud), str(nearest), f"{actual:.2f}", f"{err:+.3f}%", comment]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 3:
                    item.setForeground(Qt.GlobalColor.darkGreen if abs(err) < 2.0 else Qt.GlobalColor.red)
                self._table.setItem(row, col, item)
