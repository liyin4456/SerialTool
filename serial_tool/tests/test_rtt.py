"""验证 RTT 连接、通道和连接切换，使用模拟探针。"""
from dataclasses import replace
from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic, time
from types import SimpleNamespace

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
from pylink import JLinkRTTException
from pylink.enums import JLinkInterfaces

from serial_tool.config.schema import AppSettings, RttCfg, SerialCfg
from serial_tool.config.settings import SettingsStore
from serial_tool.core import rtt_transport
from serial_tool.core.scheduler import RunConfig, SendItem
from serial_tool.core.transport import Transport, TransportError
from serial_tool.ui import main_window as ui
from serial_tool.ui.rtt_bar import RttBar


class FakeProbe:
    def __init__(self):
        self.input = Queue()
        self.writes = []
        self.calls = []
        self.searching = False
        self.search_started = Event()
        self.down_size = 6

    def connected_emulators(self):
        return [SimpleNamespace(SerialNumber=123456789)]

    def open(self, *, serial_no):
        self.calls.append(("open", serial_no))

    def set_tif(self, interface):
        self.calls.append(("interface", interface))

    def connect(self, device, *, speed):
        self.calls.append(("connect", device, speed))

    def rtt_start(self, *, block_address):
        self.calls.append(("start", block_address))

    def rtt_get_num_up_buffers(self):
        self.search_started.set()
        if self.searching:
            raise JLinkRTTException(-2)
        return 3

    def rtt_get_num_down_buffers(self):
        return 2

    def rtt_get_buf_descriptor(self, channel, *, up):
        return SimpleNamespace(SizeOfBuffer=1024 if up else self.down_size)

    def rtt_read(self, channel, size):
        assert 0 <= channel < 3 and size > 0
        try:
            value = self.input.get_nowait()
        except Empty:
            return []
        if isinstance(value, Exception):
            raise value
        return list(value)

    def rtt_write(self, channel, data):
        assert len(data) < self.down_size
        payload = bytes(data[:2])
        self.writes.append((channel, payload))
        self.input.put(payload)
        return len(payload)

    def rtt_stop(self):
        self.calls.append(("stop",))

    def close(self):
        self.calls.append(("close",))


class LoopbackTransport(Transport):
    opened = False

    def open(self, **options):
        self.opened = True

    def close(self):
        self.opened = False

    def is_open(self):
        return self.opened

    def write(self, data):
        self.rx_queue.put((monotonic(), time(), data))
        return len(data)

    def signals(self):
        return {"cts": 0, "dsr": 0}


@pytest.fixture
def probe(monkeypatch):
    fake = FakeProbe()
    monkeypatch.setattr(rtt_transport, "_create_link", lambda _: fake)
    return fake


def test_rtt_binary_io_and_channel_setup(probe):
    transport = rtt_transport.JLinkRttTransport()
    config = RttCfg(
        device="Test_M33", interface="SWD", speed_khz=2000, up_channel=2, down_channel=1, block_address="0x20001000"
    )
    transport.open(config)
    try:
        assert transport.is_open() and transport.can_write
        assert probe.calls == [
            ("open", 123456789), ("interface", JLinkInterfaces.SWD),
            ("connect", "Test_M33", 2000), ("start", 0x20001000),
        ]
        probe.input.put(JLinkRTTException(-2))
        probe.input.put(b"boot\r\n")
        assert transport.rx_queue.get(timeout=1.0)[2] == b"boot\r\n"
        data = b"\x00\xff\r\x10\x80\n"
        assert transport.write(data) == len(data)
        assert all(ch == 1 for ch, part in probe.writes)
        assert b"".join(part for ch, part in probe.writes) == data
    finally:
        transport.close()
    assert probe.calls[-2:] == [("stop",), ("close",)]


def test_rtt_receive_only_and_bad_up_channel(probe):
    transport = rtt_transport.JLinkRttTransport()
    config = RttCfg(device="Test_M33")
    probe.down_size = 0
    transport.open(config)
    try:
        assert transport.is_open() and not transport.can_write
        with pytest.raises(TransportError, match="仅接收"):
            transport.write(b"hello")
    finally:
        transport.close()
    with pytest.raises(TransportError, match="Up 9"):
        transport.open(replace(config, up_channel=9))
    assert not transport.is_open()
    assert probe.calls[-2:] == [("stop",), ("close",)]


