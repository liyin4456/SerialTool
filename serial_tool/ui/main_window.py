"""主窗口：菜单 / 工具条 / 分栏 / 状态栏 / 快捷键 / 线程对接。

线程模型（硬性约束）：
- 串口读线程 -> ``transport.rx_queue``；
- 调度线程 -> 回调只进 ``_ui_events`` 队列；
- UI QTimer 20ms 统一刷新：收包显示、回显、日志、应答匹配、执行高亮。
"""
from __future__ import annotations

import datetime as _dt
import queue
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QActionGroup, QColor, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from serial_tool import __version__
from serial_tool.config.schema import AppSettings
from serial_tool.config.settings import SettingsStore
from serial_tool.core import checksum
from serial_tool.core.framing import Packetizer, bytes_to_hex, parse_ascii, parse_hex
from serial_tool.core.logwriter import LogWriter
from serial_tool.core.scheduler import RunConfig, Scheduler, SendItem
from serial_tool.core.transport import SerialTransport, TransportError, list_ports
from serial_tool.ui.multi_send import MultiSendPanel
from serial_tool.ui.rx_view import RxView
from serial_tool.ui.send_panel import SendPanel
from serial_tool.ui.widgets.baseconv_dialog import BaseConvertDialog
from serial_tool.ui.widgets.bauderr_dialog import BaudErrorDialog
from serial_tool.ui.widgets.crc_dialog import CrcCalculatorDialog
from serial_tool.ui.widgets.find_dialog import FindDialog

MAX_RAW_LOG = 200_000


