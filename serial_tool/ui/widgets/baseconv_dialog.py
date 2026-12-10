"""F2 进制转换：HEX/DEC/BIN/ASCII 互转。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFormLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from serial_tool.core.framing import bytes_to_hex, parse_hex

__all__ = ["BaseConvertDialog"]


class BaseConvertDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("进制转换（F2）")
        self.resize(520, 240)
        self._updating = False

        self._hex = QLineEdit()
        self._dec = QLineEdit()
        self._bin = QLineEdit()
        self._ascii = QLineEdit()
        for edit in (self._hex, self._dec, self._bin, self._ascii):
            edit.setClearButtonEnabled(True)

        form = QFormLayout()
        form.addRow(QLabel("HEX（空格分隔）"), self._hex)
        form.addRow(QLabel("DEC（十进制）"), self._dec)
        form.addRow(QLabel("BIN（二进制）"), self._bin)
        form.addRow(QLabel("ASCII / UTF-8"), self._ascii)

        btn_close = QPushButton("关闭")
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(btn_close, alignment=Qt.AlignmentFlag.AlignRight)

        self._hex.textChanged.connect(lambda: self._on_edit("hex"))
        self._dec.textChanged.connect(lambda: self._on_edit("dec"))
        self._bin.textChanged.connect(lambda: self._on_edit("bin"))
        self._ascii.textChanged.connect(lambda: self._on_edit("ascii"))
        btn_close.clicked.connect(self.accept)

    def _on_edit(self, source: str) -> None:
        if self._updating:
            return
        self._updating = True
        try:
            if source == "hex":
                text = self._hex.text().strip()
                if not text:
                    self._dec.clear()
                    self._bin.clear()
                    self._ascii.clear()
                    return
                data = parse_hex(text)
            elif source == "dec":
                data = _dec_to_bytes(self._dec.text().strip())
            elif source == "bin":
                data = _bin_to_bytes(self._bin.text().strip())
            else:
                data = self._ascii.text().encode("utf-8")
                self._hex.setText(bytes_to_hex(data))
                self._dec.setText(str(int.from_bytes(data, "big")) if data else "0")
                self._bin.setText(" ".join(f"{b:08b}" for b in data))
                return

            self._hex.setText(bytes_to_hex(data))
            self._dec.setText(str(int.from_bytes(data, "big")) if data else "0")
            self._bin.setText(" ".join(f"{b:08b}" for b in data))
            self._ascii.setText(data.decode("utf-8", errors="replace"))
        except ValueError:
            # 输入中间态不弹窗，仅留空冲突字段
            if source == "dec":
                self._hex.setText("")
            elif source == "bin":
                self._hex.setText("")
        finally:
            self._updating = False


def _dec_to_bytes(text: str) -> bytes:
    parts = [p for p in text.replace(",", " ").split() if p]
    if not parts:
        return b""
    if len(parts) == 1:
        value = int(parts[0], 10)
        length = max(1, (value.bit_length() + 7) // 8)
        return value.to_bytes(length, "big")
    return bytes(int(p, 10) & 0xFF for p in parts)


def _bin_to_bytes(text: str) -> bytes:
    cleaned = text.replace(" ", "")
    if not cleaned:
        return b""
    if len(cleaned) % 8:
        raise ValueError("二进制长度必须是 8 的倍数")
    return bytes(int(cleaned[i : i + 8], 2) for i in range(0, len(cleaned), 8))
