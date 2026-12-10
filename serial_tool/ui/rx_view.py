"""接收显示区（B1-B8）：环形缓冲 + 节流追加 + 查找 + 导出。

- 每行 ``[HH:mm:ss.zzz]发→ / 收←``，毫秒三位，方向着色（B2）；
- 环形缓冲默认 5000 行（QPlainTextEdit.maximumBlockCount 自动丢最旧）；
- 只提供 ``append_packet``，由 UI 定时器批量调用——本控件自身不做任何线程操作。
"""
from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from serial_tool.core.framing import bytes_to_hex, bytes_to_text

__all__ = ["RxView", "fmt_ts"]


def fmt_ts(wall_ts: float) -> str:
    moment = _dt.datetime.fromtimestamp(wall_ts)
    return f"{moment.strftime('%H:%M:%S')}.{moment.microsecond // 1000:03d}"


class RxView(QWidget):
    dropped_changed = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._max_lines = 5000
        self._dropped = 0
        self._tx_color = "#5B7C99"
        self._rx_color = "#1F7A33"
        self._show_timestamp = True
        self._show_hex = True
        self._show_ascii = False
        self._encoding = "utf-8"

        self._text = QPlainTextEdit(self)
        self._text.setReadOnly(True)
        self._text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._text.setUndoRedoEnabled(False)
        self._text.setMaximumBlockCount(self._max_lines)
        self._text.setWordWrapMode(QTextOption.WrapMode.NoWrap)
        font = self._text.font()
        font.setFamily("Consolas")
        font.setPointSize(10)
        self._text.setFont(font)

        self._drop_label = QLabel("", self)
        self._drop_label.setStyleSheet("color:#B00020;")

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addStretch(1)
        top.addWidget(self._drop_label)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(top)
        lay.addWidget(self._text, 1)

    @property
    def editor(self) -> QPlainTextEdit:
        """底层编辑控件（查找器/测试用）。"""
        return self._text

    # -- 配置 -------------------------------------------------------------

    def apply_display(self, *, show_hex: bool, show_ascii: bool, timestamp: bool,
                      max_lines: int, encoding: str, tx_color: str, rx_color: str) -> None:
        self._show_hex = show_hex
        self._show_ascii = show_ascii
        self._show_timestamp = timestamp
        self._encoding = encoding
        self._tx_color = tx_color
        self._rx_color = rx_color
        if max_lines != self._max_lines:
            self._max_lines = max(100, int(max_lines))
            self._text.setMaximumBlockCount(self._max_lines)

    @property
    def dropped_lines(self) -> int:
        return self._dropped

    # -- 追加 -------------------------------------------------------------

    def append_packet(self, wall_ts: float, direction: str, data: bytes) -> None:
        """direction: ``TX`` / ``RX``。

        ASCII 模式按行拆分显示，**每行都带时间戳+方向前缀**（同一包内多行共用
        包到达时刻）；HEX / 双栏模式整包一行。
        """
        if direction == "TX":
            mark, color = "发→", self._tx_color
        else:
            mark, color = "收←", self._rx_color
        prefix = f"[{fmt_ts(wall_ts)}]{mark} " if self._show_timestamp else f"{mark} "
        dropped_now = 0
        for body in self._split_lines(data):
            html = f'<span style="color:{color};">{_escape(prefix + body)}</span>'
            before = self._text.document().blockCount()
            self._text.appendHtml(html)
            after = self._text.document().blockCount()
            if before >= self._max_lines and after >= self._max_lines:
                dropped_now += 1
        if dropped_now:
            self._dropped += dropped_now
            self._drop_label.setText(f"已丢弃 {self._dropped} 行")
            self.dropped_changed.emit(self._dropped)

    def _split_lines(self, data: bytes) -> list[str]:
        """按显示模式把一个包渲染成 1..N 行（不含行前缀）。"""
        hexs = bytes_to_hex(data)
        if self._show_hex and self._show_ascii:
            # 双栏：整包一行，ASCII 列转义换行避免拆行
            text = _escape_ctrl(bytes_to_text(data, self._encoding))
            text = text.replace("\r", "\\r").replace("\n", "\\n")
            return [f"{hexs} | {text}"]
        if self._show_hex:
            return [hexs]
        # 纯 ASCII：真实换行，每行一条（\r\n / \r\r\n / \r 都归一为一个换行）
        text = bytes_to_text(data, self._encoding)
        text = re.sub(r"\r+\n?", "\n", text)
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()  # 行末换行不产生空显示行
        return [_escape_ctrl(line) for line in lines] or [""]

    def clear(self) -> None:
        self._text.clear()
        self._dropped = 0
        self._drop_label.clear()
        self.dropped_changed.emit(0)

    # -- 导出（B7） --------------------------------------------------------

    def save_to(self, path: str | Path, mode: str, raw_log: list[tuple[float, str, bytes]] | None = None) -> None:
        """mode: txt / csv / bin。

        txt/csv 使用 ``raw_log``（收发全量记录）；bin 仅保存接收字节。
        """
        path = Path(path)
        if mode == "bin":
            blob = b"".join(data for _, direction, data in (raw_log or []) if direction == "RX")
            path.write_bytes(blob)
            return
        lines: list[str] = []
        if mode == "csv":
            lines.append("时间戳,方向,长度,HEX,ASCII")
        for wall_ts, direction, data in (raw_log or []):
            mark = "发→" if direction == "TX" else "收←"
            if mode == "csv":
                ascii_s = bytes_to_text(data, self._encoding).replace("\r", "\\r").replace("\n", "\\n")
                lines.append(f"{fmt_ts(wall_ts)},{mark},{len(data)},{bytes_to_hex(data)},{ascii_s}")
            else:
                prefix = f"[{fmt_ts(wall_ts)}]{mark} " if self._show_timestamp else f"{mark} "
                for body in self._split_lines(data):
                    lines.append(prefix + body)
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _escape_ctrl(text: str) -> str:
    """除 \\t 与换行外的控制字符显示为 \\xHH，避免不可见字符混入日志行。"""
    return _CTRL_RE.sub(lambda m: f"\\x{ord(m.group()):02X}", text)
