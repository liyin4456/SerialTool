"""回归测试串口后台退出、重连和端口错误。"""
import os
import sys
from queue import Queue
from time import monotonic, time

import pytest

from serial_tool.core import transport


def _worker_that_can_exit(pipe, options):
    port = options[0]
    # 模拟 Windows 原生栈溢出的退出码，无需触发系统崩溃处理。
    exit_code = -1073741571 if sys.platform == "win32" else 7
    if port == "crash-on-open":
        pipe.send(("stage", "打开和初始化（QSerialPort.open）"))
        os._exit(exit_code)
    pipe.send(("opened", {"cts": 1, "dsr": 0, "ri": 0, "cd": 0}))
    try:
        while True:
            action, value = pipe.recv()
            if action == "write":
                if port == "crash-on-write":
                    os._exit(exit_code)
                pipe.send(("rx", (monotonic(), time(), value)))
                pipe.send(("reply", (True, len(value))))
            else:
                pipe.send(("reply", (True, None)))
    except EOFError:
        pass
    finally:
        pipe.close()


def test_worker_exit_on_open_allows_retry(monkeypatch):
    monkeypatch.setattr(transport, "run_serial_worker", _worker_that_can_exit)
    serial = transport.SerialTransport()
    try:
        detail = "0xC00000FD" if sys.platform == "win32" else "退出代码 7"
        with pytest.raises(transport.TransportError, match=detail) as error:
            serial.open("crash-on-open")
        assert "QSerialPort.open" in str(error.value)
        if sys.platform == "win32":
            assert "Windows 兼容连接失败" in str(error.value)
            assert "CreateFileW" in str(error.value)
        assert not serial.is_open()

        serial.open("loopback")
        assert serial.is_open() and serial.signals()["cts"] == 1
        serial.set_dtr(True)
        serial.set_rts(True)
        sent = bytes(range(256)) * 20
        assert serial.write(sent) == len(sent)
        received = bytearray()
        while len(received) < len(sent):
            received.extend(serial.rx_queue.get(timeout=2)[2])
        assert bytes(received) == sent
    finally:
        serial.close()


def _compatibility_loopback(pipe, options):
    _worker_that_can_exit(pipe, ("loopback", *options[1:]))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows COM compatibility")
def test_stack_overflow_switches_to_compatibility_worker(monkeypatch):
    monkeypatch.setattr(transport, "run_serial_worker", _worker_that_can_exit)
    monkeypatch.setattr(transport, "run_windows_serial_worker", _compatibility_loopback)
    serial = transport.SerialTransport()
    try:
        serial.open("crash-on-open", baudrate=57600)
        assert serial.is_open() and serial.compatibility_mode
        assert serial.baudrate == 57600
        assert serial.write(b"\x00\xff") == 2
        assert serial.rx_queue.get(timeout=2)[2] == b"\x00\xff"
    finally:
        serial.close()
    assert not serial.compatibility_mode


def test_worker_exit_while_connected_reports_disconnect(monkeypatch):
    monkeypatch.setattr(transport, "run_serial_worker", _worker_that_can_exit)
    serial = transport.SerialTransport()
    errors = Queue()
    serial.on_error = errors.put
    try:
        serial.open("crash-on-write")
        with pytest.raises(transport.TransportError):
            serial.write(b"request")
        assert "串口后台意外退出" in errors.get(timeout=2)
        assert not serial.is_open()
    finally:
        serial.close()


def test_missing_port_reports_open_failure():
    serial = transport.SerialTransport()
    devices = {name for name, _ in transport.list_ports()}
    if sys.platform == "win32":
        port = next(name for i in range(250, 1000) if (name := f"COM{i}") not in devices)
    else:
        port = "/dev/serialtool-missing-port"
    try:
        with pytest.raises(transport.TransportError, match="端口不存在"):
            serial.open(port)
        assert not serial.is_open()
    finally:
        serial.close()
