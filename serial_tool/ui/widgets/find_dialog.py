"""Notepad++ 风格查找对话框（模式化，可边看日志边找）。

功能：查找上一个/下一个、区分大小写、全词匹配、循环查找、正则表达式、
高亮所有匹配、匹配计数、会话内查找历史；Enter/F3 查找下一个，Shift+Enter/Shift+F3 上一个。
"""
from __future__ import annotations

from PySide6.QtCore import QRegularExpression, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut, QTextCursor, QTextDocument, QTextFormat
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

__all__ = ["FindDialog"]

MAX_HISTORY = 10
MAX_HIGHLIGHTS = 2000
ALL_COLOR = QColor(255, 243, 176)     # 浅黄：所有匹配
CUR_COLOR = QColor(255, 179, 102)     # 橙色：当前匹配


class FindDialog(QDialog):
    """挂在 RxView 上的查找器。"""

    def __init__(self, view, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._view = view
        self.setWindowTitle("查找")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
        self.setModal(False)

        self.find_edit = QComboBox()
        self.find_edit.setEditable(True)
        self.find_edit.setInsertPolicy(QComboBox.InsertPolicy.InsertAtTop)
        self.find_edit.setMinimumWidth(280)

        self.btn_next = QPushButton("查找下一个")
        self.btn_prev = QPushButton("查找上一个")

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("查找内容(N):"))
        row1.addWidget(self.find_edit, 1)
        row1.addWidget(self.btn_next)
        row1.addWidget(self.btn_prev)

        self.chk_case = QCheckBox("区分大小写")
        self.chk_word = QCheckBox("全词匹配")
        self.chk_wrap = QCheckBox("循环查找")
        self.chk_wrap.setChecked(True)
        self.chk_regex = QCheckBox("正则表达式")
        self.chk_highlight = QCheckBox("高亮所有匹配")
        self.chk_highlight.setChecked(True)

        self.btn_count = QPushButton("统计")
        self.btn_close = QPushButton("关闭")
        self.status = QLabel("输入内容后按 Enter 或 F3 查找")
        self.status.setProperty("role", "muted")

        row2 = QHBoxLayout()
        for chk in (self.chk_case, self.chk_word, self.chk_wrap, self.chk_regex, self.chk_highlight):
            row2.addWidget(chk)
        row2.addStretch(1)
        row2.addWidget(self.btn_count)
        row2.addWidget(self.btn_close)

        lay = QVBoxLayout(self)
        lay.addLayout(row1)
        lay.addLayout(row2)
        lay.addWidget(self.status)

        self.btn_next.clicked.connect(self.find_next)
        self.btn_prev.clicked.connect(self.find_prev)
        self.btn_count.clicked.connect(self.count_matches)
        self.btn_close.clicked.connect(self.hide)
        self.chk_highlight.toggled.connect(self._refresh_highlights)
        self.chk_regex.toggled.connect(self._on_regex_toggled)
        self.find_edit.lineEdit().returnPressed.connect(self.find_next)

        QShortcut(QKeySequence(Qt.Key.Key_F3), self, self.find_next)
        QShortcut(QKeySequence("Shift+F3"), self, self.find_prev)
        QShortcut(QKeySequence("Shift+Return"), self, self.find_prev)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self.hide)

        # 文本变化时（新收发数据）延迟刷新高亮，避免高频数据卡顿
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(500)
        self._refresh_timer.timeout.connect(self._refresh_highlights)
        self._view.editor.textChanged.connect(self._schedule_refresh)

    # -- 对外 -------------------------------------------------------------

    def open_at(self) -> None:
        """Ctrl+F：打开并全选输入框内容。"""
        self.show()
        self.raise_()
        self.find_edit.setFocus()
        self.find_edit.lineEdit().selectAll()

    def current_pattern(self):
        """返回 (查找目标, flags)；目标为 str 或 QRegularExpression。"""
        text = self.find_edit.currentText()
        flags = QTextDocument.FindFlag(0)
        if self.chk_case.isChecked():
            flags |= QTextDocument.FindFlag.FindCaseSensitively
        if self.chk_word.isChecked() and not self.chk_regex.isChecked():
            flags |= QTextDocument.FindFlag.FindWholeWords
        if self.chk_regex.isChecked():
            opts = QRegularExpression.PatternOption.NoPatternOption
            if not self.chk_case.isChecked():
                opts |= QRegularExpression.PatternOption.CaseInsensitiveOption
            return QRegularExpression(text, opts), flags
        return text, flags

    # -- 查找动作 ---------------------------------------------------------

    def _remember(self) -> str:
        text = self.find_edit.currentText()
        if not text:
            return ""
        index = self.find_edit.findText(text)
        if index >= 0:
            self.find_edit.removeItem(index)
        self.find_edit.insertItem(0, text)
        self.find_edit.setCurrentIndex(0)
        while self.find_edit.count() > MAX_HISTORY:
            self.find_edit.removeItem(self.find_edit.count() - 1)
        return text

    def find_next(self) -> None:
        self._find(forward=True)

    def find_prev(self) -> None:
        self._find(forward=False)

    def _find(self, forward: bool) -> None:
        text = self._remember()
        if not text:
            return
        target, flags = self.current_pattern()
        doc = self._view.editor.document()
        cursor = self._view.editor.textCursor()

        if not forward:
            # 从当前选区起点再往前找
            start = cursor.selectionStart() if cursor.hasSelection() else cursor.position()
            probe = QTextCursor(doc)
        else:
            start = cursor.selectionEnd() if cursor.hasSelection() else cursor.position()
            probe = QTextCursor(doc)
        probe.setPosition(start)
        if not forward:
            flags |= QTextDocument.FindFlag.FindBackward

        found = doc.find(target, probe, flags)
        wrapped = False
        if found.isNull() and self.chk_wrap.isChecked():
            # 循环：从另一端再找一次
            probe.setPosition(0 if forward else doc.characterCount() - 1)
            found = doc.find(target, probe, flags)
            wrapped = not found.isNull()
        if found.isNull():
            self.status.setText(f"找不到 “{text}”")
            self._refresh_highlights()
            return

        self._view.editor.setTextCursor(found)
        self._view.editor.ensureCursorVisible()
        total, index = self._count_with_index(found)
        prefix = "已到文档" + ("结尾" if forward else "开头") + "，从头继续 · " if wrapped else ""
        self.status.setText(f"{prefix}匹配 {index} / {total}")
        self._refresh_highlights(current=found)

    def count_matches(self) -> None:
        text = self._remember()
        if not text:
            return
        total, _ = self._count_with_index(None)
        if total:
            self.status.setText(f"共找到 {total} 处匹配")
        else:
            self.status.setText(f"找不到 “{text}”")
        self._refresh_highlights()

    def _count_with_index(self, current: QTextCursor | None) -> tuple[int, int]:
        """统计总匹配数；若给定 current，同时给出它是第几处（1 起）。"""
        target, flags = self.current_pattern()
        flags &= ~QTextDocument.FindFlag.FindBackward
        doc = self._view.editor.document()
        pos = QTextCursor(doc)
        total = 0
        index = 0
        cur_pos = current.position() if current is not None else -1
        while True:
            found = doc.find(target, pos, flags)
            if found.isNull():
                break
            total += 1
            if cur_pos >= 0 and found.selectionStart() <= cur_pos <= found.selectionEnd():
                index = total
            pos = found
            if total > 50000:
                break
        return total, index

    # -- 高亮 -------------------------------------------------------------

    def _schedule_refresh(self) -> None:
        if self.chk_highlight.isChecked() and self.find_edit.currentText():
            self._refresh_timer.start()

    def _on_regex_toggled(self, checked: bool) -> None:
        self.chk_word.setEnabled(not checked)
        self._refresh_highlights()

    def _refresh_highlights(self, current: QTextCursor | None = None) -> None:
        if current is None:
            cur = self._view.editor.textCursor()
            if cur.hasSelection():
                current = cur
        selections = []
        if self.chk_highlight.isChecked() and self.find_edit.currentText():
            target, flags = self.current_pattern()
            flags &= ~QTextDocument.FindFlag.FindBackward
            doc = self._view.editor.document()
            pos = QTextCursor(doc)
            while len(selections) < MAX_HIGHLIGHTS:
                found = doc.find(target, pos, flags)
                if found.isNull():
                    break
                sel = self._make_selection(found, ALL_COLOR)
                selections.append(sel)
                pos = found
        if current is not None and not current.isNull():
            selections.append(self._make_selection(current, CUR_COLOR))
        self._view.editor.setExtraSelections(selections)

    @staticmethod
    def _make_selection(cursor: QTextCursor, color: QColor):
        from PySide6.QtWidgets import QTextEdit

        sel = QTextEdit.ExtraSelection()
        sel.cursor = cursor
        sel.format.setBackground(color)
        sel.format.setForeground(QColor("#30271A"))
        sel.format.setProperty(QTextFormat.Property.FullWidthSelection, False)
        return sel

    def clear(self) -> None:
        self._view.editor.setExtraSelections([])
