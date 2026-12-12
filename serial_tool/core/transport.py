"""传输接口和运行在独立进程中的串口连接。"""
from __future__ import annotations

import queue
import sys
import threading
import time
from abc import ABC, abstractmethod
from multiprocessing import get_context
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from typing import Callable

from PySide6.QtSerialPort import QSerialPortInfo

from serial_tool.core.serial_worker import run_serial_worker
if sys.platform == "win32":
    from serial_tool.core.win_serial import run_windows_serial_worker

__all__ = ["TransportError", "Transport", "SerialTransport", "list_ports", "PARITY_MAP", "STOPBITS_MAP"]

PARITY_MAP = {"N": "N", "None": "N", "O": "O", "Odd": "O", "E": "E", "Even": "E",
              "M": "M", "Mark": "M", "S": "S", "Space": "S"}
STOPBITS_MAP = {"1": 1, "1.0": 1, "1.5": 1.5, "2": 2}
_NO_SIGNALS = dict.fromkeys(("cts", "dsr", "ri", "cd"), 0)
_OPEN_TIMEOUT = 10.0
_RESPONSE_TIMEOUT = 5.0
_STATUS_STACK_OVERFLOW = 0xC00000FD
# 每次只发送一个请求，限制消息长度以便在后台失去响应时仍可以取消。
_WRITE_CHUNK = 4096


class TransportError(Exception):
    """传输层错误，message 面向用户可读。"""


class _SerialWorkerExit(TransportError):
    def __init__(self, message: str, exit_code: int | None) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class Transport(ABC):
    """统一传输接口：open/close/write/is_open + 接收队列。"""

    def __init__(self) -> None:
        # (monotonic, wall_time, data)
        self.rx_queue: "queue.Queue[tuple[float, float, bytes]]" = queue.Queue()
        self.on_error: Callable[[str], None] | None = None
        self.on_closed: Callable[[str], None] | None = None

    @abstractmethod
    def open(self, **kwargs) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def write(self, data: bytes) -> int: ...

    @abstractmethod
    def is_open(self) -> bool: ...

    @property
    def can_write(self) -> bool:
        return True


def list_ports() -> list[tuple[str, str]]:
    """枚举串口，返回 (设备名, 显示名) 列表。"""
    result: list[tuple[str, str]] = []
    for info in QSerialPortInfo.availablePorts():
        name = info.portName()
        if name:
            desc = info.description().replace(f"({name})", "").strip()
            result.append((name, f"{name} {desc}" if desc else name))
    return sorted(result)


class _SerialSession:
    def __init__(self, name: str, pipe: Connection, process: BaseProcess) -> None:
        self.name = name
        self.pipe = pipe
        self.process = process
        self.stopped = threading.Event()
        self.listener: threading.Thread | None = None
        self.command_lock = threading.Lock()
        self.replies: queue.Queue = queue.Queue()
        self.signals = _NO_SIGNALS
        self.failure = ""
        self.stage = "启动串口后台"
        self.compatibility_mode = False

    def receive(self):
        try:
            if self.pipe.poll(0.05):
                message = self.pipe.recv()
                if message[0] == "stage":
                    self.stage = message[1]
                return message
        except (EOFError, OSError) as exc:
            raise self.exit_error() from exc
        if self.process.exitcode is not None:
            raise self.exit_error()
        return None

    def exit_error(self) -> _SerialWorkerExit:
        self.process.join(timeout=0.2)
        code = self.process.exitcode
        detail = self.stage
        if code is not None:
            if sys.platform == "win32":
                code &= 0xFFFFFFFF
                if code == _STATUS_STACK_OVERFLOW:
                    detail += "，Windows 调用栈溢出 0xC00000FD"
                elif code:
                    detail += f"，退出代码 0x{code:08X}"
            elif code:
                detail += f"，退出代码 {code}"
        return _SerialWorkerExit(f"{self.name} 串口后台意外退出（{detail}）", code)

    def request(self, action: str, value):
        # 调用方持有 command_lock，后台返回的应答始终对应当前请求。
        if self.stopped.is_set():
            raise TransportError(self.failure or "串口已关闭")
        try:
            self.pipe.send((action, value))
        except (EOFError, OSError) as exc:
            raise TransportError(self.failure or "串口后台连接已断开") from exc

        while not self.stopped.is_set():
            try:
                ok, result = self.replies.get(timeout=0.05)
            except queue.Empty:
                continue
            if not ok:
                raise TransportError(result)
            return result
        raise TransportError(self.failure or "串口已关闭")

    def close(self) -> None:
        self.stopped.set()
        listener = self.listener
        if listener is not None and listener.ident is not None and listener is not threading.current_thread():
            listener.join(timeout=0.3)
        with self.command_lock:
            self.pipe.close()
        self.process.join(timeout=0.15)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(timeout=0.5)
        if not self.process.is_alive():
            self.process.close()


