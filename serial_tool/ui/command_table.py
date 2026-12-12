"""命令表的共享模型、单元格编辑和剪贴板操作。"""
from __future__ import annotations

from dataclasses import replace
from html import escape

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QHBoxLayout, QHeaderView, QSpinBox, QStyledItemDelegate,
    QTableView, QVBoxLayout, QWidget,
)

from serial_tool.config.schema import PageData, RowData
from serial_tool.core.checksum import display_names
from serial_tool.core.scheduler import SendItem
from serial_tool.ui.appearance import LIGHT, Theme

ROWS_PER_PAGE = 50
COL_IDX, COL_EN, COL_CMD, COL_COMMENT, COL_DELAY, COL_CRC, COL_ACT = range(7)
HEADERS = ("序号", "启用", "命令内容", "注释", "延时", "校验", "操作")
COLUMN_WIDTHS = (37, 37, 190, 110, 68, 84, 55)
MIN_COMMAND_WIDTH = 120
CRC_LABELS = {"inherit": "继承", **dict(display_names()), "none": "无校验"}


def resolve_text(text: str, page_hex: bool) -> tuple[str, bool]:
    stripped = text.lstrip()
    prefix = stripped[:4].upper()
    if prefix in ("HEX:", "ASC:"):
        return stripped[4:], prefix == "HEX:"
    return text, page_hex


def has_content(row: RowData) -> bool:
    return bool(row.data.strip() or row.comment.strip())


def _bounded_int(value, *, default: int = 0, maximum: int = 600000) -> int:
    try:
        return max(0, min(maximum, int(value)))
    except (ValueError, TypeError, OverflowError):
        return default


def page_with_slots(page: PageData) -> PageData:
    """将旧命令页的稀疏行号展开为 50 个可编辑位置。"""
    numbered = {}
    unnumbered = []
    for row in page.rows:
        number = _bounded_int(row.idx, maximum=ROWS_PER_PAGE + 1)
        if 1 <= number <= ROWS_PER_PAGE and number not in numbered:
            numbered[number] = row
        else:
            unnumbered.append(row)
    free = [i for i in range(1, ROWS_PER_PAGE + 1) if i not in numbered]
    numbered.update(zip(free, unnumbered))

    slots = [RowData(idx=i + 1) for i in range(ROWS_PER_PAGE)]
    for number, row in numbered.items():
        text = str(row.data or "")
        if row.is_hex and not page.default_hex and not text.lstrip().upper().startswith(("HEX:", "ASC:")):
            text = f"HEX:{text}"
        slots[number - 1] = replace(
            row, idx=number, data=text, comment=str(row.comment or ""),
            delay_ms=_bounded_int(row.delay_ms),
            crc=row.crc if row.crc in CRC_LABELS else "inherit",
            expect=str(row.expect or ""), expect_timeout_ms=_bounded_int(row.expect_timeout_ms, default=1000),
        )
    return PageData(page.name, slots, page.default_hex)


def snapshot_page(page: PageData) -> PageData:
    return PageData(
        page.name,
        [replace(row, idx=i + 1, is_hex=resolve_text(row.data, page.default_hex)[1])
         for i, row in enumerate(page.rows) if has_content(row)],
        page.default_hex,
    )


def send_item(page: PageData, index: int, *, require_enabled: bool = True) -> SendItem | None:
    row = page.rows[index]
    text, is_hex = resolve_text(row.data, page.default_hex)
    if not text.strip() or (require_enabled and not row.enabled):
        return None
    return SendItem(
        text=text, is_hex=is_hex, delay_ms=row.delay_ms, crc_mode=row.crc,
        expect=row.expect, expect_timeout_ms=row.expect_timeout_ms, comment=row.comment,
        source_index=index,
    )


