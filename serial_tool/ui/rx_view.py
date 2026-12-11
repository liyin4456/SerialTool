"""接收显示区（B1-B8）：环形缓冲 + 节流追加 + 查找 + 导出。

- 每行 ``[HH:mm:ss.zzz]发→ / 收←``，毫秒三位，方向着色（B2）；
- 环形缓冲默认 5000 行（QPlainTextEdit.maximumBlockCount 自动丢最旧）；
- 只提供 ``append_packet``，由 UI 定时器批量调用——本控件自身不做任何线程操作。
"""
from __future__ import annotations

import datetime as _dt
import re
from collections import deque
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextBlock, QTextCursor, QTextOption
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from serial_tool.core.framing import bytes_to_hex, bytes_to_text
from serial_tool.ui.appearance import label

__all__ = ["RxView", "fmt_ts"]


def fmt_ts(wall_ts: float) -> str:
    moment = _dt.datetime.fromtimestamp(wall_ts)
    return f"{moment.strftime('%H:%M:%S')}.{moment.microsecond // 1000:03d}"


class _DirectionHighlighter(QSyntaxHighlighter):
    """先更新当前视口，再分批更新历史记录，保留查找选区和滚动位置。"""

    def __init__(self, editor: QPlainTextEdit) -> None:
        super().__init__(editor.document())
        self._editor = editor
        self._tx = QColor("#5B7C99")
        self._rx = QColor("#1F7A33")
        self._pending = QTextBlock()
        self._timer = QTimer(self)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._recolor_batch)
        editor.verticalScrollBar().valueChanged.connect(self._recolor_visible)

    def highlightBlock(self, text: str) -> None:  # noqa: N802 (Qt)
        if text:
            offset = 14 if text.startswith("[") else 0
            color = self._tx if text.startswith("发→", offset) else self._rx
            self.setFormat(0, self.currentBlock().length() - 1, color)

    def set_colors(self, tx: str, rx: str) -> None:
        colors = QColor(tx), QColor(rx)
        if colors == (self._tx, self._rx):
            return
        self._tx, self._rx = colors
        if not self.document().isEmpty():
            self._pending = self.document().lastBlock()
            self._recolor_visible()
            self._timer.start()

    def _recolor_visible(self) -> None:
        if not self._pending.isValid():
            return
        block = self._editor.firstVisibleBlock()
        bottom = self._editor.viewport().height() - self._editor.contentOffset().y()
        while block.isValid() and self._editor.blockBoundingGeometry(block).top() < bottom:
            self.rehighlightBlock(block)
            block = block.next()

    def _recolor_batch(self) -> None:
        deadline = perf_counter() + 0.004
        while self._pending.isValid() and perf_counter() < deadline:
            block = self._pending
            self._pending = block.previous()
            self.rehighlightBlock(block)
        if not self._pending.isValid():
            self._timer.stop()