class MainWindow(QMainWindow):
    def __init__(self, base_dir: str | Path) -> None:
        super().__init__()
        self.setWindowTitle(f"SerialTool v{__version__}")
        self._base_dir = Path(base_dir)
        self.store = SettingsStore(self._base_dir / "data")
        self.settings: AppSettings = self.store.load_settings()
        self._commands = self.store.load_commands()

        self.transport = SerialTransport()
        self.transport.on_error = lambda msg: self._ui_events.put(("port_error", msg))
        self.transport.on_closed = lambda msg: self._ui_events.put(("port_closed", msg))
        self.scheduler = Scheduler(send_fn=self._send_bytes)
        self.scheduler.on_item_start = lambda idx, item: self._ui_events.put(("item_start", idx))
        self.scheduler.on_item_done = lambda idx, item, ok, msg: self._ui_events.put(
            ("item_done", idx, ok, msg)
        )
        self.scheduler.on_finished = lambda st: self._ui_events.put(("finished", st))
        self.scheduler.on_log = lambda msg: self._ui_events.put(("log", msg))

        self._ui_events: queue.Queue = queue.Queue()
        self._tx_events: queue.Queue = queue.Queue()
        self.packetizer = Packetizer(self.settings.display.pack_gap_ms)
        self.log_writer = LogWriter(
            self._base_dir / "data" / self.settings.display.log_dir,
            on_error=lambda msg: self._ui_events.put(("log", msg)),
        )
        self._raw_log: list[tuple[float, str, bytes]] = []
        self._tx_bytes = 0
        self._rx_bytes = 0
        self._run_mapping: list[tuple[int, int]] = []
        self._dirty_commands = False
        self._find_dialog: FindDialog | None = None

        self._build_ui()
        self._build_menus()
        self._build_shortcuts()
        self._restore_geometry()
        self._apply_settings_to_ui()
        self._load_commands_to_panel()

        self._drain_timer = QTimer(self)
        self._drain_timer.setInterval(20)  # 显示刷新节流：最快 20ms 合并刷新
        self._drain_timer.timeout.connect(self._drain)
        self._drain_timer.start()

        self._port_timer = QTimer(self)
        self._port_timer.setInterval(2000)
        self._port_timer.timeout.connect(lambda: self._refresh_ports(auto=True))
        self._port_timer.start()

        self._signal_timer = QTimer(self)
        self._signal_timer.setInterval(500)
        self._signal_timer.timeout.connect(self._update_status_bar)
        self._signal_timer.start()

        self._timed_timer = QTimer(self)
        self._timed_timer.timeout.connect(self._send_manual)

        self._save_debounce = QTimer(self)
        self._save_debounce.setSingleShot(True)
        self._save_debounce.setInterval(3000)
        self._save_debounce.timeout.connect(self.save_commands)

        self.multi_panel.dirty.connect(self._mark_dirty)
        self.multi_panel.run_requested.connect(self._start_batch)
        self.multi_panel.single_requested.connect(self._send_single_item)
        self.multi_panel.stop_requested.connect(self._stop_batch)
        self.multi_panel.status.connect(self._show_status)

        self._refresh_ports()
        self._update_status_bar()
        self._show_status("就绪")

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self.rx_view = RxView()
        self.multi_panel = MultiSendPanel()
        self.send_panel = SendPanel()

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.rx_view)
        self.splitter.addWidget(self.multi_panel)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        lay.addWidget(self.splitter, 1)
        lay.addWidget(self.send_panel)
        self.setCentralWidget(central)

        # 工具条
        tb = self.addToolBar("工具条")
        tb.setMovable(False)
        self._act_clear = QAction("清除窗口", self)
        self._act_open_file = QAction("打开文件", self)
        self._act_save_rx = QAction("保存接收数据", self)
        self._act_stop = QAction("停止发送", self)
        self._act_save_params = QAction("保存参数", self)
        for act in (
            self._act_clear,
            self._act_open_file,
            self._act_save_rx,
            self._act_stop,
            self._act_save_params,
        ):
            tb.addAction(act)
        self._act_clear.triggered.connect(self._clear_window)
        self._act_open_file.triggered.connect(self._send_file)
        self._act_save_rx.triggered.connect(self._save_receive_data)
        self._act_stop.triggered.connect(self._stop_batch)
        self._act_save_params.triggered.connect(self.save_all)

        # 状态栏
        self._lbl_counter = QLabel("S:0 R:0")
        self._lbl_port = QLabel("未连接")
        self._lbl_signals = QLabel("CTS=0 DSR=0")
        self._lbl_status = QLabel("就绪")
        self.statusBar().addWidget(self._lbl_counter)
        self.statusBar().addWidget(self._lbl_port)
        self.statusBar().addWidget(self._lbl_signals)
        self.statusBar().addPermanentWidget(self._lbl_status)

        # 发送面板接线
        sp = self.send_panel
        sp.open_clicked.connect(self._toggle_port)
        sp.refresh_clicked.connect(self._refresh_ports)
        sp.send_clicked.connect(self._send_manual)
        sp.chk_show_hex.toggled.connect(self._on_display_changed)
        sp.chk_timestamp.toggled.connect(self._on_display_changed)
        sp.chk_log_file.toggled.connect(self._toggle_log)
        sp.chk_timed.toggled.connect(self._toggle_timed_send)
        sp.spin_interval.valueChanged.connect(
            lambda v: self._timed_timer.setInterval(v) if self._timed_timer.isActive() else None
        )
        sp.spin_gap.valueChanged.connect(self._on_gap_changed)
        sp.chk_rts.toggled.connect(lambda v: self._safe_call(self.transport.set_rts, v))
        sp.chk_dtr.toggled.connect(lambda v: self._safe_call(self.transport.set_dtr, v))
        sp.chk_hex_send.toggled.connect(lambda v: setattr(self.settings.send, "hex_send", v))
        sp.chk_crlf.toggled.connect(lambda v: setattr(self.settings.send, "append_crlf", v))
        sp.btn_ext.setMenu(self._build_ext_menu())

    def _build_ext_menu(self):
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self.send_panel)
        menu.addAction("文件发送…", self._send_file)
        menu.addAction("清空发送框", self.send_panel.send_edit.clear)
        menu.addAction("从文件导入到发送框…", self._load_text_into_send)
        menu.addSeparator()
        menu.addAction("转义说明…", self._show_escape_help)
        return menu

    def _build_menus(self) -> None:
        mb = self.menuBar()

        # 通讯端口
        m_port = mb.addMenu("通讯端口")
        self._menu_port_list = m_port.addMenu("端口列表")
        m_port.addAction("刷新端口列表", self._refresh_ports)
        self._act_toggle_port = QAction("打开/关闭串口", self)
        self._act_toggle_port.triggered.connect(self._toggle_port)
        m_port.addAction(self._act_toggle_port)

        # 串口设置
        m_serial = mb.addMenu("串口设置")
        self._act_group_baud = QActionGroup(self)
        sub_baud = m_serial.addMenu("波特率")
        for baud in (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1500000, 2000000):
            act = QAction(str(baud), self, checkable=True)
            act.triggered.connect(lambda _=False, b=baud: self._set_baud(b))
            self._act_group_baud.addAction(act)
            sub_baud.addAction(act)
        m_serial.addAction("串口参数（数据位/校验/停止位/流控）…", self._show_serial_dialog)

        # 显示
        m_view = mb.addMenu("显示")
        self._grp_display = QActionGroup(self)
        self._act_disp_hex = QAction("HEX 显示", self, checkable=True)
        self._act_disp_ascii = QAction("ASCII 显示", self, checkable=True)
        self._act_disp_dual = QAction("HEX + ASCII 双栏", self, checkable=True)
        for act in (self._act_disp_hex, self._act_disp_ascii, self._act_disp_dual):
            self._grp_display.addAction(act)
            m_view.addAction(act)
        self._act_disp_hex.triggered.connect(lambda: self._set_display_mode("hex"))
        self._act_disp_ascii.triggered.connect(lambda: self._set_display_mode("ascii"))
        self._act_disp_dual.triggered.connect(lambda: self._set_display_mode("dual"))
        self._act_timestamp = QAction("加时间戳和分包显示", self, checkable=True)
        self._act_timestamp.triggered.connect(self.send_panel.chk_timestamp.setChecked)
        m_view.addAction(self._act_timestamp)
        sub_enc = m_view.addMenu("编码")
        self._grp_enc = QActionGroup(self)
        for label, key in (("GBK", "gbk"), ("UTF-8", "utf-8"), ("ASCII", "ascii")):
            act = QAction(label, self, checkable=True)
            act.triggered.connect(lambda _=False, k=key: self._set_encoding(k))
            self._grp_enc.addAction(act)
            sub_enc.addAction(act)
        m_view.addSeparator()
        m_view.addAction("发送行颜色…", lambda: self._pick_color("tx"))
        m_view.addAction("接收行颜色…", lambda: self._pick_color("rx"))
        m_view.addAction("最大显示行数…", self._set_max_lines)
        m_view.addSeparator()
        m_view.addAction("查找…", self._open_find)
        m_view.addAction("清除窗口", self._clear_window)

        # 发送
        m_send = mb.addMenu("发送")
        m_send.addAction("发送（Ctrl+Enter）", self._send_manual)
        self._act_timed = QAction("定时发送", self, checkable=True)
        self._act_timed.triggered.connect(self.send_panel.chk_timed.setChecked)
        m_send.addAction(self._act_timed)
        m_send.addAction("文件发送…", self._send_file)
        m_send.addSeparator()
        sub_crc = m_send.addMenu("加校验")
        self._grp_crc = QActionGroup(self)
        for name, display in checksum.display_names():
            act = QAction(display, self, checkable=True)
            act.setData(name)
            act.triggered.connect(lambda _=False, n=name: self._set_crc_mode(n))
            self._grp_crc.addAction(act)
            sub_crc.addAction(act)
        self._act_crc_lo = QAction("低字节先发", self, checkable=True)
        self._act_crc_lo.triggered.connect(self._set_crc_lo_first)
        sub_crc.addAction(self._act_crc_lo)
        sub_crc.addAction("计算范围 / 自定义算法…", self._show_crc_dialog)

        # 多字符串
        m_multi = mb.addMenu("多字符串")
        m_multi.addAction("新建页", lambda: self.multi_panel.add_page())
        m_multi.addAction("整页发送", lambda: self.multi_panel._run(loops=1, scope="page"))
        m_multi.addAction("全表发送", lambda: self.multi_panel._run(loops=1, scope="all"))
        m_multi.addAction("循环发送（当前页）", lambda: self.multi_panel._run(
            loops=self.multi_panel._loops.value(), scope="page"))
        m_multi.addAction("停止", self._stop_batch)
        m_multi.addSeparator()
        m_multi.addAction("导入命令表…", self._import_commands)
        m_multi.addAction("导出全部…", lambda: self._export_commands(all_pages=True))
        m_multi.addAction("导出当前页…", lambda: self._export_commands(all_pages=False))
        m_multi.addAction("导出为 txt…", self._export_commands_txt)

        # 小工具
        m_tools = mb.addMenu("小工具")
        m_tools.addAction("CRC 计算器…", self._open_crc_tool)
        m_tools.addAction("进制转换…", lambda: BaseConvertDialog(self).exec())
        m_tools.addAction("波特率误差表…", lambda: BaudErrorDialog(self).exec())

        # 帮助
        m_help = mb.addMenu("帮助")
        m_help.addAction("快捷键表…", self._show_shortcuts)
        m_help.addAction("关于…", self._show_about)

    def _build_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+Return"), self, self._send_manual)
        QShortcut(QKeySequence("Ctrl+Enter"), self, self._send_manual)
        QShortcut(QKeySequence("F5"), self, self._toggle_port)
        QShortcut(QKeySequence("Ctrl+L"), self, self._clear_window)
        QShortcut(QKeySequence("Ctrl+S"), self, self.save_all)
        QShortcut(QKeySequence("Ctrl+F"), self, self._open_find)
        QShortcut(QKeySequence("F3"), self, lambda: self._find_repeat(True))
        QShortcut(QKeySequence("Shift+F3"), self, lambda: self._find_repeat(False))
        QShortcut(QKeySequence("Esc"), self, self._stop_batch)
        for i in range(1, 10):
            QShortcut(QKeySequence(f"Ctrl+{i}"), self, lambda idx=i - 1: self._switch_tab(idx))

    def _switch_tab(self, index: int) -> None:
        tabs = self.multi_panel._tabs
        if 0 <= index < tabs.count():
            tabs.setCurrentIndex(index)

    # ------------------------------------------------------------------
    # 设置 <-> UI
    # ------------------------------------------------------------------

    def _restore_geometry(self) -> None:
        w = self.settings.window
        self.setGeometry(w.x, w.y, w.w, w.h)
        QTimer.singleShot(0, lambda: self.splitter.setSizes(
            [int(1000 * w.splitter_ratio), int(1000 * (1 - w.splitter_ratio))]
        ))

    def _apply_settings_to_ui(self) -> None:
        s, d, send = self.settings.serial, self.settings.display, self.settings.send
        sp = self.send_panel
        sp.baud_combo.setCurrentText(str(s.baud))
        sp.bytesize_combo.setCurrentText(str(s.bytesize))
        for i, (_, code) in enumerate([("None", "N"), ("Odd", "O"), ("Even", "E"), ("Mark", "M"), ("Space", "S")]):
            if code == s.parity:
                sp.parity_combo.setCurrentIndex(i)
        for i, (_, value) in enumerate([("1", 1), ("1.5", 1.5), ("2", 2)]):
            if value == s.stopbits:
                sp.stopbits_combo.setCurrentIndex(i)
        for i, (_, code) in enumerate([("None", "none"), ("RTS-CTS", "rtscts"), ("XON-XOFF", "xonxoff")]):
            if code == s.flow:
                sp.flow_combo.setCurrentIndex(i)
        sp.chk_rts.setChecked(s.rts)
        sp.chk_dtr.setChecked(s.dtr)
        sp.chk_show_hex.setChecked(d.show_hex)
        sp.chk_timestamp.setChecked(d.timestamp)
        sp.chk_log_file.setChecked(False)  # 日志每次启动需手动开启
        sp.chk_hex_send.setChecked(send.hex_send)
        sp.chk_crlf.setChecked(send.append_crlf)
        sp.spin_gap.setValue(d.pack_gap_ms)
        sp.spin_interval.setValue(send.timed_interval_ms)
        sp.crc_combo.clear()
        for name, display in checksum.display_names():
            sp.crc_combo.addItem(display, name)
        index = sp.crc_combo.findData(send.crc_mode)
        sp.crc_combo.setCurrentIndex(index if index >= 0 else 0)
        sp.crc_combo.setEnabled(send.crc_mode != "none")
        sp.chk_crc.setChecked(send.crc_mode != "none")

        self._set_display_mode(
            "dual" if (d.show_hex and d.show_ascii) else ("hex" if d.show_hex else "ascii"),
            apply=False,
        )
        for act, key in zip(self._grp_enc.actions(), ("gbk", "utf-8", "ascii")):
            act.setChecked(key == d.encoding)
        for act in self._grp_crc.actions():
            act.setChecked(act.data() == send.crc_mode)
        self._act_crc_lo.setChecked(send.crc_lo_first)
        self._apply_display()

        sp.chk_crc.toggled.connect(self._on_crc_toggle)
        sp.crc_combo.currentIndexChanged.connect(self._on_crc_combo)

    def _on_display_changed(self, _value=None) -> None:
        self.settings.display.show_hex = self.send_panel.chk_show_hex.isChecked()
        self.settings.display.timestamp = self.send_panel.chk_timestamp.isChecked()
        self._apply_display()
        self._sync_display_actions()

    def _sync_display_actions(self) -> None:
        d = self.settings.display
        self._act_disp_hex.setChecked(d.show_hex and not d.show_ascii)
        self._act_disp_ascii.setChecked(not d.show_hex and not d.show_ascii)
        self._act_disp_dual.setChecked(d.show_hex and d.show_ascii)
        self._act_timestamp.setChecked(d.timestamp)

    def _apply_display(self) -> None:
        d = self.settings.display
        self.rx_view.apply_display(
            show_hex=d.show_hex or d.show_ascii,
            show_ascii=d.show_ascii,
            timestamp=d.timestamp,
            max_lines=d.max_lines,
            encoding=d.encoding,
            tx_color=d.tx_color,
            rx_color=d.rx_color,
        )
        self.packetizer.gap_ms = d.pack_gap_ms

    def _set_display_mode(self, mode: str, apply: bool = True) -> None:
        d = self.settings.display
        d.show_hex = mode in ("hex", "dual")
        d.show_ascii = mode == "dual"
        self.send_panel.chk_show_hex.setChecked(d.show_hex and not d.show_ascii)
        if apply:
            self._apply_display()
        self._sync_display_actions()

    def _set_encoding(self, key: str) -> None:
        self.settings.display.encoding = key
        self._apply_display()

    def _set_baud(self, baud: int) -> None:
        self.settings.serial.baud = baud
        self.send_panel.baud_combo.setCurrentText(str(baud))

    def _set_crc_mode(self, name: str) -> None:
        self.settings.send.crc_mode = name
        self.send_panel.chk_crc.setChecked(name != "none")
        index = self.send_panel.crc_combo.findData(name)
        if index >= 0:
            self.send_panel.crc_combo.setCurrentIndex(index)

    def _on_crc_toggle(self, checked: bool) -> None:
        if checked:
            name = self.send_panel.crc_combo.currentData() or "modbus_crc16"
            if name == "none":
                name = "modbus_crc16"
                index = self.send_panel.crc_combo.findData(name)
                if index >= 0:
                    self.send_panel.crc_combo.setCurrentIndex(index)
            self._set_crc_mode(name)
        else:
            self._set_crc_mode("none")
        self.send_panel.crc_combo.setEnabled(checked)

    def _on_crc_combo(self, _index: int) -> None:
        if self.send_panel.chk_crc.isChecked():
            name = self.send_panel.crc_combo.currentData() or "none"
            self.settings.send.crc_mode = name
            for act in self._grp_crc.actions():
                act.setChecked(act.data() == name)

    def _set_crc_lo_first(self, checked: bool) -> None:
        self.settings.send.crc_lo_first = checked

    def _on_gap_changed(self, value: int) -> None:
        self.settings.display.pack_gap_ms = value
        self.packetizer.gap_ms = value

    def _pick_color(self, which: str) -> None:
        d = self.settings.display
        current = QColor(d.tx_color if which == "tx" else d.rx_color)
        color = QColorDialog.getColor(current, self, "选择颜色")
        if color.isValid():
            if which == "tx":
                d.tx_color = color.name()
            else:
                d.rx_color = color.name()
            self._apply_display()

    def _set_max_lines(self) -> None:
        value, ok = QInputDialog.getInt(
            self, "最大显示行数", "环形缓冲行数（100–200000）：", self.settings.display.max_lines, 100, 200000
        )
        if ok:
            self.settings.display.max_lines = value
            self._apply_display()

    # ------------------------------------------------------------------
    # 串口连接（A1–A5）
    # ------------------------------------------------------------------

    def _refresh_ports(self, auto: bool = False) -> None:
        ports = list_ports()
        current = self.send_panel.current_port()
        devices = [p[0] for p in ports]
        if auto and devices == getattr(self, "_last_port_devices", None):
            return
        self._last_port_devices = devices
        self.send_panel.fill_ports(ports, keep=current)
        self._menu_port_list.clear()
        for device, display in ports:
            act = QAction(display, self, checkable=True)
            act.setChecked(device == self.send_panel.current_port())
            act.triggered.connect(lambda _=False, d=device: self._select_port(d))
            self._menu_port_list.addAction(act)

    def _select_port(self, device: str) -> None:
        index = self.send_panel.port_combo.findData(device)
        if index >= 0:
            self.send_panel.port_combo.setCurrentIndex(index)

    def _toggle_port(self) -> None:
        if self.transport.is_open():
            self.transport.close()
            self._flush_rx_tail()
            self.send_panel.set_open_state(False)
            self._show_status("串口已关闭")
            self._update_status_bar()
            return
        port = self.send_panel.current_port()
        if not port:
            QMessageBox.warning(self, "提示", "请先选择串口号。")
            return
        try:
            self.transport.open(
                port=port,
                baudrate=self.send_panel.current_baud(),
                bytesize=int(self.send_panel.bytesize_combo.currentText()),
                parity=self.send_panel.parity_code(),
                stopbits=self.send_panel.stopbits_value(),
                flow=self.send_panel.flow_code(),
                rts=self.send_panel.chk_rts.isChecked(),
                dtr=self.send_panel.chk_dtr.isChecked(),
            )
        except TransportError as exc:
            QMessageBox.warning(self, "打开失败", str(exc))
            self._show_status(str(exc))
            return
        self.send_panel.set_open_state(True)
        self._show_status(f"{port} 已打开")
        self._update_status_bar()

    def _safe_call(self, fn, *args) -> None:
        try:
            fn(*args)
        except TransportError as exc:
            self._show_status(str(exc))

    def _update_status_bar(self) -> None:
        self._lbl_counter.setText(f"S:{self._tx_bytes} R:{self._rx_bytes}")
        s = self.settings.serial
        if self.transport.is_open():
            state = f"{self.transport.port_name} 已打开"
        else:
            state = f"{self.send_panel.current_port() or '未选择'} 已关闭"
        self._lbl_port.setText(
            f"{state} {self.send_panel.current_baud()}bps,{self.send_panel.bytesize_combo.currentText()},"
            f"{self.send_panel.stopbits_value()},{self.send_panel.parity_code()},{self.send_panel.flow_code()}"
        )
        sig = self.transport.signals()
        self._lbl_signals.setText(f"CTS={sig['cts']} DSR={sig['dsr']}")

    # ------------------------------------------------------------------
    # 收发
    # ------------------------------------------------------------------

    def _send_bytes(self, data: bytes) -> int:
        """实际发送入口（UI 线程或调度线程）；回显进 _tx_events 队列。"""
        n = self.transport.write(data)
        self._tx_events.put((time.time(), data))
        return n

    def _send_manual(self) -> None:
        if not self.transport.is_open():
            self._show_status("串口未打开")
            return
        text = self.send_panel.send_edit.toPlainText()
        if not text.strip():
            return
        try:
            frame = self._build_manual_frame(text)
        except Exception as exc:
            QMessageBox.warning(self, "发送失败", str(exc))
            return
        try:
            self._send_bytes(frame)
        except TransportError as exc:
            self._show_status(str(exc))

    def _build_manual_frame(self, text: str) -> bytes:
        send = self.settings.send
        raw = parse_hex(text) if send.hex_send else parse_ascii(text)
        frame = raw
        if send.crc_mode and send.crc_mode != "none":
            payload = checksum.select_scope(raw, send.crc_scope, send.crc_skip_n)
            frame = raw + checksum.compute(
                send.crc_mode, payload, lo_first=send.crc_lo_first, **(send.crc_custom or {})
            )
        if send.append_crlf and not send.hex_send:
            frame += b"\r\n"
        return frame

    def _send_single_item(self, item: SendItem) -> None:
        """D6 单条发送：走与批量相同的构建路径。"""
        if not self.transport.is_open():
            self._show_status("串口未打开")
            return

        def work():
            try:
                cfg = self._make_run_config()
                frame = self.scheduler._build_frame(item, 1, cfg)
                self._send_bytes(frame)
                self._ui_events.put(("log", f"单条发送：{item.comment or item.text}"))
            except Exception as exc:
                self._ui_events.put(("log", f"单条发送失败: {exc}"))

        threading.Thread(target=work, daemon=True).start()

    def _toggle_timed_send(self, checked: bool) -> None:
        self.settings.send.timed_send = checked
        self._act_timed.setChecked(checked)
        if checked:
            if not self.transport.is_open():
                self.send_panel.chk_timed.setChecked(False)
                self._show_status("串口未打开，无法定时发送")
                return
            self._timed_timer.start(self.send_panel.spin_interval.value())
            self._show_status("定时发送中…")
        else:
            self._timed_timer.stop()
            self._show_status("定时发送已停止")

    def _send_file(self) -> None:
        """C4 文件发送：按原始字节分块发送，显示进度，可中止。"""
        if not self.transport.is_open():
            self._show_status("串口未打开")
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择要发送的文件")
        if not path:
            return
        data = Path(path).read_bytes()
        total = len(data)
        progress = QProgressDialogCompat(self, total)
        chunk = 1024

        def work():
            sent = 0
            while sent < total:
                if progress.cancelled:
                    self._ui_events.put(("log", f"文件发送中止，已发 {sent}/{total} 字节"))
                    return
                try:
                    self._send_bytes(data[sent : sent + chunk])
                except TransportError as exc:
                    self._ui_events.put(("log", f"文件发送失败: {exc}"))
                    return
                sent += min(chunk, total - sent)
                self._ui_events.put(("progress", sent, total))
                time.sleep(0.002)
            self._ui_events.put(("progress_done", total))

        threading.Thread(target=work, daemon=True).start()
        progress.exec()

    def _load_text_into_send(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入文本到发送框", filter="文本 (*.txt);;所有文件 (*)")
        if path:
            self.send_panel.send_edit.setPlainText(Path(path).read_text(encoding="utf-8", errors="replace"))

    # ------------------------------------------------------------------
    # 批量执行（D7–D10）
    # ------------------------------------------------------------------

    def _make_run_config(self) -> RunConfig:
        send = self.settings.send
        params = self.multi_panel.execution_params()
        return RunConfig(
            loops=params["loops"],
            loop_gap_ms=params["loop_gap_ms"],
            fail_policy=params["fail_policy"],
            retry_max=params["retry_max"],
            crc_mode=send.crc_mode,
            crc_lo_first=send.crc_lo_first,
            crc_scope=send.crc_scope,
            crc_skip_n=send.crc_skip_n,
            crc_params=dict(send.crc_custom or {}),
            append_crlf=send.append_crlf,
        )

    def _start_batch(self, items: list[SendItem], cfg: RunConfig | None, mapping: list) -> None:
        if not self.transport.is_open():
            self._show_status("串口未打开")
            return
        if self.scheduler.is_running():
            self._show_status("已有任务在执行，请先停止")
            return
        self.save_commands()
        self._run_mapping = list(mapping)
        self.multi_panel.clear_highlights(self._run_mapping)
        run_cfg = self._make_run_config()
        if cfg is not None:
            run_cfg.loops = cfg.loops
            run_cfg.loop_gap_ms = cfg.loop_gap_ms
            run_cfg.fail_policy = cfg.fail_policy
            run_cfg.retry_max = cfg.retry_max
        # D9 等应答开关：未开启时忽略行内 expect
        if not self.multi_panel._expect_check.isChecked():
            for item in items:
                item.expect = ""
        else:
            for item in items:
                if not item.expect.strip():
                    item.expect = "ANY"
                if not item.expect_timeout_ms:
                    item.expect_timeout_ms = self.multi_panel._expect_timeout.value()
        if not self.scheduler.start(items, run_cfg):
            self._show_status("调度器繁忙")
            return
        self._show_status(f"开始执行 {len(items)} 条…")

    def _stop_batch(self) -> None:
        self.scheduler.stop()
        self._timed_timer.stop()
        self.send_panel.chk_timed.setChecked(False)
        self._show_status("已请求停止")

    def _show_run_summary(self, st) -> None:
        summary = (
            f"共 {st.total} 条，成功 {st.success} 条，失败 {st.failed} 条，耗时 {st.elapsed_ms} ms"
            + ("（用户中止）" if st.aborted else "")
        )
        dlg = QDialog(self)
        dlg.setWindowTitle("执行汇总（D10）")
        body = QPlainTextEdit()
        body.setReadOnly(True)
        lines = [summary, ""]
        for row, reason in st.failures:
            lines.append(f"第 {row + 1} 行失败：{reason}")
        body.setPlainText("\n".join(lines))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btn_export = btns.addButton("导出失败清单…", QDialogButtonBox.ButtonRole.ActionRole)
        btn_export.clicked.connect(lambda: self._export_failures(st))
        btns.rejected.connect(dlg.reject)
        lay = QVBoxLayout(dlg)
        lay.addWidget(body)
        lay.addWidget(btns)
        dlg.resize(480, 320)
        dlg.exec()
        self._show_status(summary)

    def _export_failures(self, st) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出失败清单", "failures.txt", "文本 (*.txt)")
        if not path:
            return
        lines = [f"第 {row + 1} 行：{reason}" for row, reason in st.failures]
        Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ------------------------------------------------------------------
    # 刷新泵：串口收包 / 回显 / 事件队列
    # ------------------------------------------------------------------

    def _drain(self) -> None:
        # 1) 接收
        while True:
            try:
                mono, wall, data = self.transport.rx_queue.get_nowait()
            except queue.Empty:
                break
            self._rx_bytes += len(data)
            for pkt_wall, pkt in self.packetizer.feed(data, mono, wall):
                self._deliver_rx(pkt_wall, pkt)
        # 空闲分包闭合
        for pkt_wall, pkt in self.packetizer.poll(time.monotonic()):
            self._deliver_rx(pkt_wall, pkt)

        # 2) 发送回显
        while True:
            try:
                wall, data = self._tx_events.get_nowait()
            except queue.Empty:
                break
            self._tx_bytes += len(data)
            self.rx_view.append_packet(wall, "TX", data)
            self._record_raw(wall, "TX", data)
            if self.log_writer.enabled:
                self.log_writer.log_tx(wall, data)

        # 3) 跨线程事件
        while True:
            try:
                event = self._ui_events.get_nowait()
            except queue.Empty:
                break
            self._handle_event(event)

        self._lbl_counter.setText(f"S:{self._tx_bytes} R:{self._rx_bytes}")

    def _deliver_rx(self, wall: float, data: bytes) -> None:
        self.rx_view.append_packet(wall, "RX", data)
        self._record_raw(wall, "RX", data)
        if self.log_writer.enabled:
            self.log_writer.log_rx(wall, data)
        self.scheduler.feed_rx(data)

    def _record_raw(self, wall: float, direction: str, data: bytes) -> None:
        self._raw_log.append((wall, direction, data))
        if len(self._raw_log) > MAX_RAW_LOG:
            del self._raw_log[: len(self._raw_log) - MAX_RAW_LOG]

    def _flush_rx_tail(self) -> None:
        for wall, pkt in self.packetizer.flush():
            self._deliver_rx(wall, pkt)

    def _handle_event(self, event: tuple) -> None:
        kind = event[0]
        if kind == "item_start":
            self.multi_panel.highlight_by_mapping(self._run_mapping, event[1], "run")
        elif kind == "item_done":
            _, idx, ok, _msg = event
            self.multi_panel.highlight_by_mapping(self._run_mapping, idx, "ok" if ok else "fail")
        elif kind == "finished":
            self._show_run_summary(event[1])
        elif kind == "log":
            self._show_status(event[1])
        elif kind == "port_error":
            self.send_panel.set_open_state(False)
            QMessageBox.warning(self, "串口异常", event[1])
            self._show_status(event[1])
        elif kind == "port_closed":
            self.send_panel.set_open_state(False)
            self._update_status_bar()
        elif kind == "progress":
            _, sent, total = event
            self._lbl_status.setText(f"文件发送 {sent}/{total} 字节")
        elif kind == "progress_done":
            self._show_status(f"文件发送完成：{event[1]} 字节")

    # ------------------------------------------------------------------
    # 日志 / 保存
    # ------------------------------------------------------------------

    def _toggle_log(self, checked: bool) -> None:
        self.settings.display.log_enabled = checked
        if checked:
            ok = self.log_writer.open()
            self.send_panel.chk_log_file.setChecked(ok)
            self._show_status(f"日志已开启：{self.log_writer.current_path}" if ok else "日志开启失败")
        else:
            self.log_writer.close()
            self._show_status("日志已关闭")

    def _save_receive_data(self) -> None:
        path, chosen = QFileDialog.getSaveFileName(
            self,
            "保存接收数据",
            f"receive_{_dt.datetime.now().strftime('%Y%m%d_%H%M%S')}.txt",
            "文本 txt (*.txt);;CSV csv (*.csv);;二进制 bin (*.bin)",
        )
        if not path:
            return
        mode = "txt"
        if chosen.startswith("CSV"):
            mode = "csv"
        elif chosen.startswith("二进制"):
            mode = "bin"
        if not path.lower().endswith(f".{mode}"):
            path += f".{mode}"
        self.rx_view.save_to(path, mode, self._raw_log)
        self._show_status(f"已保存：{path}")

    def _clear_window(self) -> None:
        self.rx_view.clear()
        if self.settings.display.clear_reset_counters:
            self._tx_bytes = 0
            self._rx_bytes = 0
        self._update_status_bar()
        self._show_status("显示区已清空")

    def _mark_dirty(self) -> None:
        self._dirty_commands = True
        self._save_debounce.start()

    def save_commands(self) -> None:
        self.store.save_commands(self.multi_panel.to_pages_data())
        self._dirty_commands = False

    def save_all(self) -> None:
        self._capture_window_state()
        self.store.save_settings(self.settings)
        self.save_commands()
        self._show_status("参数与命令表已保存")

    def _capture_window_state(self) -> None:
        geo = self.geometry()
        w = self.settings.window
        w.x, w.y, w.w, w.h = geo.x(), geo.y(), geo.width(), geo.height()
        sizes = self.splitter.sizes()
        total = sum(sizes) or 1
        w.splitter_ratio = sizes[0] / total

    # ------------------------------------------------------------------
    # 命令表导入导出（D11）
    # ------------------------------------------------------------------

    def _load_commands_to_panel(self) -> None:
        self.multi_panel.load_pages_data(self._commands)

    def _import_commands(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入命令表", filter="JSON (*.json)")
        if not path:
            return
        try:
            pages = self.store.import_pages(path)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        self.multi_panel.load_pages_data(pages)
        self._mark_dirty()
        self._show_status(f"已导入 {len(pages)} 页")

    def _export_commands(self, all_pages: bool) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出命令表", "commands_export.json", "JSON (*.json)")
        if not path:
            return
        pages = self.multi_panel.to_pages_data()
        current = self.multi_panel._tabs.currentIndex()
        self.store.export_pages(pages, path, page_index=None if all_pages else current)
        self._show_status(f"已导出：{path}")

    def _export_commands_txt(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出命令表 txt", "commands_export.txt", "文本 (*.txt)")
        if not path:
            return
        pages = self.multi_panel.to_pages_data()
        self.store.export_pages_txt(pages, path)
        self._show_status(f"已导出：{path}")

    # ------------------------------------------------------------------
    # 查找（Notepad++ 风格）
    # ------------------------------------------------------------------

    def _open_find(self) -> None:
        if self._find_dialog is None:
            self._find_dialog = FindDialog(self.rx_view, self)
        self._find_dialog.open_at()

    def _find_repeat(self, forward: bool) -> None:
        """F3 / Shift+F3：有查找内容则续找，否则打开查找框。"""
        dlg = self._find_dialog
        if dlg is not None and dlg.find_edit.currentText():
            dlg.find_next() if forward else dlg.find_prev()
        else:
            self._open_find()

    # ------------------------------------------------------------------
    # 小工具 / 帮助
    # ------------------------------------------------------------------

    def _open_crc_tool(self) -> None:
        dlg = CrcCalculatorDialog(self)
        dlg.fill_send_box.connect(
            lambda text: self.send_panel.send_edit.setPlainText(
                (self.send_panel.send_edit.toPlainText() + " " + text).strip()
            )
        )
        dlg.exec()

    def _show_crc_dialog(self) -> None:
        send = self.settings.send
        dlg = QDialog(self)
        dlg.setWindowTitle("校验计算范围 / 自定义算法")
        scope = QComboBox()
        scope.addItem("全部字节", "all")
        scope.addItem("跳过前 N 字节", "skip_n")
        scope.setCurrentIndex(0 if send.crc_scope == "all" else 1)
        skip = QSpinBox()
        skip.setRange(0, 4096)
        skip.setValue(send.crc_skip_n)
        poly = QLineEdit(hex(send.crc_custom.get("poly", 0x1021)))
        init = QLineEdit(hex(send.crc_custom.get("init", 0xFFFF)))
        refin = QComboBox()
        refin.addItem("不反射", False)
        refin.addItem("反射", True)
        refin.setCurrentIndex(1 if send.crc_custom.get("refin") else 0)
        refout = QComboBox()
        refout.addItem("不反射", False)
        refout.addItem("反射", True)
        refout.setCurrentIndex(1 if send.crc_custom.get("refout") else 0)
        xorout = QLineEdit(hex(send.crc_custom.get("xorout", 0)))
        form = QFormLayout(dlg)
        form.addRow("计算范围", scope)
        form.addRow("跳过字节数 N", skip)
        form.addRow("自定义多项式", poly)
        form.addRow("自定义初值", init)
        form.addRow("输入反射", refin)
        form.addRow("输出反射", refout)
        form.addRow("结果取反(xorout)", xorout)
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        form.addRow(btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        send.crc_scope = scope.currentData()
        send.crc_skip_n = skip.value()
        send.crc_custom = {
            "poly": int(poly.text(), 0),
            "init": int(init.text(), 0),
            "refin": refin.currentData(),
            "refout": refout.currentData(),
            "xorout": int(xorout.text(), 0),
        }

    def _show_serial_dialog(self) -> None:
        self.send_panel.btn_more.setChecked(True)
        QMessageBox.information(self, "串口设置", "请在底部「更多串口设置」一行调整数据位/校验/停止位/流控。")

    def _show_escape_help(self) -> None:
        QMessageBox.information(
            self,
            "转义说明",
            "ASCII 模式下支持：\\r \\n \\t \\xHH \\\\\n"
            "HEX 模式忽略空格、换行与 `-`，如：A5-5A 00 1F\n"
            "命令表行内可用 HEX:/ASC: 前缀指定该行解释方式；\n"
            "支持变量 {date} {time} {ms} {seq}。",
        )

    def _show_shortcuts(self) -> None:
        QMessageBox.information(
            self,
            "快捷键",
            "Ctrl+Enter  发送发送框内容\n"
            "F5          打开/关闭串口\n"
            "Ctrl+L      清除窗口\n"
            "Ctrl+S      保存参数与命令表\n"
            "Ctrl+F      查找（Notepad++ 风格）\n"
            "F3/Shift+F3 查找下一个/上一个\n"
            "Esc         停止批量/循环发送\n"
            "Ctrl+1..9   切换到第 N 页签",
        )

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            "关于",
            f"SerialTool v{__version__}\n"
            "Windows 串口调试工具（对标 SSCOM）。\n"
            "多条字符串无上限（分页 50 行/页）；\n"
            "收发毫秒级时间戳 + 方向标识。\n"
            "PySide6 + pyserial。",
        )

    def _show_status(self, message: str) -> None:
        self._lbl_status.setText(message)
        self.statusBar().showMessage(message, 5000)

    # ------------------------------------------------------------------
    # 退出
    # ------------------------------------------------------------------

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        try:
            self.scheduler.stop()
            if self.transport.is_open():
                self.transport.close()
            self.log_writer.close()
            self.save_all()
        except Exception:
            pass
        super().closeEvent(event)


class QProgressDialogCompat(QDialog):
    """轻量进度弹窗（带取消），配合线程发送文件。"""

    def __init__(self, parent: QWidget, total: int) -> None:
        super().__init__(parent)
        self.setWindowTitle("文件发送中…")
        self.cancelled = False
        self._total = total
        self._label = QLabel(f"0 / {total} 字节")
        self._btn_cancel = QPushButton("中止")
        self._btn_cancel.clicked.connect(self._cancel)
        lay = QVBoxLayout(self)
        lay.addWidget(self._label)
        lay.addWidget(self._btn_cancel)
        self.resize(320, 120)

    def _cancel(self) -> None:
        self.cancelled = True
        self.reject()

    def exec(self):  # noqa: N802 (Qt 命名)
        # 轮询 ui_events 里的 progress 更新
        timer = QTimer(self)
        timer.setInterval(100)

        def tick():
            # 交给主窗口 _handle_event 更新状态栏；这里同步标签
            window = self.parent()
            while window is not None and hasattr(window, "_ui_events"):
                try:
                    event = window._ui_events.get_nowait()
                except Exception:
                    break
                if event[0] == "progress":
                    self._label.setText(f"{event[1]} / {event[2]} 字节")
                elif event[0] == "progress_done":
                    self.accept()
                    return
                else:
                    window._handle_event(event)

        timer.timeout.connect(tick)
        timer.start()
        try:
            return super().exec()
        finally:
            timer.stop()