class CommandModel(QAbstractTableModel):
    edited = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.page = page_with_slots(PageData())
        self._states: dict[int, str] = {}
        self._command_font = QFont("Consolas", QApplication.font().pointSize())
        self.set_theme(LIGHT)

    def set_page(self, page: PageData) -> None:
        self.beginResetModel()
        self.page = page
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802 (Qt)
        return 0 if parent.isValid() else len(self.page.rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802 (Qt)
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role):  # noqa: N802 (Qt)
        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                return HEADERS[section]
            if role == Qt.ItemDataRole.ToolTipRole:
                if section == COL_DELAY:
                    return "命令发送后等待的时间（毫秒）"
                if section in (COL_CMD, COL_COMMENT):
                    return "拖动「命令内容」与「注释」之间的分隔线调整宽度"
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        number, col = index.row(), index.column()
        row = self.page.rows[number]
        if role == Qt.ItemDataRole.DisplayRole:
            if col == COL_IDX:
                return number + 1
            if col == COL_CMD:
                return row.data
            if col == COL_COMMENT:
                return row.comment
            if col == COL_DELAY and row.delay_ms:
                return f"{row.delay_ms} ms"
            if col == COL_CRC and has_content(row):
                return CRC_LABELS[row.crc]
            if col == COL_ACT and row.data.strip():
                return "发送"
        elif role == Qt.ItemDataRole.EditRole:
            return {COL_CMD: row.data, COL_COMMENT: row.comment,
                    COL_DELAY: row.delay_ms, COL_CRC: row.crc}.get(col)
        elif role == Qt.ItemDataRole.CheckStateRole and col == COL_EN:
            return Qt.CheckState.Checked if row.enabled else Qt.CheckState.Unchecked
        elif role == Qt.ItemDataRole.TextAlignmentRole and col in (COL_IDX, COL_DELAY, COL_CRC, COL_ACT):
            return Qt.AlignmentFlag.AlignCenter
        elif role == Qt.ItemDataRole.FontRole and col == COL_CMD:
            return self._command_font
        elif role == Qt.ItemDataRole.BackgroundRole:
            return self._brushes.get(self._states.get(id(row)))
        elif role == Qt.ItemDataRole.ForegroundRole:
            if col == COL_ACT:
                return self._action_color
            if col == COL_IDX or (col == COL_CRC and row.crc == "inherit"):
                return self._muted_color
        elif role == Qt.ItemDataRole.ToolTipRole:
            if col in (COL_CMD, COL_COMMENT) and (value := row.data if col == COL_CMD else row.comment):
                return f"<qt>{escape(value)}</qt>"
            if col == COL_CRC:
                return CRC_LABELS[row.crc]
            if col == COL_ACT and row.data.strip():
                return "立即发送这条命令"
        return None

    def flags(self, index):
        flags = super().flags(index)
        if not index.isValid():
            return flags
        if index.column() == COL_EN:
            return flags | Qt.ItemFlag.ItemIsUserCheckable
        if index.column() in (COL_CMD, COL_COMMENT, COL_DELAY, COL_CRC):
            return flags | Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole) -> bool:  # noqa: N802 (Qt)
        if not index.isValid():
            return False
        number, col = index.row(), index.column()
        row = self.page.rows[number]
        if role == Qt.ItemDataRole.CheckStateRole and col == COL_EN:
            row.enabled = value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
        elif role != Qt.ItemDataRole.EditRole or not self._set_field(row, col, value):
            return False
        self._notify_edit(number, number)
        return True

    @staticmethod
    def _set_field(row: RowData, col: int, value) -> bool:
        if col == COL_CMD:
            row.data = str(value)
        elif col == COL_COMMENT:
            row.comment = str(value)
        elif col == COL_DELAY:
            row.delay_ms = _bounded_int(value)
        elif col == COL_CRC and value in CRC_LABELS:
            row.crc = value
        else:
            return False
        return True

    def paste_rows(self, first: int, column: int, rows: list[list[str]]) -> None:
        last = first
        for offset, cells in enumerate(rows[:ROWS_PER_PAGE - first]):
            last = first + offset
            for col, value in enumerate(cells, start=column):
                if col in (COL_CMD, COL_COMMENT, COL_DELAY):
                    self._set_field(self.page.rows[last], col, value)
        self._notify_edit(first, last)

    def swap_rows(self, first: int, second: int) -> None:
        rows = self.page.rows
        rows[first], rows[second] = rows[second], rows[first]
        self._notify_edit(min(first, second), max(first, second))

    def insert_slot(self, position: int) -> bool:
        rows = self.page.rows
        free = next((i for i in range(position, len(rows)) if not has_content(rows[i])), None)
        if free is None:
            return False
        self._states.pop(id(rows[free]), None)
        rows[position + 1:free + 1] = rows[position:free]
        rows[position] = RowData(idx=position + 1)
        self._notify_edit(position, free)
        return True

    def clear_rows(self, first: int, last: int) -> None:
        for index in range(first, last + 1):
            self._states.pop(id(self.page.rows[index]), None)
            self.page.rows[index] = RowData(idx=index + 1)
        self._notify_edit(first, last)

    def set_expect(self, index: int, expect: str, timeout_ms: int) -> None:
        row = self.page.rows[index]
        row.expect = expect
        row.expect_timeout_ms = timeout_ms
        self.edited.emit()

    def set_theme(self, theme: Theme) -> None:
        self._brushes = {
            state: QBrush(QColor(color))
            for state, color in (("run", theme.run_row), ("ok", theme.ok_row), ("fail", theme.fail_row))
        }
        self._action_color = QBrush(QColor(theme.focus))
        self._muted_color = QBrush(QColor(theme.muted))
        self._refresh(0, self.rowCount() - 1)

    def highlight(self, page: PageData, row: RowData, state: str) -> int | None:
        if page is not self.page:
            self._states[id(row)] = state
            return None
        for index, candidate in enumerate(page.rows):
            if candidate is row:
                self._states[id(row)] = state
                self._refresh(index, index)
                return index
        return None

    def clear_highlights(self) -> None:
        self._states.clear()
        self._refresh(0, self.rowCount() - 1)

    def _refresh(self, first: int, last: int) -> None:
        self.dataChanged.emit(self.index(first, 0), self.index(last, len(HEADERS) - 1))

    def _notify_edit(self, first: int, last: int) -> None:
        self._refresh(first, last)
        self.edited.emit()


