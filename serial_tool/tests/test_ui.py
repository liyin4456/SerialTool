"""命令表编辑、旧配置及日志配色的界面回归测试。"""
from time import monotonic

import pytest
from PySide6.QtCore import QItemSelection, QItemSelectionModel, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QInputDialog, QLineEdit, QMessageBox

from serial_tool.config.schema import PageData, RowData
from serial_tool.config.settings import SettingsStore
from serial_tool.ui.appearance import DARK, LIGHT
from serial_tool.ui.command_table import COL_ACT, COL_CMD, COL_COMMENT, COL_CRC, COL_DELAY, send_item
from serial_tool.ui.multi_send import MultiSendPanel
from serial_tool.ui.rx_view import RxView
from serial_tool.ui.serial_bar import SerialBar


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(["test", "-platform", "offscreen"])


@pytest.fixture
def panel(app):
    panel = MultiSendPanel()
    panel.resize(820, 440)
    panel.show()
    app.processEvents()
    yield panel
    panel.close()


def test_enumerated_ports_get_a_visible_selection(app):
    bar = SerialBar()
    ports = [("COM3", "COM3 调试串口"), ("COM27", "COM27 USB 串口")]
    bar.fill_ports(ports, keep="")
    assert bar.current_port() == "COM3"
    bar.fill_ports(ports, keep="COM27")
    assert bar.current_port() == "COM27"
    bar.fill_ports(ports[:1], keep="COM27")
    assert bar.current_port() == "COM3"
    bar.fill_ports([], keep="COM3")
    assert bar.port_combo.currentIndex() == -1 and bar.current_port() == ""


def test_legacy_rows_and_group_hex_roundtrip(panel, tmp_path):
    panel.load_pages_data([PageData("旧表", [
        RowData(data="first"), RowData(idx=40, data="0A", is_hex=True),
        RowData(idx=3, data="ASC:help", enabled=False), RowData(data="second"),
    ])])
    page = panel.current_page()
    assert [row.idx for row in panel.to_pages_data()[0].rows] == [1, 2, 3, 40]
    assert not panel.table.isRowHidden(39) and panel.table.isRowHidden(38)
    assert send_item(page, 39).is_hex
    assert send_item(page, 2) is None
    assert send_item(page, 2, require_enabled=False).text == "help"
    panel._hex.setChecked(True)
    store = SettingsStore(tmp_path)
    store.save_commands(panel.to_pages_data())
    panel.load_pages_data(store.load_commands())
    assert panel._hex.isChecked()
    assert send_item(panel.current_page(), 0).is_hex
    assert not send_item(panel.current_page(), 2, require_enabled=False).is_hex


def test_enter_paste_crc_and_switch_with_active_editor(panel, app):
    panel.load_pages_data([PageData("A", [RowData(idx=4, data="abc"), RowData(idx=9, data="next")]),
                           PageData("B")])
    table, model = panel.table, panel.commands
    table.edit_slot(3)
    editor = table.indexWidget(model.index(3, COL_CMD))
    assert isinstance(editor, QLineEdit)
    editor.setText("updated")
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert model.page.rows[3].data == "updated" and table.currentIndex().row() == 8
    app.clipboard().setText("10\tone\t25\n20\ttwo\t30")
    QTest.keyClick(table, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert model.page.rows[8].data == "10"
    assert model.page.rows[9].comment == "two" and model.page.rows[9].delay_ms == 30
    selection = QItemSelection(model.index(8, COL_CMD), model.index(9, COL_COMMENT))
    table.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
    QTest.keyClick(table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert app.clipboard().text() == "10\tone\n20\ttwo"

    crc = model.index(8, COL_CRC)
    table.setCurrentIndex(crc)
    table.edit(crc)
    combo = table.indexWidget(crc)
    assert isinstance(combo, QComboBox)
    combo.setCurrentIndex(combo.findData("modbus_crc16"))
    QTest.keyClick(combo, Qt.Key.Key_Return)
    assert model.page.rows[8].crc == "modbus_crc16"
    assert table.add_command()
    row = table.currentIndex().row()
    table.indexWidget(table.currentIndex()).setText("new entry")
    panel.select_page(1)
    assert panel.current_page().name == "B"
    assert panel.to_pages_data()[0].rows[-1].idx == row + 1
    assert panel.to_pages_data()[0].rows[-1].data == "new entry"


def test_batch_highlight_follows_reordered_commands(panel, monkeypatch):
    panel.load_pages_data([PageData("A", [RowData(idx=2, data="one"), RowData(idx=7, data="two")]),
                           PageData("B", [RowData(idx=1, data="off", enabled=False)])])
    batches = []
    panel.run_requested.connect(lambda items, cfg, mapping: batches.append((items, mapping)))
    panel.run_all()
    items, mapping = batches[0]
    assert [item.text for item in items] == ["one", "two"]
    neighbor = panel.table.neighbor_row(6, -1)
    assert neighbor == 1
    panel._move_row(6, neighbor)
    assert panel.commands.insert_slot(1)
    panel._move_group(1)
    panel.select_page(0)
    panel.highlight_by_mapping(mapping, 1, "ok")
    panel.select_page(1)
    index = panel.commands.index(2, COL_CMD)
    assert index.data() == "two" and index.data(Qt.ItemDataRole.BackgroundRole) is not None
    panel._copy_group()
    panel.commands.setData(panel.commands.index(2, COL_CMD), "copy only")
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("副本", True))
    panel._rename_group()
    assert panel.current_page().name == "副本"
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    panel._delete_group()
    assert panel.current_page().name == "A" and panel.current_page().rows[2].data == "two"


def test_table_columns_fit_narrow_and_wide_windows(panel, app):
    table = panel.table
    panel.resize(455, 440)
    app.processEvents()
    assert table.isColumnHidden(COL_DELAY) and table.columnWidth(COL_CMD) > 150
    panel.apply_table_settings("full", True)
    assert not table.isColumnHidden(COL_CRC) and not table.isRowHidden(49)
    panel.apply_table_settings("auto", False)
    panel.resize(940, 440)
    app.processEvents()
    assert not table.isColumnHidden(COL_CRC) and table.isRowHidden(49)


@pytest.mark.parametrize(("mode", "width"), [("compact", 550), ("auto", 720)])
def test_command_and_comment_share_width_up_to_fixed_actions(panel, app, mode, width):
    panel.apply_table_settings(mode, False)
    panel.resize(width, 440)
    app.processEvents()
    table = panel.table
    header = table.horizontalHeader()
    left = header.sectionViewportPosition(COL_CMD)
    comment_width = table.columnWidth(COL_COMMENT)
    command_width = table.columnWidth(COL_CMD)
    pinned_x = table.action_view.x()
    handle = QPoint(left + command_width - 1, header.height() // 2)
    viewport = header.viewport()
    QTest.mouseMove(viewport, handle)
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=handle)
    try:
        for delta in (-30, 15, -20):
            QTest.mouseMove(viewport, handle + QPoint(delta, 0))
            app.processEvents()
            assert table.columnWidth(COL_CMD) == command_width + delta
            assert table.columnWidth(COL_COMMENT) == comment_width - delta
            assert header.length() == table.viewport().width()
            assert table.action_view.x() == pinned_x
    finally:
        QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=handle + QPoint(-20, 0))