class SerialTransport(Transport):
    """将串口后台的二进制收发和线路状态转为统一传输接口。"""

    def __init__(self) -> None:
        super().__init__()
        self._session: _SerialSession | None = None
        self._lifecycle_lock = threading.Lock()
        self.port_name: str = ""
        self.baudrate: int = 115200

    def open(
        self,
        port: str,
        baudrate: int = 115200,
        bytesize: int = 8,
        parity: str = "N",
        stopbits=1,
        flow: str = "none",
        rts: bool = False,
        dtr: bool = False,
        cancelled: threading.Event | None = None,
        **_extra,
    ) -> None:
        parity = PARITY_MAP.get(parity, "N")
        stopbits = STOPBITS_MAP.get(str(stopbits), stopbits)
        try:
            baudrate, bytesize = int(baudrate), int(bytesize)
        except (TypeError, ValueError, OverflowError) as exc:
            raise TransportError(f"{port} 波特率或数据位无效") from exc
        if not (0 < baudrate <= 0x7FFFFFFF and 5 <= bytesize <= 8 and stopbits in (1, 1.5, 2)):
            raise TransportError(f"{port} 波特率、数据位或停止位无效")
        if flow not in ("none", "rtscts", "xonxoff"):
            flow = "none"

        with self._lifecycle_lock:
            self._close()
            options = (port, baudrate, bytesize, parity, stopbits, flow, bool(rts), bool(dtr))
            try:
                session = self._open_worker(run_serial_worker, options, cancelled)
            except _SerialWorkerExit as qt_error:
                if sys.platform != "win32" or qt_error.exit_code != _STATUS_STACK_OVERFLOW:
                    raise
                try:
                    session = self._open_worker(run_windows_serial_worker, options, cancelled)
                except TransportError as win_error:
                    if cancelled is not None and cancelled.is_set():
                        raise
                    raise TransportError(f"{qt_error}\nWindows 兼容连接失败：{win_error}") from win_error
                session.compatibility_mode = True

            try:
                session.listener = threading.Thread(
                    target=self._read_loop, args=(session,), name="serial-reader", daemon=True,
                )
                session.listener.start()
            except BaseException:
                session.close()
                raise
            self.port_name, self.baudrate = port, baudrate
            self._session = session

    @staticmethod
    def _open_worker(target, options: tuple, cancelled: threading.Event | None) -> _SerialSession:
        port = options[0]
        if cancelled is not None and cancelled.is_set():
            raise TransportError(f"已取消连接 {port}")
        context = get_context("spawn")
        pipe, child_pipe = context.Pipe()
        process = context.Process(target=target, args=(child_pipe, options), daemon=True)
        try:
            process.start()
        except (OSError, RuntimeError) as exc:
            pipe.close()
            raise TransportError(f"{port} 无法启动串口后台：{exc}") from exc
        finally:
            child_pipe.close()

        session = _SerialSession(port, pipe, process)
        try:
            deadline = time.monotonic() + _OPEN_TIMEOUT
            while time.monotonic() < deadline:
                if cancelled is not None and cancelled.is_set():
                    raise TransportError(f"已取消连接 {port}")
                message = session.receive()
                if message is None:
                    continue
                kind, value = message
                if kind == "error":
                    raise TransportError(value)
                if kind == "opened":
                    session.signals = value
                    session.stage = "收发数据"
                    return session
            raise TransportError(f"{port} 打开超时（{session.stage}），请检查串口设备和驱动")
        except BaseException:
            session.close()
            raise

    @property
    def compatibility_mode(self) -> bool:
        session = self._session
        return session is not None and session.compatibility_mode

    def close(self) -> None:
        with self._lifecycle_lock:
            self._close()

    def _close(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            session.close()

    def is_open(self) -> bool:
        session = self._session
        return session is not None and not session.stopped.is_set()

    def write(self, data: bytes) -> int:
        session = self._session
        if session is None or session.stopped.is_set():
            raise TransportError("串口未打开")
        written = 0
        with session.command_lock:
            for offset in range(0, len(data), _WRITE_CHUNK):
                chunk = data[offset:offset + _WRITE_CHUNK]
                try:
                    count = session.request("write", chunk)
                except TransportError:
                    if written:
                        return written
                    raise
                written += count
                if count < len(chunk):
                    break
        return written

    def _read_loop(self, session: _SerialSession) -> None:
        last_message = time.monotonic()
        try:
            while not session.stopped.is_set():
                message = session.receive()
                if message is None:
                    if time.monotonic() - last_message >= _RESPONSE_TIMEOUT:
                        raise TransportError(f"{session.name} 串口后台无响应，可以重新连接")
                    continue
                last_message = time.monotonic()
                kind, value = message
                if kind == "rx":
                    self.rx_queue.put(value)
                elif kind == "reply":
                    session.replies.put(value)
                elif kind == "signals":
                    session.signals = value
                elif kind == "error":
                    raise TransportError(value)
        except TransportError as exc:
            if session.stopped.is_set():
                return
            session.failure = str(exc)
            session.stopped.set()
            for callback in (self.on_error, self.on_closed):
                if callback is not None:
                    try:
                        callback(session.failure)
                    except Exception:
                        pass

    def signals(self) -> dict[str, int]:
        """返回 {'cts': 0/1, 'dsr': 0/1, ...}，串口关闭时全 0。"""
        session = self._session
        return (session.signals if session is not None and not session.stopped.is_set() else _NO_SIGNALS).copy()

    def set_rts(self, value: bool) -> None:
        self._set_line("rts", value)

    def set_dtr(self, value: bool) -> None:
        self._set_line("dtr", value)

    def _set_line(self, action: str, value: bool) -> None:
        session = self._session
        if session is not None and not session.stopped.is_set():
            with session.command_lock:
                session.request(action, bool(value))