class _CommandEditor(QStyledItemDelegate):
    advance = Signal()

    def createEditor(self, parent, option, index):  # noqa: N802 (Qt)
        if index.column() == COL_DELAY:
            editor = QSpinBox(parent)
            editor.setRange(0, 600000)
            return editor
        if index.column() == COL_CRC:
            editor = QComboBox(parent)
            for key, title in CRC_LABELS.items():
                editor.addItem(title, key)
            editor.activated.connect(lambda: self._submit(editor))
            return editor
        return super().createEditor(parent, option, index)

    def setEditorData(self, editor, index) -> None:  # noqa: N802 (Qt)
        if isinstance(editor, QComboBox):
            editor.setCurrentIndex(editor.findData(index.data(Qt.ItemDataRole.EditRole)))
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index) -> None:  # noqa: N802 (Qt)
        if isinstance(editor, QComboBox):
            model.setData(index, editor.currentData())
        else:
            super().setModelData(editor, model, index)

    def eventFilter(self, editor, event) -> bool:  # noqa: N802 (Qt)
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not isinstance(editor, QComboBox) or not editor.view().isVisible():
                self._submit(editor)
                self.advance.emit()
                return True
        return super().eventFilter(editor, event)

    def _submit(self, editor) -> None:
        self.commitData.emit(editor)
        self.closeEditor.emit(editor, QStyledItemDelegate.EndEditHint.NoHint)


class _ActionView(QTableView):
    """显示同一命令模型的操作列，独立于正文的横向滚动。"""

    def __init__(self, model: CommandModel, parent=None) -> None:
        super().__init__(parent)
        self.setModel(model)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setProperty("commandGridPart", True)
        self.setAccessibleName("命令操作")
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.setShowGrid(False)
        self.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(29)
        self.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        for col in range(COL_ACT):
            self.setColumnHidden(col, True)
        self.setColumnWidth(COL_ACT, COLUMN_WIDTHS[COL_ACT])
        self.setFixedWidth(COLUMN_WIDTHS[COL_ACT] + self.verticalScrollBar().sizeHint().width())

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().resizeEvent(event)
        self.setColumnWidth(COL_ACT, self.viewport().width())

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt)
        index = self.currentIndex()
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers() and index.column() == COL_ACT:
            self.clicked.emit(index)
            return
        super().keyPressEvent(event)