def test_rtt_cancels_control_block_wait(probe):
    transport = rtt_transport.JLinkRttTransport()
    probe.searching = True
    cancelled = Event()
    errors = []

    def connect():
        try:
            transport.open(RttCfg(device="Test_M33"), cancelled=cancelled)
        except TransportError as exc:
            errors.append(str(exc))

    worker = Thread(target=connect)
    worker.start()
    try:
        assert probe.search_started.wait(1.0)
    finally:
        cancelled.set()
        worker.join(timeout=1.0)
    assert not worker.is_alive() and not transport.is_open()
    assert errors and "已取消" in errors[0]
    assert probe.calls[-2:] == [("stop",), ("close",)]


def test_rtt_write_reports_partial_when_down_buffer_stays_full(probe, monkeypatch):
    transport = rtt_transport.JLinkRttTransport()
    transport.open(RttCfg(device="Test_M33"))
    results = iter((1,))
    monkeypatch.setattr(probe, "rtt_write", lambda channel, data: next(results, 0))
    monkeypatch.setattr(rtt_transport, "WRITE_IDLE_TIMEOUT_S", 0.03)
    try:
        assert transport.write(b"abc") == 1
    finally:
        transport.close()


def test_device_catalog_uses_driver_metadata_without_opening_probe(monkeypatch):
    devices = ["STM32H743ZI", "nRF54L15_M33", "nrf54l15_m33", "", None]
    closed = []
    link = SimpleNamespace(
        num_supported_devices=lambda: len(devices),
        supported_device=lambda index: SimpleNamespace(sName=devices[index], name=devices[index]),
        close=lambda: closed.append(True),
    )
    monkeypatch.setattr(rtt_transport, "_create_link", lambda path: link)
    assert rtt_transport.list_rtt_devices("") == ["nRF54L15_M33", "STM32H743ZI"]
    assert closed == [True]


def test_legacy_rtt_device_seeds_history_and_history_roundtrips(tmp_path):
    store = SettingsStore(tmp_path)
    store.config_path.write_text(
        '{"version":1,"connection_mode":"rtt","rtt":{"device":"nRF54L15_M33"}}', encoding="utf-8"
    )
    settings = store.load_settings()
    assert settings.rtt.device_history == ["nRF54L15_M33"]
    settings.rtt.device_history.insert(0, "nRF52840_XXAA")
    store.save_settings(settings)
    assert store.load_settings().rtt.device_history == ["nRF52840_XXAA", "nRF54L15_M33"]

    settings.rtt.device = "54L"
    settings.rtt.device_history = []
    store.save_settings(settings)
    assert store.load_settings().rtt.device_history == []


def test_rtt_device_completion_uses_fragments_and_preserves_recent_choices():
    app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    bar = RttBar()
    bar.apply_config(RttCfg(device="nRF52840_XXAA", device_history=["nRF52840_XXAA"]))
    requests = []
    bar.device_catalog_requested.connect(requests.append)
    bar.load_device_catalog()
    bar.load_device_catalog()
    assert requests == [""]
    bar.set_device_catalog("another.dll", ["WrongDevice"])
    bar.set_device_catalog("", ["nRF52840_XXAA", "nRF54L15_M33", "STM32H743ZI"])
    bar.show()
    try:
        bar.device.setFocus()
        app.processEvents()
        bar.device.selectAll()
        QTest.keyClicks(bar.device, "54l15")
        completer = bar._completer
        assert completer.completionPrefix() == "54l15"
        assert completer.completionCount() == 1
        assert bar.config().device_history == ["nRF52840_XXAA"]
        completer.activated[str].emit("nRF54L15_M33")
        assert bar.config().device == "nRF54L15_M33"
        assert bar.config().device_history == ["nRF54L15_M33", "nRF52840_XXAA"]
        assert [bar._device_combo.itemText(i) for i in range(bar._device_combo.count())] == bar.config().device_history
        bar._device_combo.textActivated.emit("nRF52840_XXAA")
        assert bar.config().device_history == ["nRF52840_XXAA", "nRF54L15_M33"]
    finally:
        bar.close()