class RxView(QFrame):
    dropped_changed = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setProperty("panel", True)
        self.setMinimumWidth(390)
        self._max_lines = 5000
        self._dropped = 0
        self._show_timestamp = True
        self._show_hex = True
        self._show_ascii = False
        self._encoding = "utf-8"
        self._packets: deque[tuple[float, str, bytes]] = deque()

        self.find_button = QPushButton("查找")
        self.find_button.setToolTip("查找收发记录（Ctrl+F）")
        self.clear_button = QPushButton("清空")
        self.clear_button.setToolTip("清空显示区（Ctrl+L）")
        self.save_button = QPushButton("导出…")
        self.save_button.setToolTip("导出为文本、CSV 或接收二进制")
        header = QHBoxLayout()
        header.setSpacing(6)
        header.addWidget(label("收发记录", "heading"))
        header.addStretch(1)
        header.addWidget(self.find_button)
        header.addWidget(self.clear_button)
        header.addWidget(self.save_button)

        self.format_combo = QComboBox()
        self.format_combo.setAccessibleName("收发显示格式")
        self.format_combo.addItem("HEX", "hex")
        self.format_combo.addItem("ASCII", "ascii")
        self.format_combo.addItem("HEX + ASCII", "dual")
        self.chk_timestamp = QCheckBox("时间戳")
        self.chk_timestamp.setChecked(True)
        self.chk_follow = QCheckBox("自动滚动")
        self.chk_follow.setChecked(True)
        self.chk_follow.toggled.connect(self._follow_changed)
        self.chk_log_file = QCheckBox("写入日志")
        self.chk_log_file.setToolTip("将当前会话的收发数据写入日志文件")

        self._text = QPlainTextEdit(self)
        self._text.setProperty("console", True)
        self._text.setAccessibleName("收发记录")
        self._text.setPlaceholderText("串口打开后，收发数据会显示在这里。")
        self._text.setReadOnly(True)
        self._text.setUndoRedoEnabled(False)
        self._text.setMaximumBlockCount(self._max_lines)
        self._text.setTabChangesFocus(True)
        self._text.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self._highlighter = _DirectionHighlighter(self._text)
        self.set_console_options(10, False, True)

        options = QHBoxLayout()
        options.setSpacing(10)
        options.addWidget(self.format_combo)
        options.addWidget(self.chk_timestamp)
        options.addWidget(self.chk_follow)
        options.addStretch(1)
        options.addWidget(self.chk_log_file)
        self._drop_label = label("", "warning")
        self._drop_label.hide()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)
        lay.addLayout(header)
        lay.addLayout(options)
        lay.addWidget(self._text, 1)
        lay.addWidget(self._drop_label)

    @property
    def editor(self) -> QPlainTextEdit:
        """底层编辑控件（查找器/测试用）。"""
        return self._text

    # -- 配置 -------------------------------------------------------------

    def apply_display(self, *, show_hex: bool, show_ascii: bool, timestamp: bool,
                      max_lines: int, encoding: str, tx_color: str, rx_color: str) -> None:
        max_lines = max(100, min(200000, max_lines))
        self._highlighter.set_colors(tx_color, rx_color)
        old = self._show_hex, self._show_ascii, self._show_timestamp, self._encoding, self._max_lines
        if old == (show_hex, show_ascii, timestamp, encoding, max_lines):
            return
        self._show_hex = show_hex
        self._show_ascii = show_ascii
        self._show_timestamp = timestamp
        self._encoding = encoding
        self._max_lines = max_lines
        self._text.setMaximumBlockCount(max_lines)
        self._trim_packets()
        self._render_recent()

    def set_console_options(self, font_size: int, wrap: bool, follow: bool) -> None:
        if self._text.font().family() != "Consolas" or self._text.font().pointSize() != font_size:
            self._text.setFont(QFont("Consolas", font_size))
        mode = QPlainTextEdit.LineWrapMode.WidgetWidth if wrap else QPlainTextEdit.LineWrapMode.NoWrap
        if self._text.lineWrapMode() != mode:
            self._text.setLineWrapMode(mode)
        self.chk_follow.setChecked(follow)

    def _follow_changed(self, follow: bool) -> None:
        if follow:
            scroll = self._text.verticalScrollBar()
            scroll.setValue(scroll.maximum())

    @property
    def dropped_lines(self) -> int:
        return self._dropped

    # -- 追加 -------------------------------------------------------------

    def append_packet(self, wall_ts: float, direction: str, data: bytes) -> None:
        """direction: ``TX`` / ``RX``。

        ASCII 模式按行拆分显示，**每行都带时间戳+方向前缀**（同一包内多行共用
        包到达时刻）；HEX / 双栏模式整包一行。
        """
        self._packets.append((wall_ts, direction, data))
        self._trim_packets()
        scroll = self._text.verticalScrollBar()
        position = scroll.value()
        doc = self._text.document()
        before = 0 if doc.isEmpty() else doc.blockCount()
        lines = self._split_lines(data)
        cursor = QTextCursor(doc)
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.beginEditBlock()
        self._insert_lines(cursor, wall_ts, direction, lines[-self._max_lines:])
        cursor.endEditBlock()
        dropped_now = max(0, before + len(lines) - self._max_lines)
        if self.chk_follow.isChecked():
            scroll.setValue(scroll.maximum())
        else:
            scroll.setValue(position - dropped_now)
        if dropped_now:
            self._dropped += dropped_now
            self._drop_label.setText(f"已丢弃 {self._dropped} 行")
            self._drop_label.show()
            self.dropped_changed.emit(self._dropped)

    def _trim_packets(self) -> None:
        while len(self._packets) > self._max_lines:
            self._packets.popleft()

    def _insert_lines(self, cursor: QTextCursor, wall_ts: float, direction: str, lines: list[str]) -> None:
        mark = "发→" if direction == "TX" else "收←"
        prefix = f"[{fmt_ts(wall_ts)}]{mark} " if self._show_timestamp else f"{mark} "
        for body in lines:
            if cursor.position():
                cursor.insertBlock()
            cursor.insertText(prefix + body)

    def _render_recent(self) -> None:
        remaining = self._max_lines
        recent: list[tuple[float, str, list[str]]] = []
        for wall_ts, direction, data in reversed(self._packets):
            lines = self._split_lines(data)[-remaining:]
            recent.append((wall_ts, direction, lines))
            remaining -= len(lines)
            if not remaining:
                break

        scroll = self._text.verticalScrollBar()
        position = scroll.value()
        self._text.clear()
        cursor = QTextCursor(self._text.document())
        cursor.beginEditBlock()
        for wall_ts, direction, lines in reversed(recent):
            self._insert_lines(cursor, wall_ts, direction, lines)
        cursor.endEditBlock()
        scroll.setValue(scroll.maximum() if self.chk_follow.isChecked() else position)

    def _split_lines(self, data: bytes) -> list[str]:
        """按显示模式把一个包渲染成 1..N 行（不含行前缀）。"""
        if self._show_hex and self._show_ascii:
            # 双栏：整包一行，ASCII 列转义换行避免拆行
            text = _escape_ctrl(bytes_to_text(data, self._encoding))
            text = text.replace("\r", "\\r").replace("\n", "\\n")
            return [f"{bytes_to_hex(data)} | {text}"]
        if self._show_hex:
            return [bytes_to_hex(data)]
        # 纯 ASCII：真实换行，每行一条（\r\n / \r\r\n / \r 都归一为一个换行）
        text = bytes_to_text(data, self._encoding)
        text = re.sub(r"\r+\n?", "\n", text)
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()  # 行末换行不产生空显示行
        return [_escape_ctrl(line) for line in lines] or [""]

    def clear(self) -> None:
        self._packets.clear()
        self._text.clear()
        self._dropped = 0
        self._drop_label.hide()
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


_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _escape_ctrl(text: str) -> str:
    """除 \\t 与换行外的控制字符显示为 \\xHH，避免不可见字符混入日志行。"""
    return _CTRL_RE.sub(lambda m: f"\\x{ord(m.group()):02X}", text)
