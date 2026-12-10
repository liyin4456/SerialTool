"""传输抽象与串口实现。

- 接收：独立读线程 -> ``queue.Queue``，UI 定时批量刷新（绝不直接操作控件）。
- 发送：带锁的 ``write``，可从 UI 线程或调度线程调用。
- 传输方式扩展（TCP/UDP）：继承 :class:`Transport` 即可，调度器不感知。
"""
from __future__ import annotations

import queue
import threading
import time
from abc import ABC, abstractmethod
from typing import Callable

__all__ = ["TransportError", "Transport", "SerialTransport", "list_ports", "PARITY_MAP", "STOPBITS_MAP"]

PARITY_MAP = {"N": "N", "None": "N", "O": "O", "Odd": "O", "E": "E", "Even": "E",
              "M": "M", "Mark": "M", "S": "S", "Space": "S"}

STOPBITS_MAP = {"1": 1, "1.0": 1, "1.5": 1.5, "2": 2}

FLOW_MAP = {"none": (False, False), "rtscts": (True, False), "xonxoff": (False, True)}


class TransportError(Exception):
    """传输层错误，message 面向用户可读。"""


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


def list_ports() -> list[tuple[str, str]]:
    """枚举串口，返回 [(设备名, 显示名)]，显示名形如 ``COM26 Silicon Labs CP210x``。"""
    from serial.tools import list_ports as _lp

    result: list[tuple[str, str]] = []
    for info in sorted(_lp.comports(), key=lambda p: p.device):
        desc = (info.description or "").strip()
        # 去掉描述里重复的 "(COMx)"
        dev = info.device
        if f"({dev})" in desc:
            desc = desc.replace(f"({dev})", "").strip()
        display = f"{dev} {desc}" if desc else dev
        result.append((dev, display))
    return result


class SerialTransport(Transport):
    """pyserial 封装：后台线程读取，收发队列投递。"""

    def __init__(self) -> None:
        super().__init__()
        self._ser = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._write_lock = threading.Lock()
        self._meta_lock = threading.Lock()
        self.port_name: str = ""
        self.baudrate: int = 115200

    # -- 生命周期 ---------------------------------------------------------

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
        **_extra,
    ) -> None:
        import serial

        if self.is_open():
            self.close()

        parity = PARITY_MAP.get(parity, "N")
        try:
            stopbits = STOPBITS_MAP.get(str(stopbits), stopbits)
        except (TypeError, ValueError):
            stopbits = 1
        rtscts, xonxoff = FLOW_MAP.get(flow, (False, False))

        try:
            ser = serial.Serial()
            ser.port = port
            ser.baudrate = int(baudrate)
            ser.bytesize = int(bytesize)
            ser.parity = parity
            ser.stopbits = stopbits
            ser.rtscts = rtscts
            ser.xonxoff = xonxoff
            ser.timeout = 0.05
            ser.write_timeout = 2.0
            ser.open()
        except serial.SerialException as exc:
            raise TransportError(self._friendly_error(port, exc)) from exc
        except (ValueError, OSError) as exc:
            raise TransportError(f"{port} 参数非法: {exc}") from exc

        try:
            ser.dtr = bool(dtr)
            ser.rts = bool(rts)
        except (serial.SerialException, OSError):
            pass  # 部分 USB 转串不支持，忽略

        with self._meta_lock:
            self._ser = ser
            self.port_name = port
            self.baudrate = int(baudrate)
            self._running = True
        self._thread = threading.Thread(target=self._read_loop, name="serial-reader", daemon=True)
        self._thread.start()

    def close(self) -> None:
        with self._meta_lock:
            self._running = False
            ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def is_open(self) -> bool:
        with self._meta_lock:
            return self._ser is not None and self._ser.is_open

    # -- 收发 -------------------------------------------------------------

    def write(self, data: bytes) -> int:
        with self._meta_lock:
            ser = self._ser
        if ser is None or not ser.is_open:
            raise TransportError("串口未打开")
        with self._write_lock:
            try:
                return int(ser.write(data))
            except Exception as exc:  # serial.SerialTimeoutException / SerialException
                raise TransportError(f"串口写入失败: {exc}") from exc

    def _read_loop(self) -> None:
        import serial

        while True:
            with self._meta_lock:
                ser = self._ser
                running = self._running
            if not running or ser is None:
                return
            try:
                waiting = ser.in_waiting
                data = ser.read(waiting if waiting else 1)
            except (serial.SerialException, OSError, ValueError) as exc:
                self._fail(f"串口已断开: {exc}")
                return
            if data:
                self.rx_queue.put((time.monotonic(), time.time(), data))

    def _fail(self, message: str) -> None:
        with self._meta_lock:
            self._running = False
            ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        if self.on_error:
            try:
                self.on_error(message)
            except Exception:
                pass
        if self.on_closed:
            try:
                self.on_closed(message)
            except Exception:
                pass

    # -- 线路状态 / 控制线 --------------------------------------------------

    def signals(self) -> dict:
        """返回 {'cts': 0/1, 'dsr': 0/1, ...}，串口关闭时全 0。"""
        with self._meta_lock:
            ser = self._ser
        if ser is None or not ser.is_open:
            return {"cts": 0, "dsr": 0, "ri": 0, "cd": 0}
        try:
            return {
                "cts": int(bool(ser.cts)),
                "dsr": int(bool(ser.dsr)),
                "ri": int(bool(ser.ri)),
                "cd": int(bool(ser.cd)),
            }
        except Exception:
            return {"cts": 0, "dsr": 0, "ri": 0, "cd": 0}

    def set_rts(self, value: bool) -> None:
        with self._meta_lock:
            ser = self._ser
        if ser is not None and ser.is_open:
            try:
                ser.rts = bool(value)
            except Exception as exc:
                raise TransportError(f"设置 RTS 失败: {exc}") from exc

    def set_dtr(self, value: bool) -> None:
        with self._meta_lock:
            ser = self._ser
        if ser is not None and ser.is_open:
            try:
                ser.dtr = bool(value)
            except Exception as exc:
                raise TransportError(f"设置 DTR 失败: {exc}") from exc

    @staticmethod
    def _friendly_error(port: str, exc: Exception) -> str:
        text = str(exc)
        if "Access is denied" in text or "拒绝访问" in text or "PermissionError" in text:
            return f"{port} 打开失败：拒绝访问（可能被其他程序占用）"
        if "FileNotFoundError" in text or "系统找不到" in text or "No such file" in text:
            return f"{port} 打开失败：端口不存在（请刷新端口列表）"
        return f"{port} 打开失败：{text}"