def test_actions_stay_pinned_and_send_the_aligned_row_after_scroll(panel, app):
    panel.load_pages_data([PageData("A", [
        RowData(idx=i, data=f"command {i}") for i in range(1, 51) if i not in (3, 7)
    ]), PageData("B", [RowData(idx=24, data="other")])])
    panel.resize(455, 440)
    panel.apply_table_settings("full", False)
    QTest.qWait(60)
    table = panel.table
    actions = table.action_view
    assert table.isColumnHidden(COL_ACT) and not actions.isColumnHidden(COL_ACT)
    assert actions.columnWidth(COL_ACT) == actions.viewport().width()
    assert table.isRowHidden(2) and actions.isRowHidden(2)
    pinned_x = actions.x()
    horizontal = table.horizontalScrollBar()
    assert horizontal.maximum() > 0
    horizontal.setValue(horizontal.maximum())
    assert actions.x() == pinned_x and actions.horizontalScrollBar().value() == 0

    vertical = actions.verticalScrollBar()
    vertical.setValue(vertical.maximum())
    app.processEvents()
    assert table.verticalScrollBar().value() == vertical.value()
    assert table.rowAt(0) == actions.rowAt(0)
    index = panel.commands.index(48, COL_ACT)
    click = actions.visualRect(index).center()
    assert actions.viewport().rect().contains(click) and table.rowAt(click.y()) == 48
    sent = []
    panel.single_requested.connect(sent.append)
    QTest.mouseClick(actions.viewport(), Qt.MouseButton.LeftButton, pos=click)
    QTest.keyClick(actions, Qt.Key.Key_Return)
    assert [item.text for item in sent] == ["command 49", "command 49"]

    panel.select_page(1)
    app.processEvents()
    assert not actions.isRowHidden(23) and actions.isRowHidden(48)


def test_theme_change_preserves_log_selection_scroll_and_live_colors(app):
    view = RxView()
    view.resize(560, 360)
    view.show()
    app.processEvents()
    display = dict(show_hex=False, show_ascii=False, timestamp=True, max_lines=500, encoding="utf-8")
    view.apply_display(**display, tx_color=LIGHT.tx, rx_color=LIGHT.rx)
    for i in range(500):
        view.append_packet(1000, "TX" if i % 2 == 0 else "RX", f"line {i}".encode())
    view.chk_follow.setChecked(False)
    editor = view.editor
    doc = editor.document()
    editor.setTextCursor(doc.find("line 248"))
    editor.centerCursor()
    scrollbar = editor.verticalScrollBar()
    position = scrollbar.value()

    def color(block):
        formats = block.layout().formats()
        return formats[0].format.foreground().color().name().upper()

    view.apply_display(**display, tx_color=DARK.tx, rx_color=DARK.rx)
    assert color(doc.findBlockByNumber(248)) == DARK.tx
    assert color(doc.findBlockByNumber(249)) == DARK.rx
    assert editor.textCursor().selectedText() == "line 248" and scrollbar.value() == position
    visible = editor.firstVisibleBlock().text()
    view.append_packet(1001, "TX", b"live")
    deadline = monotonic() + 3
    while view._highlighter._timer.isActive() and monotonic() < deadline:
        QTest.qWait(10)
    assert color(doc.lastBlock()) == DARK.tx and color(doc.firstBlock()) == DARK.rx
    assert editor.firstVisibleBlock().text() == visible
    assert editor.textCursor().selectedText() == "line 248"
    view.close()
