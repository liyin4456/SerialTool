"""分组命令面板。所有分组共用一张视图，执行时快照命令内容。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame,
    QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QSpinBox, QTableView, QVBoxLayout,
)

from serial_tool.config.schema import PageData, RowData, SendCfg
from serial_tool.core.scheduler import POLICY_ABORT, POLICY_RETRY, POLICY_SKIP, RunConfig, SendItem
from serial_tool.ui.appearance import Theme, label
from serial_tool.ui.command_table import (
    COL_CMD, ROWS_PER_PAGE, CommandGrid, CommandModel, has_content, page_with_slots, send_item,
    snapshot_page,
)

CommandLocation = tuple[PageData, RowData]


class _ExpectDialog(QDialog):
    def __init__(self, expect: str, timeout_ms: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("应答设置")
        self._expect = QLineEdit(expect)
        self._expect.setPlaceholderText("留空或 ANY 匹配任意应答，也可输入 HEX 前缀，如 01 02")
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


class MultiSendPanel(QFrame):
    run_requested = Signal(list, object, list)
    single_requested = Signal(object)
    stop_requested = Signal()
    status = Signal(str)
    dirty = Signal()
    view_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setProperty("panel", True)
        self.setMinimumWidth(455)
        self._pages: list[PageData] = []
        self.commands = CommandModel(self)
        grid = CommandGrid(self.commands, self)
        self.table = grid.table
        for view in (self.table, self.table.action_view):
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            view.customContextMenuRequested.connect(lambda pos, source=view: self._row_menu(source, pos))
        self.table.send_requested.connect(self._send_row)
        self.commands.edited.connect(self._update_count)
        self.commands.edited.connect(self.dirty)

        self._groups = QComboBox()
        self._groups.setAccessibleName("命令分组")
        self._groups.setMaxVisibleItems(12)
        self._groups.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._groups.setMinimumContentsLength(6)
        self._groups.currentIndexChanged.connect(self._show_group)
        self._groups.currentTextChanged.connect(self._groups.setToolTip)
        manage = QPushButton("管理")
        menu = QMenu(manage)
        menu.addAction("新建分组", lambda: self.add_page())
        menu.addAction("重命名…", self._rename_group)
        menu.addAction("复制分组", self._copy_group)
        self._delete_action = menu.addAction("删除分组…", self._delete_group)
        menu.addSeparator()
        self._up_action = menu.addAction("分组前移", lambda: self._move_group(-1))
        self._down_action = menu.addAction("分组后移", lambda: self._move_group(1))
        menu.aboutToShow.connect(self._sync_group_actions)
        manage.setMenu(menu)
        add = QPushButton("添加命令")
        add.clicked.connect(self._add_command)
        picker = QHBoxLayout()
        heading = label("命令表", "heading")
        heading.setBuddy(self._groups)
        picker.addWidget(heading)
        picker.addWidget(self._groups, 1)
        picker.addWidget(manage)
        picker.addWidget(add)

        self._hex = QCheckBox("本组 HEX")
        self._hex.setToolTip("未指定 HEX: 或 ASC: 前缀的命令按 HEX 解释")
        self._hex.toggled.connect(self._set_group_hex)
        view_button = QPushButton("表格显示")
        view_menu = QMenu(view_button)
        self._column_choices = QActionGroup(self)
        for mode, title in (("auto", "按宽度自动调整"), ("compact", "精简列"), ("full", "完整列（含延时和校验）")):
            action = view_menu.addAction(title)
            action.setCheckable(True)
            action.setData(mode)
            self._column_choices.addAction(action)
            action.setChecked(mode == "auto")
        view_menu.addSeparator()
        self._empty_action = view_menu.addAction("显示空行")
        self._empty_action.setCheckable(True)
        view_menu.triggered.connect(self._table_view_changed)
        view_button.setMenu(view_menu)
        self._count = label("", "muted")
        options = QHBoxLayout()
        options.addWidget(self._hex)
        options.addWidget(view_button)
        options.addStretch(1)
        options.addWidget(self._count)

        self._btn_settings = QPushButton("批量设置…")
        self._btn_settings.setToolTip("设置循环次数、轮间隔和应答策略")
        options.addWidget(self._btn_settings)

        self._btn_single = QPushButton("单条发送")
        self._btn_page = QPushButton("整组发送")
        self._btn_all = QPushButton("全部发送")
        self._btn_loop = QPushButton("循环")
        self._btn_stop = QPushButton("停止")
        self._btn_stop.setProperty("role", "danger")
        self._loops = QSpinBox()
        self._loops.setRange(0, 999999)
        self._loops.setValue(1)
        self._loops.setSpecialValueText("无限")
        self._loop_gap = QSpinBox()
        self._loop_gap.setRange(0, 600000)
        self._loop_gap.setValue(0)
        self._loop_gap.setSuffix(" ms")

        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addWidget(self._btn_single)
        actions.addWidget(self._btn_page)
        actions.addWidget(self._btn_all)
        actions.addWidget(self._btn_loop)
        actions.addStretch(1)
        actions.addWidget(self._btn_stop)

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

        self._batch_dialog = QDialog(self)
        self._batch_dialog.setWindowTitle("批量设置")
        self._batch_dialog.setMinimumWidth(430)
        settings = QGridLayout(self._batch_dialog)
        settings.setContentsMargins(18, 18, 18, 18)
        settings.setSpacing(9)
        settings.setColumnStretch(1, 1)
        settings.setColumnStretch(3, 1)
        settings.addWidget(QLabel("循环次数"), 0, 0)
        settings.addWidget(self._loops, 0, 1)
        settings.addWidget(QLabel("轮间隔"), 0, 2)
        settings.addWidget(self._loop_gap, 0, 3)
        settings.addWidget(QLabel("应答超时"), 1, 0)
        settings.addWidget(self._expect_timeout, 1, 1)
        settings.addWidget(QLabel("失败策略"), 1, 2)
        settings.addWidget(self._policy, 1, 3)
        settings.addWidget(self._expect_check, 2, 0, 1, 2)
        settings.addWidget(QLabel("重试次数"), 2, 2)
        settings.addWidget(self._retry, 2, 3)
        buttons = QDialogButtonBox()
        buttons.addButton("确定", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._batch_dialog.accept)
        buttons.rejected.connect(self._batch_dialog.reject)
        settings.addWidget(buttons, 3, 0, 1, 4)
        self._btn_settings.clicked.connect(self.show_execution_settings)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)
        layout.addLayout(picker)
        layout.addWidget(grid, 1)
        layout.addLayout(options)
        layout.addLayout(actions)

        self._btn_single.clicked.connect(self._send_single)
        self._btn_page.clicked.connect(self.run_page)
        self._btn_all.clicked.connect(self.run_all)
        self._btn_loop.clicked.connect(self.run_loop)
        self._btn_stop.clicked.connect(self.stop_requested)
        self.load_pages_data([PageData()])

    @property
    def current_index(self) -> int:
        return self._groups.currentIndex()

    def current_page(self) -> PageData:
        return self._pages[self.current_index]

    def select_page(self, index: int) -> None:
        if 0 <= index < len(self._pages) and index != self.current_index:
            self._groups.setCurrentIndex(index)

    def _show_group(self, index: int) -> None:
        if not 0 <= index < len(self._pages):
            return
        page = self._pages[index]
        if self.commands.page is not page:
            self.table.commit_edit()
            self.table.show_page(page)
        with QSignalBlocker(self._hex):
            self._hex.setChecked(page.default_hex)
        self._update_count()

    def _update_count(self) -> None:
        count = sum(has_content(row) for row in self.commands.page.rows)
        self._count.setText(f"{count} / {ROWS_PER_PAGE} 条")

    def apply_table_settings(self, mode: str, show_empty: bool) -> None:
        actions = self._column_choices.actions()
        selected = next((action for action in actions if action.data() == mode), actions[0])
        selected.setChecked(True)
        self._empty_action.setChecked(show_empty)
        self.table.set_column_mode(selected.data())
        self.table.set_show_empty(show_empty)

    def _table_view_changed(self) -> None:
        self.table.set_column_mode(self._column_choices.checkedAction().data())
        self.table.set_show_empty(self._empty_action.isChecked())
        self.view_changed.emit()

    def _set_group_hex(self, enabled: bool) -> None:
        self.current_page().default_hex = enabled
        self.dirty.emit()

    def _refresh_group_list(self, index: int) -> None:
        with QSignalBlocker(self._groups):
            self._groups.clear()
            self._groups.addItems([page.name for page in self._pages])
            self._groups.setCurrentIndex(index)
        self._groups.setToolTip(self._groups.currentText())
        self._show_group(index)

    def load_pages_data(self, pages: list[PageData]) -> None:
        self._pages = [page_with_slots(page) for page in pages or [PageData()]]
        self.commands.clear_highlights()
        self._refresh_group_list(0)

    def to_pages_data(self) -> list[PageData]:
        return [snapshot_page(page) for page in self._pages]

    def add_page(self, name: str | None = None) -> None:
        page = page_with_slots(PageData(name=name or f"命令组 {len(self._pages) + 1}"))
        self._pages.append(page)
        self._groups.addItem(page.name)
        self.select_page(len(self._pages) - 1)
        self.dirty.emit()

    def _sync_group_actions(self) -> None:
        self._delete_action.setEnabled(len(self._pages) > 1)
        self._up_action.setEnabled(self.current_index > 0)
        self._down_action.setEnabled(self.current_index < len(self._pages) - 1)

    def _rename_group(self) -> None:
        page = self.current_page()
        name, ok = QInputDialog.getText(self, "重命名分组", "分组名称", text=page.name)
        if ok and name.strip():
            page.name = name.strip()
            self._groups.setItemText(self.current_index, page.name)
            self.dirty.emit()

    def _copy_group(self) -> None:
        self.table.commit_edit()
        copy = snapshot_page(self.current_page())
        copy.name += "-副本"
        self._pages.append(page_with_slots(copy))
        self._refresh_group_list(len(self._pages) - 1)
        self.dirty.emit()

    def _delete_group(self) -> None:
        index = self.current_index
        if len(self._pages) > 1 and QMessageBox.question(
            self, "删除分组", f"确定删除「{self.current_page().name}」及其中的命令？"
        ) == QMessageBox.StandardButton.Yes:
            del self._pages[index]
            self._refresh_group_list(min(index, len(self._pages) - 1))
            self.dirty.emit()

    def _move_group(self, offset: int) -> None:
        start = self.current_index
        end = start + offset
        if 0 <= end < len(self._pages):
            self._pages.insert(end, self._pages.pop(start))
            self._refresh_group_list(end)
            self.dirty.emit()

    def _add_command(self) -> None:
        if not self.table.add_command():
            self.status.emit("当前分组的 50 个位置已用完，可新建分组")

    def _row_menu(self, view: QTableView, pos: QPoint) -> None:
        index = view.indexAt(pos)
        menu = QMenu()
        if index.isValid():
            row = index.row()
            menu.addAction("发送这条命令", lambda: self._send_row(row))
            menu.addAction("应答设置…", lambda: self._edit_expect(row))
            menu.addSeparator()
            for title, step in (("上移", -1), ("下移", 1)):
                neighbor = self.table.neighbor_row(row, step)
                action = menu.addAction(title)
                action.setEnabled(neighbor is not None)
                if neighbor is not None:
                    action.triggered.connect(lambda _=False, dst=neighbor: self._move_row(row, dst))
            menu.addAction("插入空行", lambda: self._insert_row(row))
            menu.addAction("清空这一行", lambda: self.commands.clear_rows(row, row))
            menu.addSeparator()
        menu.addAction("添加命令", self._add_command)
        menu.addAction("清空本组…", self._clear_group)
        menu.exec(view.viewport().mapToGlobal(pos))

    def _move_row(self, row: int, destination: int) -> None:
        self.commands.swap_rows(row, destination)
        self.table.setCurrentIndex(self.commands.index(destination, COL_CMD))

    def _insert_row(self, row: int) -> None:
        if self.commands.insert_slot(row):
            self.table.edit_slot(row)
        else:
            self.status.emit("此位置之后已满，无法插入空行")

    def _clear_group(self) -> None:
        if QMessageBox.question(self, "清空命令", f"清空「{self.current_page().name}」的所有命令？") == QMessageBox.StandardButton.Yes:
            self.commands.clear_rows(0, ROWS_PER_PAGE - 1)

    def _edit_expect(self, row: int) -> None:
        data = self.current_page().rows[row]
        dialog = _ExpectDialog(data.expect, data.expect_timeout_ms, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.commands.set_expect(row, *dialog.values())
        dialog.deleteLater()

    def show_execution_settings(self) -> None:
        previous = self.execution_params()
        self._loops.setFocus()
        if self._batch_dialog.exec() != QDialog.DialogCode.Accepted:
            self._loops.setValue(previous.pop("loops"))
            self.apply_execution_settings(SendCfg(**previous))

    def set_theme(self, theme: Theme) -> None:
        self.commands.set_theme(theme)

    def apply_execution_settings(self, send: SendCfg) -> None:
        self._loop_gap.setValue(send.loop_gap_ms)
        self._expect_check.setChecked(send.expect_enabled)
        self._expect_timeout.setValue(send.expect_timeout_ms)
        self._policy.setCurrentIndex(max(0, self._policy.findData(send.fail_policy)))
        self._retry.setValue(send.retry_max)

    def execution_params(self) -> dict:
        return {
            "loops": self._loops.value(),
            "loop_gap_ms": self._loop_gap.value(),
            "expect_enabled": self._expect_check.isChecked(),
            "expect_timeout_ms": self._expect_timeout.value(),
            "fail_policy": self._policy.currentData(),
            "retry_max": self._retry.value(),
        }

    def _send_row(self, row: int) -> None:
        self.table.commit_edit()
        item = send_item(self.current_page(), row, require_enabled=False)
        if item is None:
            self.status.emit("该行没有可发送的命令")
        else:
            self.single_requested.emit(item)

    def _send_single(self) -> None:
        index = self.table.currentIndex()
        if index.isValid() and not self.table.isRowHidden(index.row()):
            self._send_row(index.row())
        else:
            self.status.emit("请先选中要发送的命令")

    def run_page(self) -> None:
        self._run([self.current_page()], loops=1)

    def run_all(self) -> None:
        self._run(self._pages, loops=1)

    def run_loop(self) -> None:
        self._run([self.current_page()], loops=self._loops.value())

    def _run(self, pages: list[PageData], *, loops: int) -> None:
        self.table.commit_edit()
        items: list[SendItem] = []
        mapping: list[CommandLocation] = []
        for page in pages:
            for i, row in enumerate(page.rows):
                item = send_item(page, i)
                if item is not None:
                    items.append(item)
                    mapping.append((page, row))
        if not items:
            self.status.emit("没有可发送的条目，请检查命令内容和启用状态")
            return
        cfg = RunConfig(loops=loops, loop_gap_ms=self._loop_gap.value(),
                        fail_policy=self._policy.currentData(), retry_max=self._retry.value())
        self.run_requested.emit(items, cfg, mapping)

    def highlight_by_mapping(self, mapping: list[CommandLocation], index: int, state: str) -> None:
        if 0 <= index < len(mapping):
            page, row = mapping[index]
            position = self.commands.highlight(page, row, state)
            if position is not None and state == "run" and not self.table.isRowHidden(position):
                self.table.scrollTo(self.commands.index(position, COL_CMD))

    def clear_highlights(self) -> None:
        self.commands.clear_highlights()