class CommandTable(QTableView):
    send_requested = Signal(int)

    def __init__(self, model: CommandModel, parent=None) -> None:
        super().__init__(parent)
        self._commands = model
        self.show_empty = False
        self.column_mode = "auto"
        self._fitted_width = 0
        self._fitting_text = False
        self._command_width: int | None = None
        self._editing_slot: int | None = None
        self.setModel(model)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setProperty("commandGridPart", True)
        self.setAccessibleName("命令列表")
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.setShowGrid(False)
        self.setMinimumHeight(112)
        self.setHorizontalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QTableView.EditTrigger.DoubleClicked | QTableView.EditTrigger.EditKeyPressed
                             | QTableView.EditTrigger.AnyKeyPressed)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(29)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(COL_CMD, QHeaderView.ResizeMode.Interactive)
        header.setMinimumSectionSize(35)
        for col, width in enumerate(COLUMN_WIDTHS):
            self.setColumnWidth(col, width)
        self.setColumnHidden(COL_ACT, True)
        header.sectionResized.connect(self._resize_command_column)

        self.action_view = _ActionView(model, parent)
        self.action_view.setSelectionModel(self.selectionModel())
        self.action_view.clicked.connect(self._handle_click)
        body_scroll = self.verticalScrollBar()
        action_scroll = self.action_view.verticalScrollBar()
        body_scroll.valueChanged.connect(action_scroll.setValue)
        action_scroll.valueChanged.connect(body_scroll.setValue)

        delegate = _CommandEditor(self)
        delegate.advance.connect(self._move_down)
        self.setItemDelegate(delegate)
        self.clicked.connect(self._handle_click)
        model.edited.connect(self.refresh_rows)

    def show_page(self, page: PageData) -> None:
        self._editing_slot = None
        self._commands.set_page(page)
        self.refresh_rows()
        self.scrollToTop()

    def set_column_mode(self, mode: str) -> None:
        if self.column_mode != mode:
            self.column_mode = mode
            self._fit_columns()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().resizeEvent(event)
        if self.width() != self._fitted_width:
            self._fit_columns()

    def _fit_columns(self) -> None:
        self._fitted_width = self.width()
        minimum_full_width = sum(COLUMN_WIDTHS[:COL_ACT])
        roomy = self.viewport().width() >= minimum_full_width
        details = self.column_mode == "full" or (self.column_mode == "auto" and roomy)
        for col in (COL_DELAY, COL_CRC):
            if self.isColumnHidden(col) == details:
                self.setColumnHidden(col, not details)
        self._fit_text_columns()

    def _resize_command_column(self, column: int, _old: int, width: int) -> None:
        if column == COL_CMD and not self._fitting_text:
            self._command_width = max(MIN_COMMAND_WIDTH, width)
            self._fit_text_columns()

    def _fit_text_columns(self) -> None:
        fixed = sum(self.columnWidth(col) for col in (COL_IDX, COL_EN, COL_DELAY, COL_CRC))
        text_space = self.viewport().width() - fixed
        min_comment = COLUMN_WIDTHS[COL_COMMENT]
        command = self._command_width
        if command is None:
            minimum = 150 if self.isColumnHidden(COL_DELAY) else COLUMN_WIDTHS[COL_CMD]
            command = max(minimum, round(text_space * 0.57))
        # 共同占满正文。窄窗口强制显示完整列时，保留文本宽度供横向滚动。
        if text_space >= MIN_COMMAND_WIDTH + min_comment:
            command = min(command, text_space - min_comment)
        self._fitting_text = True
        try:
            self.setColumnWidth(COL_CMD, command)
            self.setColumnWidth(COL_COMMENT, max(min_comment, text_space - command))
        finally:
            self._fitting_text = False

    def set_show_empty(self, enabled: bool) -> None:
        self.show_empty = enabled
        self.refresh_rows()

    def refresh_rows(self) -> None:
        used = {i for i, row in enumerate(self._commands.page.rows) if has_content(row)}
        if self._editing_slot in used:
            self._editing_slot = None
        empty_row = self._editing_slot
        if empty_row is None and not used:
            empty_row = 0
        for row in range(ROWS_PER_PAGE):
            hidden = not (self.show_empty or row in used or row == empty_row)
            if hidden != self.isRowHidden(row):
                self.setRowHidden(row, hidden)
            if hidden != self.action_view.isRowHidden(row):
                self.action_view.setRowHidden(row, hidden)

    def add_command(self) -> bool:
        rows = self._commands.page.rows
        last_used = max((i for i, row in enumerate(rows) if has_content(row)), default=-1)
        index = last_used + 1
        if index >= len(rows):
            index = next((i for i, row in enumerate(rows) if not has_content(row)), -1)
        if index < 0:
            return False
        self.edit_slot(index)
        return True

    def edit_slot(self, row: int) -> None:
        self._editing_slot = row
        self.refresh_rows()
        index = self._commands.index(row, COL_CMD)
        self.setCurrentIndex(index)
        self.setFocus()
        self.scrollTo(index)
        self.edit(index)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers():
            current = self.currentIndex()
            if current.isValid() and current.column() == COL_ACT:
                self._handle_click(current)
            else:
                self._move_down()
            return
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
        elif event.matches(QKeySequence.StandardKey.Paste):
            self.paste_selection()
        else:
            super().keyPressEvent(event)

    def _handle_click(self, index: QModelIndex) -> None:
        if index.column() == COL_ACT and index.data():
            self.send_requested.emit(index.row())

    def _move_down(self) -> None:
        current = self.currentIndex()
        if not current.isValid():
            return
        row = self.neighbor_row(current.row(), 1)
        if row is None and current.column() in (COL_CMD, COL_COMMENT) and current.row() + 1 < ROWS_PER_PAGE:
            row = current.row() + 1
            self._editing_slot = row
            self.refresh_rows()
        if row is not None:
            self.setCurrentIndex(self._commands.index(row, current.column()))

    def neighbor_row(self, row: int, step: int) -> int | None:
        end = self._commands.rowCount() if step > 0 else -1
        return next((i for i in range(row + step, end, step) if not self.isRowHidden(i)), None)

    def commit_edit(self) -> None:
        index = self.currentIndex()
        editor = self.indexWidget(index)
        if editor is not None and self.state() == QTableView.State.EditingState:
            self.commitData(editor)
            self.closeEditor(editor, QStyledItemDelegate.EndEditHint.NoHint)

    def copy_selection(self) -> None:
        indexes = self.selectedIndexes()
        if not indexes:
            return
        rows: dict[int, dict[int, str]] = {}
        for index in indexes:
            value = index.data(Qt.ItemDataRole.EditRole)
            if index.column() == COL_IDX:
                value = index.data()
            rows.setdefault(index.row(), {})[index.column()] = "" if value is None else str(value)
        first = min(index.column() for index in indexes)
        last = max(index.column() for index in indexes)
        lines = ["\t".join(rows[row].get(col, "") for col in range(first, last + 1)) for row in sorted(rows)]
        QApplication.clipboard().setText("\n".join(lines))

    def paste_selection(self) -> None:
        rows = [line.split("\t") for line in QApplication.clipboard().text().splitlines()]
        while rows and not any(cell.strip() for cell in rows[-1]):
            rows.pop()
        if rows:
            current = self.currentIndex()
            start_row = max(0, current.row())
            column = current.column() if current.column() in (COL_CMD, COL_COMMENT, COL_DELAY) else COL_CMD
            self._commands.paste_rows(start_row, column, rows)


class CommandGrid(QFrame):
    def __init__(self, model: CommandModel, parent=None) -> None:
        super().__init__(parent)
        self.setProperty("commandGrid", True)
        self.table = CommandTable(model, self)
        divider = QWidget(self)
        divider.setProperty("commandGridDivider", True)
        divider.setFixedWidth(1)

        actions = QVBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.addWidget(self.table.action_view)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.table, 1)
        layout.addWidget(divider)
        layout.addLayout(actions)

        horizontal = self.table.horizontalScrollBar()
        horizontal.rangeChanged.connect(
            lambda start, end: actions.setContentsMargins(0, 0, 0, horizontal.sizeHint().height() if end > start else 0)
        )
