"""Windows 兼容串口后台，逐项配置串口设备并使用同步收发。"""
from __future__ import annotations

import re
import struct
import time
import _winapi
from ctypes import WinDLL, WinError, byref, create_string_buffer, get_last_error, wintypes
from multiprocessing.connection import Connection

_kernel = WinDLL("kernel32", use_last_error=True)
_device_io_control = _kernel.DeviceIoControl
_device_io_control.argtypes = (
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
    wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD, wintypes.LPVOID,
)
_device_io_control.restype = wintypes.BOOL

# Windows SDK ntddser.h。CTL_CODE(FILE_DEVICE_SERIAL_PORT, function, METHOD_BUFFERED, FILE_ANY_ACCESS)。
def _serial_control(function: int) -> int:
    return (0x1B << 16) | (function << 2)


_SET_BAUD_RATE = _serial_control(1)
_SET_LINE_CONTROL = _serial_control(3)
_SET_TIMEOUTS = _serial_control(7)
_SET_DTR = _serial_control(9)
_CLEAR_DTR = _serial_control(10)
_SET_RTS = _serial_control(12)
_CLEAR_RTS = _serial_control(13)
_SET_CHARS = _serial_control(23)
_GET_HANDFLOW = _serial_control(24)
_SET_HANDFLOW = _serial_control(25)

_DTR_CONTROL = 0x01
_CTS_HANDSHAKE = 0x08
_AUTO_TRANSMIT = 0x01
_AUTO_RECEIVE = 0x02
_RTS_CONTROL = 0x40
_RTS_HANDSHAKE = 0x80
_PARITY = {"N": 0, "O": 1, "E": 2, "M": 3, "S": 4}
_STOP_BITS = {1: 0, 1.5: 1, 2: 2}
_READ_SIZE = 16384


def _ioctl(handle: int, code: int, data: bytes = b"", out_size: int = 0) -> bytes:
    out = create_string_buffer(out_size) if out_size else None
    transferred = wintypes.DWORD()
    if not _device_io_control(handle, code, data or None, len(data), out, out_size, byref(transferred), None):
        raise WinError(get_last_error())
    return out.raw[:transferred.value] if out is not None else b""


def _configure(handle: int, settings: tuple, stage) -> None:
    baud, bits, parity, stop, flow, rts, dtr = settings
    stage("设置波特率（IOCTL_SERIAL_SET_BAUD_RATE）")
    _ioctl(handle, _SET_BAUD_RATE, struct.pack("<I", baud))
    stage("设置数据位、校验和停止位（IOCTL_SERIAL_SET_LINE_CONTROL）")
    _ioctl(handle, _SET_LINE_CONTROL, struct.pack("BBB", _STOP_BITS[stop], _PARITY[parity], bits))

    handshake = _DTR_CONTROL if dtr else 0
    flags = _RTS_CONTROL if rts else 0
    xon_limit = xoff_limit = 0
    if flow != "none":
        stage("读取流控阈值（IOCTL_SERIAL_GET_HANDFLOW）")
        _, _, xon_limit, xoff_limit = struct.unpack("<IIii", _ioctl(handle, _GET_HANDFLOW, out_size=16))
    if flow == "rtscts":
        handshake |= _CTS_HANDSHAKE
        flags = _RTS_HANDSHAKE
    elif flow == "xonxoff":
        stage("设置 XON/XOFF 字符（IOCTL_SERIAL_SET_CHARS）")
        _ioctl(handle, _SET_CHARS, bytes((0, 0, 0, 0, 0x11, 0x13)))
        flags |= _AUTO_TRANSMIT | _AUTO_RECEIVE
    stage("设置流控和输出线（IOCTL_SERIAL_SET_HANDFLOW）")
    _ioctl(handle, _SET_HANDFLOW, struct.pack("<IIii", handshake, flags, xon_limit, xoff_limit))

    # MAXDWORD + 两个零让 ReadFile 只返回当前队列中的字节。
    stage("设置读写超时（IOCTL_SERIAL_SET_TIMEOUTS）")
    _ioctl(handle, _SET_TIMEOUTS, struct.pack("<5I", 0xFFFFFFFF, 0, 0, 0, 2000))


def _read(handle: int) -> bytes:
    data, status = _winapi.ReadFile(handle, _READ_SIZE)
    if status:
        raise WinError(status)
    return data


def _command(handle: int, flow: str, action: str, value):
    if action == "write":
        count, status = _winapi.WriteFile(handle, value)
        if status:
            raise WinError(status)
        if not count and value:
            raise OSError("写入超时，请检查流控和目标设备")
        return count

    if action == "rts":
        if flow == "rtscts":
            raise OSError("RTS 由硬件流控管理")
        code = _SET_RTS if value else _CLEAR_RTS
    else:
        code = _SET_DTR if value else _CLEAR_DTR
    _ioctl(handle, code)


def run_windows_serial_worker(pipe: Connection, options: tuple) -> None:
    _kernel.SetErrorMode(0x0001 | 0x0002)
    name, *settings = options
    flow = settings[4]
    handle = None
    phase = "打开设备（CreateFileW）"

    def stage(label: str) -> None:
        nonlocal phase
        phase = label
        pipe.send(("stage", label))

    try:
        stage(phase)
        if re.fullmatch(r"COM[1-9]\d*", name, re.IGNORECASE) is None:
            raise OSError("Windows 兼容模式需要 COM 端口")
        handle = _winapi.CreateFile(
            "\\\\.\\" + name, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
            0, 0, _winapi.OPEN_EXISTING, 0, 0,
        )
        _configure(handle, settings, stage)
        stage("开始接收（ReadFile）")
        data = _read(handle)
        pipe.send(("opened", {"cts": 0, "dsr": 0, "ri": 0, "cd": 0}))
        last_heartbeat = time.monotonic()
        while True:
            if data:
                pipe.send(("rx", (time.monotonic(), time.time(), data)))
            if pipe.poll(0 if len(data) == _READ_SIZE else 0.01):
                action, value = pipe.recv()
                label = "串口写入（WriteFile）" if action == "write" else f"设置 {action.upper()}"
                stage(label)
                try:
                    result = _command(handle, flow, action, value)
                except OSError as exc:
                    pipe.send(("reply", (False, f"{label}失败：{exc}")))
                else:
                    pipe.send(("reply", (True, result)))
                stage("接收数据（ReadFile）")
            now = time.monotonic()
            if now - last_heartbeat >= 0.5:
                pipe.send(("heartbeat", None))
                last_heartbeat = now
            data = _read(handle)
    except (EOFError, BrokenPipeError):
        pass
    except Exception as exc:
        try:
            pipe.send(("error", f"{phase}失败：{exc}"))
        except (EOFError, OSError):
            pass
    finally:
        if handle is not None:
            _winapi.CloseHandle(handle)
        pipe.close()