def test_switching_connections_keeps_profiles_and_cancels_old_sends(probe, tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    monkeypatch.setattr(ui, "SerialTransport", LoopbackTransport)
    monkeypatch.setattr(ui, "list_ports", lambda: [("loop://", "回环串口")])
    monkeypatch.setattr(ui, "list_rtt_devices", lambda path: ["Test_M33"])
    failures = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: failures.append(args[-1]))
    settings_store = SettingsStore(tmp_path / "data")
    settings_store.save_settings(AppSettings(serial=SerialCfg(port="loop://", baud=57600)))
    window = ui.MainWindow(tmp_path)
    window.rtt_bar.apply_config(RttCfg(device="Test_M33", up_channel=2, down_channel=1))
    window.send_panel.chk_hex_send.setChecked(False)
    window.send_panel.chk_crlf.setChecked(False)
    window._show_run_summary = lambda stats: None

    def wait_for(predicate):
        deadline = monotonic() + 3
        while not predicate() and monotonic() < deadline:
            app.processEvents()
            QTest.qWait(5)
        assert predicate(), failures

    def last_rx_has(payload):
        return any(direction == "RX" and payload in data for _, direction, data in window._raw_log)

    release_write = Event()
    try:
        window._act_toggle_port.trigger()
        wait_for(lambda: window._connection is not None and window._connection.opened)
        first = window._connection
        window.send_panel.send_edit.setPlainText("serial")
        window.send_panel.btn_send.click()
        wait_for(lambda: last_rx_has(b"serial"))

        window._start_batch([SendItem(text="old-batch", delay_ms=10000)], RunConfig(loops=0), [])
        wait_for(lambda: last_rx_has(b"old-batch"))
        window.send_panel.chk_timed.setChecked(True)
        assert window._timed_timer.isActive()

        file_entered = Event()
        old_write = first.transport.write

        def pause_write(data):
            file_entered.set()
            release_write.wait(timeout=3)
            return old_write(data)

        monkeypatch.setattr(first.transport, "write", pause_write)
        source = tmp_path / "send.bin"
        source.write_bytes(b"old-file" * 300)
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kw: (str(source), ""))
        window._send_file()
        wait_for(file_entered.is_set)
        assert window._file_progress is not None

        window._mode_combo.setCurrentIndex(window._mode_combo.findData("rtt"))
        assert window.settings.connection_mode == "rtt" and window._connection is None
        assert first.stopped.is_set() and not window._timed_timer.isActive()
        assert not window.send_panel.chk_timed.isChecked() and window._file_progress is None
        assert window.serial_bar.isHidden() and not window.rtt_bar.isHidden()
        assert last_rx_has(b"serial")
        window.rtt_bar._connect.click()
        wait_for(lambda: window._connection is not None and window._connection.opened)
        release_write.set()

        window.send_panel.send_edit.setPlainText("RTT")
        window.send_panel.btn_send.click()
        wait_for(lambda: last_rx_has(b"RTT"))
        assert b"".join(data for ch, data in probe.writes) == b"RTT"
        assert all(ch == 1 for ch, data in probe.writes)
        with pytest.raises(TransportError, match="连接已断开"):
            window._send_bytes(first, b"stale")
        saved = settings_store.load_settings()
        assert saved.connection_mode == "rtt"
        assert saved.rtt.device == "Test_M33" and saved.rtt.up_channel == 2
        assert saved.rtt.device_history == ["Test_M33"]
        assert saved.serial.port == "loop://" and saved.serial.baud == 57600

        window._mode_actions["serial"].trigger()
        assert window._connection is None and window.settings.connection_mode == "serial"
        assert window.serial_bar.config().baud == 57600 and last_rx_has(b"RTT")
        window._act_toggle_port.trigger()
        wait_for(lambda: window._connection is not None and window._connection.opened)
        window.send_panel.send_edit.setPlainText("serial-again")
        window.send_panel.btn_send.click()
        wait_for(lambda: last_rx_has(b"serial-again"))
        assert not failures
    finally:
        release_write.set()
        window.close()
