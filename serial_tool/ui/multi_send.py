"""多条字符串发送面板（D1–D12）：分页命令表 + 批量/循环执行入口。

- 每页固定 50 行（D1），页数不限；页签末尾常驻 ``+`` 新建页；
- 表格列（D2）：序号 | 启用 | 命令内容 | 注释 | 延时(ms) | 校验 | 操作；
- 行内 HEX 标识：命令内容以 ``HEX:`` / ``ASC:`` 开头即指定该行解释方式，
  否则继承"本页HEX"开关（D5）；JSON 的 is_hex 字段即解析结果；
- 双击单元格编辑，Enter 提交并下移，支持 Excel 多行多列粘贴（D3）。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from serial_tool.config.schema import PageData, RowData
from serial_tool.core.checksum import display_names as crc_display_names
from serial_tool.core.scheduler import (
    POLICY_ABORT,
    POLICY_RETRY,
    POLICY_SKIP,
    RunConfig,
    SendItem,
)

__all__ = ["MultiSendPanel"]

ROWS_PER_PAGE = 50
COL_IDX, COL_EN, COL_CMD, COL_COMMENT, COL_DELAY, COL_CRC, COL_ACT = range(7)
HEADERS = ["序号", "启用", "命令内容", "注释", "延时(ms)", "校验", "操作"]
NEW_TAB = "＋"


def resolve_text(text: str, page_hex: bool) -> tuple[str, bool]:
    """解析行内 HEX 标识；返回 (纯命令文本, is_hex)。"""
    stripped = text.lstrip()
    upper = stripped.upper()
    if upper.startswith("HEX:"):
        return stripped[4:], True
    if upper.startswith("ASC:"):
        return stripped[4:], False
    return text, page_hex


class CommandTable(QTableWidget):
    """50 行命令表：Enter 提交并下移、Ctrl+C/V 多单元格、右键行操作。"""

    edited = Signal()

    def __init__(self, page: "PageWidget", parent=None) -> None:
        super().__init__(ROWS_PER_PAGE, len(HEADERS), parent)
        self._page = page
        self.setHorizontalHeaderLabels(HEADERS)
        self.verticalHeader().setVisible(False)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
        self.setEditTriggers(
            QTableWidget.EditTrigger.DoubleClicked
            | QTableWidget.EditTrigger.EditKeyPressed
            | QTableWidget.EditTrigger.SelectedClicked
        )
        self.setRowHeight_for_all()
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        header.setMinimumSectionSize(36)
        self.setColumnWidth(COL_IDX, 40)
        self.setColumnWidth(COL_EN, 36)
        self.setColumnWidth(COL_CMD, 220)
        self.setColumnWidth(COL_COMMENT, 140)
        self.setColumnWidth(COL_DELAY, 64)
        self.setColumnWidth(COL_CRC, 110)
        self.setColumnWidth(COL_ACT, 72)

        for row in range(ROWS_PER_PAGE):
            self._init_row(row)

        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)
        self.itemChanged.connect(lambda _item: self.edited.emit())

    def setRowHeight_for_all(self) -> None:
        for row in range(ROWS_PER_PAGE):
            self.setRowHeight(row, 22)

    def _init_row(self, row: int) -> None:
        idx_item = QTableWidgetItem(str(row + 1))
        idx_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        idx_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setItem(row, COL_IDX, idx_item)

        en_item = QTableWidgetItem()
        en_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        en_item.setCheckState(Qt.CheckState.Checked)
        en_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setItem(row, COL_EN, en_item)

        self.setItem(row, COL_CMD, QTableWidgetItem(""))
        self.setItem(row, COL_COMMENT, QTableWidgetItem(""))

        delay_item = QTableWidgetItem("0")
        delay_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setItem(row, COL_DELAY, delay_item)

        combo = QComboBox(self)
        combo.addItem("继承", "inherit")
        for name, display in crc_display_names():
            if name != "none":
                combo.addItem(display, name)
        self.setCellWidget(row, COL_CRC, combo)

        act = QWidget(self)
        lay = QHBoxLayout(act)
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(2)
        btn_send = QPushButton("发")
        btn_send.setFixedHeight(18)
        btn_send.clicked.connect(lambda _=False, r=row: self._page.send_row(r))
        btn_del = QPushButton("删")
        btn_del.setFixedHeight(18)
        btn_del.clicked.connect(lambda _=False, r=row: self.clear_row(r))
        lay.addWidget(btn_send)
        lay.addWidget(btn_del)
        self.setCellWidget(row, COL_ACT, act)

    # -- 键盘：Enter 提交并下移（D3） -------------------------------------

    def openEditor(self, editor, option, index) -> None:  # noqa: N802 (Qt 命名)
        super().openEditor(editor, option, index)
        if editor is not None:
            editor.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt 命名)
        if event.type() == QEvent.Type.KeyPress and event.key() in (
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
        ):
            self._move_down()
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._move_down()
            return
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            self.paste_selection()
            return
        super().keyPressEvent(event)

    def _move_down(self) -> None:
        row, col = self.currentRow(), self.currentColumn()
        if row < 0:
            return
        if row < self.rowCount() - 1:
            self.setCurrentCell(row + 1, col)
            self.setFocus()

    # -- 复制 / 粘贴（Excel 兼容，D3） ------------------------------------

    def copy_selection(self) -> None:
        indexes = sorted(self.selectedIndexes(), key=lambda i: (i.row(), i.column()))
        if not indexes:
            return
        rows = {}
        for index in indexes:
            item = self.item(index.row(), index.column())
            rows.setdefault(index.row(), {})[index.column()] = item.text() if item else ""
        min_col = min(min(cols) for cols in rows.values())
        max_col = max(max(cols) for cols in rows.values())
        lines = []
        for r in sorted(rows):
            cells = [rows[r].get(c, "") for c in range(min_col, max_col + 1)]
            lines.append("\t".join(cells))
        QApplication.clipboard().setText("\n".join(lines))

    def paste_selection(self) -> None:
        text = QApplication.clipboard().text()
        if not text:
            return
        rows = [line.split("\t") for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        while rows and not any(cell.strip() for cell in rows[-1]):
            rows.pop()
        if not rows:
            return
        start_row = max(0, self.currentRow())
        start_col = max(0, self.currentColumn())
        for r_off, cells in enumerate(rows):
            r = start_row + r_off
            if r >= self.rowCount():
                break
            for c_off, value in enumerate(cells):
                c = start_col + c_off
                if c == COL_IDX or c == COL_EN or c == COL_ACT:
                    continue
                if c == COL_CRC:
                    continue
                if c >= self.columnCount():
                    break
                item = self.item(r, c)
                if item is None:
                    item = QTableWidgetItem()
                    self.setItem(r, c, item)
                item.setText(value)

    # -- 行操作 -----------------------------------------------------------

    def clear_row(self, row: int) -> None:
        for col in (COL_CMD, COL_COMMENT):
            item = self.item(row, col)
            if item:
                item.setText("")
        self.item(row, COL_DELAY).setText("0")
        self.item(row, COL_EN).setCheckState(Qt.CheckState.Checked)
        combo = self.cellWidget(row, COL_CRC)
        if isinstance(combo, QComboBox):
            combo.setCurrentIndex(0)
        self._page.clear_meta(row)

    def clear_all(self) -> None:
        for row in range(self.rowCount()):
            self.clear_row(row)

    def _context_menu(self, pos: QPoint) -> None:
        row = self.rowAt(pos.y())
        if row < 0:
            row = self.currentRow()
        menu = QMenu(self)
        act_up = menu.addAction("上移")
        act_down = menu.addAction("下移")
        act_ins = menu.addAction("插入空行")
        act_del = menu.addAction("删除行（清空）")
        menu.addSeparator()
        act_expect = menu.addAction("应答设置…")
        menu.addSeparator()
        act_clear = menu.addAction("清空本页")
        chosen = menu.exec(self.viewport().mapToGlobal(pos))
        if chosen is None or row < 0:
            if chosen is act_clear:
                self.clear_all()
            return
        if chosen is act_up and row > 0:
            self._swap_rows(row, row - 1)
        elif chosen is act_down and row < self.rowCount() - 1:
            self._swap_rows(row, row + 1)
        elif chosen is act_ins:
            self._insert_row(row)
        elif chosen is act_del:
            self.clear_row(row)
        elif chosen is act_expect:
            self._page.edit_expect(row)
        elif chosen is act_clear:
            self.clear_all()

    def _swap_rows(self, a: int, b: int) -> None:
        for col in (COL_EN, COL_CMD, COL_COMMENT, COL_DELAY):
            ia, ib = self.item(a, col), self.item(b, col)
            if col == COL_EN:
                sa, sb = ia.checkState(), ib.checkState()
                ia.setCheckState(sb)
                ib.setCheckState(sa)
            else:
                ta, tb = ia.text(), ib.text()
                ia.setText(tb)
                ib.setText(ta)
        ca, cb = self.cellWidget(a, COL_CRC), self.cellWidget(b, COL_CRC)
        if isinstance(ca, QComboBox) and isinstance(cb, QComboBox):
            ia, ib = ca.currentIndex(), cb.currentIndex()
            ca.setCurrentIndex(ib)
            cb.setCurrentIndex(ia)
        self._page.swap_meta(a, b)

    def _insert_row(self, at: int) -> None:
        for row in range(self.rowCount() - 1, at, -1):
            self._copy_row(row - 1, row)
        self.clear_row(at)


    def _copy_row(self, src: int, dst: int) -> None:
        for col in (COL_EN, COL_CMD, COL_COMMENT, COL_DELAY):
            si, di = self.item(src, col), self.item(dst, col)
            if col == COL_EN:
                di.setCheckState(si.checkState())
            else:
                di.setText(si.text())
        sc = self.cellWidget(src, COL_CRC)
        dc = self.cellWidget(dst, COL_CRC)
        if isinstance(sc, QComboBox) and isinstance(dc, QComboBox):
            dc.setCurrentIndex(sc.currentIndex())
        self._page.copy_meta(src, dst)


class _ExpectDialog(QDialog):
    def __init__(self, expect: str, timeout_ms: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("应答设置")
        self._expect = QLineEdit(expect)
        self._expect.setPlaceholderText("留空=不等待；ANY=任意数据返回；否则为期望 HEX 前缀，如 01 02")
        self._timeout = QSpinBox()
        self._timeout.setRange(1, 600000)
        self._timeout.setValue(timeout_ms)
        self._timeout.setSuffix(" ms")
        form = QFormLayout(self)
        form.addRow("期望应答", self._expect)
        form.addRow("超时", self._timeout)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self) -> tuple[str, int]:
        return self._expect.text().strip(), self._timeout.value()


class PageWidget(QWidget):
    """一页 50 行命令表 + 本页HEX 开关。"""

    changed = Signal()
    send_one = Signal(object)  # SendItem：行内「发」按钮

    def __init__(self, name: str, parent=None) -> None:
        super().__init__(parent)
        self.page_name = name
        self._meta: list[dict] = [{} for _ in range(ROWS_PER_PAGE)]
        self.table = CommandTable(self)
        self.hex_check = QCheckBox("本页HEX（未加前缀的行按 HEX 解释）")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.hex_check)
        self.table.edited.connect(self.changed)
        self.hex_check.toggled.connect(lambda _v: self.changed.emit())

    # -- meta（应答设置等行级扩展字段） -------------------------------------

    def clear_meta(self, row: int) -> None:
        self._meta[row] = {}

    def swap_meta(self, a: int, b: int) -> None:
        self._meta[a], self._meta[b] = self._meta[b], self._meta[a]

    def copy_meta(self, src: int, dst: int) -> None:
        self._meta[dst] = dict(self._meta[src])

    def edit_expect(self, row: int) -> None:
        meta = self._meta[row]
        dlg = _ExpectDialog(str(meta.get("expect", "")), int(meta.get("expect_timeout_ms", 1000)), self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            expect, timeout = dlg.values()
            meta["expect"] = expect
            meta["expect_timeout_ms"] = timeout

    # -- 序列化 -------------------------------------------------------------

    def to_page_data(self) -> PageData:
        rows: list[RowData] = []
        page_hex = self.hex_check.isChecked()
        for row in range(ROWS_PER_PAGE):
            cmd_item = self.table.item(row, COL_CMD)
            comment_item = self.table.item(row, COL_COMMENT)
            text = cmd_item.text() if cmd_item else ""
            comment = comment_item.text() if comment_item else ""
            if not text.strip() and not comment.strip():
                continue
            pure, is_hex = resolve_text(text, page_hex)
            try:
                delay = int(self.table.item(row, COL_DELAY).text().strip() or "0")
            except ValueError:
                delay = 0
            combo = self.table.cellWidget(row, COL_CRC)
            crc = combo.currentData() if isinstance(combo, QComboBox) else "inherit"
            meta = self._meta[row]
            rows.append(
                RowData(
                    idx=row + 1,
                    enabled=self.table.item(row, COL_EN).checkState() == Qt.CheckState.Checked,
                    data=text,  # 保留原始文本（含 HEX:/ASC: 前缀）
                    is_hex=is_hex,
                    comment=comment,
                    delay_ms=max(0, min(600000, delay)),
                    crc=crc or "inherit",
                    expect=str(meta.get("expect", "")),
                    expect_timeout_ms=int(meta.get("expect_timeout_ms", 1000)),
                )
            )
        return PageData(name=self.page_name, rows=rows)

    def load_page_data(self, page: PageData) -> None:
        self.page_name = page.name
        self.table.clear_all()
        for row_data in page.rows:
            row = max(0, min(ROWS_PER_PAGE - 1, int(row_data.idx) - 1))
            text = row_data.data
            if row_data.is_hex and not text.lstrip().upper().startswith(("HEX:", "ASC:")):
                text = f"HEX:{text}"
            self.table.item(row, COL_CMD).setText(text)
            self.table.item(row, COL_COMMENT).setText(row_data.comment)
            self.table.item(row, COL_DELAY).setText(str(row_data.delay_ms))
            self.table.item(row, COL_EN).setCheckState(
                Qt.CheckState.Checked if row_data.enabled else Qt.CheckState.Unchecked
            )
            combo = self.table.cellWidget(row, COL_CRC)
            if isinstance(combo, QComboBox):
                index = combo.findData(row_data.crc)
                combo.setCurrentIndex(index if index >= 0 else 0)
            self._meta[row] = {
                "expect": row_data.expect,
                "expect_timeout_ms": row_data.expect_timeout_ms,
            }

    # -- 执行采集 -----------------------------------------------------------

    def _item_for_row(self, row: int, require_enabled: bool = True) -> SendItem | None:
        """构建单行 SendItem；空行返回 None。行内「发」按钮不要求勾选启用。"""
        if not (0 <= row < ROWS_PER_PAGE):
            return None
        cmd_item = self.table.item(row, COL_CMD)
        text = cmd_item.text() if cmd_item else ""
        if not text.strip():
            return None
        if require_enabled and self.table.item(row, COL_EN).checkState() != Qt.CheckState.Checked:
            return None
        pure, is_hex = resolve_text(text, self.hex_check.isChecked())
        if not pure:
            return None
        try:
            delay = int(self.table.item(row, COL_DELAY).text().strip() or "0")
        except ValueError:
            delay = 0
        combo = self.table.cellWidget(row, COL_CRC)
        crc = combo.currentData() if isinstance(combo, QComboBox) else "inherit"
        meta = self._meta[row]
        comment_item = self.table.item(row, COL_COMMENT)
        return SendItem(
            text=pure,
            is_hex=is_hex,
            delay_ms=max(0, min(600000, delay)),
            expect=str(meta.get("expect", "")),
            expect_timeout_ms=int(meta.get("expect_timeout_ms", 1000)),
            comment=comment_item.text() if comment_item else "",
            crc_mode=crc,
            source_index=row,
        )

    def collect_items(self) -> list[tuple[int, SendItem]]:
        """返回 [(行号, SendItem)]，仅包含启用且有内容的行。"""
        out: list[tuple[int, SendItem]] = []
        for row in range(ROWS_PER_PAGE):
            item = self._item_for_row(row)
            if item is not None:
                out.append((row, item))
        return out

    def send_row(self, row: int) -> None:
        """D6 行内「发」按钮：立即下发该条（不要求启用勾选）。"""
        item = self._item_for_row(row, require_enabled=False)
        if item is not None:
            self.send_one.emit(item)

    def highlight_row(self, row: int, state: str) -> None:
        """state: run / ok / fail / clear"""
        from PySide6.QtGui import QBrush, QColor

        colors = {
            "run": "#FFF3B0",
            "ok": "#DFF5E1",
            "fail": "#FFD6D6",
            "clear": "",
        }
        color = colors.get(state, "")
        brush = QBrush(QColor(color)) if color else QBrush()
        for col in range(self.table.columnCount()):
            item = self.table.item(row, col)
            if item is not None:
                item.setBackground(brush)
        if state == "run":
            self.table.scrollToItem(self.table.item(row, COL_CMD))




class MultiSendPanel(QWidget):
    """右侧面板：页签 + 控制按钮 + D9 等应答设置。"""

    run_requested = Signal(list, object, list)   # items, RunConfig|None(由主窗补全), mapping
    single_requested = Signal(object)            # SendItem
    stop_requested = Signal()
    status = Signal(str)
    dirty = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._tabs = QTabWidget(self)
        self._tabs.setTabsClosable(True)
        self._tabs.setDocumentMode(True)
        self._tabs.tabCloseRequested.connect(self._close_tab)
        self._tabs.currentChanged.connect(self._on_tab_changed)
        self._tabs.tabBar().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tabs.tabBar().customContextMenuRequested.connect(self._tab_menu)

        self._btn_single = QPushButton("单条发送")
        self._btn_page = QPushButton("整页发送")
        self._btn_all = QPushButton("全表发送")
        self._btn_loop = QPushButton("循环")
        self._btn_stop = QPushButton("停止")
        self._btn_stop.setStyleSheet("color:#B00020;")
        self._loops = QSpinBox()
        self._loops.setRange(0, 999999)
        self._loops.setValue(1)
        self._loops.setSpecialValueText("无限")
        self._loop_gap = QSpinBox()
        self._loop_gap.setRange(0, 600000)
        self._loop_gap.setValue(0)
        self._loop_gap.setSuffix(" ms")

        row1 = QHBoxLayout()
        row1.addWidget(self._btn_single)
        row1.addWidget(self._btn_page)
        row1.addWidget(self._btn_all)
        row1.addWidget(self._btn_loop)
        row1.addWidget(self._btn_stop)
        row1.addStretch(1)
        row1.addWidget(QLabel("循环次数(0=无限)"))
        row1.addWidget(self._loops)
        row1.addWidget(QLabel("轮间隔"))
        row1.addWidget(self._loop_gap)

        self._expect_check = QCheckBox("等应答再发下一条")
        self._expect_timeout = QSpinBox()
        self._expect_timeout.setRange(1, 600000)
        self._expect_timeout.setValue(1000)
        self._expect_timeout.setSuffix(" ms")
        self._policy = QComboBox(self)
        self._policy.addItem("跳过并记录", POLICY_SKIP)
        self._policy.addItem("中止流程", POLICY_ABORT)
        self._policy.addItem("重试", POLICY_RETRY)
        self._retry = QSpinBox()
        self._retry.setRange(1, 20)
        self._retry.setValue(1)

        row2 = QHBoxLayout()
        row2.addWidget(self._expect_check)
        row2.addWidget(QLabel("超时"))
        row2.addWidget(self._expect_timeout)
        row2.addWidget(QLabel("失败策略"))
        row2.addWidget(self._policy)
        row2.addWidget(QLabel("重试"))
        row2.addWidget(self._retry)
        row2.addStretch(1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.addWidget(self._tabs, 1)
        lay.addLayout(row1)
        lay.addLayout(row2)

        self._btn_single.clicked.connect(self._send_single)
        self._btn_page.clicked.connect(lambda: self._run(loops=1, scope="page"))
        self._btn_all.clicked.connect(lambda: self._run(loops=1, scope="all"))
        self._btn_loop.clicked.connect(lambda: self._run(loops=self._loops.value(), scope="page"))
        self._btn_stop.clicked.connect(self.stop_requested)

        self._pages: list[PageWidget] = []
        self._rebuilding = False
        self.add_page("页签1")

    # -- 页管理（D1） -------------------------------------------------------

    @property
    def pages(self) -> list[PageWidget]:
        return list(self._pages)

    def add_page(self, name: str | None = None) -> PageWidget:
        if name is None:
            name = f"页签{len(self._pages) + 1}"
        page = PageWidget(name)
        page.changed.connect(self.dirty)
        page.send_one.connect(self.single_requested)
        self._pages.append(page)
        insert_at = self._tabs.count()
        if insert_at > 0 and self._tabs.tabText(insert_at - 1) == NEW_TAB:
            insert_at -= 1
        index = self._tabs.insertTab(insert_at, page, name)
        self._ensure_plus_tab()
        self._tabs.setCurrentIndex(index)
        return page

    def _ensure_plus_tab(self) -> None:
        count = self._tabs.count()
        if count == 0 or self._tabs.tabText(count - 1) != NEW_TAB:
            placeholder = QWidget()
            index = self._tabs.addTab(placeholder, NEW_TAB)
            self._tabs.tabBar().setTabButton(
                index, self._tabs.tabBar().ButtonPosition.RightSide, None
            )

    def _on_tab_changed(self, index: int) -> None:
        if self._rebuilding or index < 0:
            return
        if self._tabs.tabText(index) == NEW_TAB:
            self.add_page()

    def _close_tab(self, index: int) -> None:
        if index < 0 or self._tabs.tabText(index) == NEW_TAB:
            return
        if len(self._pages) <= 1:
            QMessageBox.information(self, "提示", "至少保留一页。")
            return
        name = self._tabs.tabText(index)
        if (
            QMessageBox.question(self, "删除页", f"确定删除页「{name}」？")
            != QMessageBox.StandardButton.Yes
        ):
            return
        widget = self._tabs.widget(index)
        self._rebuilding = True
        try:
            self._tabs.removeTab(index)
            if widget in self._pages:
                self._pages.remove(widget)
            self._ensure_plus_tab()
            if self._pages:
                self._tabs.setCurrentIndex(self._tabs.indexOf(self._pages[0]))
        finally:
            self._rebuilding = False

    def _tab_menu(self, pos: QPoint) -> None:
        bar = self._tabs.tabBar()
        index = bar.tabAt(pos)
        if index < 0 or self._tabs.tabText(index) == NEW_TAB:
            return
        menu = QMenu(self)
        act_rename = menu.addAction("重命名")
        act_copy = menu.addAction("复制页")
        act_del = menu.addAction("删除页")
        menu.addSeparator()
        act_up = menu.addAction("上移")
        act_down = menu.addAction("下移")
        chosen = menu.exec(bar.mapToGlobal(pos))
        page = self._pages[index] if index < len(self._pages) else None
        if chosen is None or page is None:
            return
        if chosen is act_rename:
            text, ok = QInputDialog.getText(self, "重命名页", "页签名：", text=page.page_name)
            if ok and text.strip():
                page.page_name = text.strip()
                self._tabs.setTabText(index, page.page_name)
        elif chosen is act_copy:
            new = self.add_page(page.page_name + "-副本")
            new.load_page_data(page.to_page_data())
        elif chosen is act_del:
            self._close_tab(index)
        elif chosen is act_up and index > 0:
            self._move_tab(index, index - 1)
        elif chosen is act_down and index < len(self._pages) - 1:
            self._move_tab(index, index + 1)

    def _move_tab(self, src: int, dst: int) -> None:
        widget = self._pages.pop(src)
        self._pages.insert(dst, widget)
        self._rebuilding = True
        try:
            self._tabs.removeTab(self._tabs.indexOf(widget))
            self._tabs.insertTab(dst, widget, widget.page_name)
            self._tabs.setCurrentIndex(dst)
            self._ensure_plus_tab()
        finally:
            self._rebuilding = False

    def current_page(self) -> PageWidget | None:
        index = self._tabs.currentIndex()
        if 0 <= index < len(self._pages):
            return self._pages[index]
        return self._pages[0] if self._pages else None

    # -- 序列化（D11） ------------------------------------------------------

    def to_pages_data(self) -> list[PageData]:
        return [p.to_page_data() for p in self._pages]

    def load_pages_data(self, pages: list[PageData]) -> None:
        self._rebuilding = True
        try:
            for widget in list(self._pages):
                index = self._tabs.indexOf(widget)
                if index >= 0:
                    self._tabs.removeTab(index)
            self._pages.clear()
            for data in pages:
                page = self.add_page(data.name)
                page.load_page_data(data)
            self._ensure_plus_tab()
            if self._pages:
                self._tabs.setCurrentIndex(self._tabs.indexOf(self._pages[0]))
        finally:
            self._rebuilding = False

    # -- 执行（D6-D10） -----------------------------------------------------

    def execution_params(self) -> dict:
        return {
            "loops": self._loops.value(),
            "loop_gap_ms": self._loop_gap.value(),
            "expect_enabled": self._expect_check.isChecked(),
            "expect_timeout_ms": self._expect_timeout.value(),
            "fail_policy": self._policy.currentData(),
            "retry_max": self._retry.value(),
        }

    def _send_single(self) -> None:
        page = self.current_page()
        if page is None:
            return
        row = page.table.currentRow()
        if row < 0:
            self.status.emit("请先选中一行")
            return
        item = page._item_for_row(row, require_enabled=False)
        if item is None:
            self.status.emit("该行为空，没有可发送的内容")
            return
        self.single_requested.emit(item)

    def _run(self, loops: int, scope: str) -> None:
        mapping: list[tuple[int, int]] = []
        items: list[SendItem] = []
        page_indices = range(len(self._pages)) if scope == "all" else [self._tabs.currentIndex()]
        for p_idx in page_indices:
            if not (0 <= p_idx < len(self._pages)):
                continue
            for row, item in self._pages[p_idx].collect_items():
                mapping.append((p_idx, row))
                items.append(item)
        if not items:
            self.status.emit("没有可发送的条目（检查启用勾选与命令内容）")
            return
        cfg = RunConfig(
            loops=loops,
            loop_gap_ms=self._loop_gap.value(),
            fail_policy=self._policy.currentData(),
            retry_max=self._retry.value(),
        )
        self.run_requested.emit(items, cfg, mapping)

    def highlight(self, page_idx: int, row: int, state: str) -> None:
        if 0 <= page_idx < len(self._pages):
            self._pages[page_idx].highlight_row(row, state)

    def highlight_by_mapping(self, mapping: list[tuple[int, int]], index: int, state: str) -> None:
        if 0 <= index < len(mapping):
            self.highlight(mapping[index][0], mapping[index][1], state)

    def clear_highlights(self, mapping: list[tuple[int, int]] | None = None) -> None:
        targets = mapping or [(i, r) for i, p in enumerate(self._pages) for r in range(ROWS_PER_PAGE)]
        for p_idx, row in targets:
            self.highlight(p_idx, row, "clear")
