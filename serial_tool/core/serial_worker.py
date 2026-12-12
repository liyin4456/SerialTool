"""在子进程中管理 Qt 串口，原生驱动异常只影响当前连接。"""
from __future__ import annotations

import sys
import time
from multiprocessing.connection import Connection

from PySide6.QtCore import QCoreApplication, QIODeviceBase, Qt, QTimer
from PySide6.QtSerialPort import QSerialPort

_Error = QSerialPort.SerialPortError
_DISCONNECT_ERRORS = {
    _Error.DeviceNotFoundError, _Error.PermissionError, _Error.ReadError,
    _Error.ResourceError, _Error.NotOpenError,
}
_SIGNALS = {
    "cts": QSerialPort.PinoutSignal.ClearToSendSignal,
    "dsr": QSerialPort.PinoutSignal.DataSetReadySignal,
    "ri": QSerialPort.PinoutSignal.RingIndicatorSignal,
    "cd": QSerialPort.PinoutSignal.DataCarrierDetectSignal,
}


def _configure(port: QSerialPort, settings: tuple) -> bool:
    baudrate, bytesize, parity, stopbits, flow = settings
    parity_mode = {
        "N": QSerialPort.Parity.NoParity,
        "O": QSerialPort.Parity.OddParity,
        "E": QSerialPort.Parity.EvenParity,
        "M": QSerialPort.Parity.MarkParity,
        "S": QSerialPort.Parity.SpaceParity,
    }
    stop_mode = {
        1: QSerialPort.StopBits.OneStop,
        1.5: QSerialPort.StopBits.OneAndHalfStop,
        2: QSerialPort.StopBits.TwoStop,
    }
    flow_mode = {
        "none": QSerialPort.FlowControl.NoFlowControl,
        "rtscts": QSerialPort.FlowControl.HardwareControl,
        "xonxoff": QSerialPort.FlowControl.SoftwareControl,
    }
    return (
        port.setBaudRate(baudrate)
        and port.setDataBits(QSerialPort.DataBits(bytesize))
        and port.setParity(parity_mode[parity])
        and port.setStopBits(stop_mode[stopbits])
        and port.setFlowControl(flow_mode[flow])
    )


def _open_error(port: QSerialPort) -> str:
    if port.error() == _Error.PermissionError:
        return "拒绝访问，端口可能被其他程序占用"
    if port.error() == _Error.DeviceNotFoundError:
        return "端口不存在，请刷新端口列表"
    return port.errorString()


def _pinout(port: QSerialPort) -> dict[str, int]:
    pins = port.pinoutSignals()
    return {name: int(bool(pins & pin)) for name, pin in _SIGNALS.items()}


def _write(port: QSerialPort, data: bytes) -> int:
    accepted = port.write(data)
    if accepted < 0:
        raise OSError(port.errorString())
    deadline = time.monotonic() + 2.0
    while port.bytesToWrite():
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        if remaining_ms and port.waitForBytesWritten(remaining_ms):
            continue
        written = max(0, accepted - port.bytesToWrite())
        reason = port.errorString()
        timed_out = port.error() in (_Error.TimeoutError, _Error.NoError)
        port.clear(QSerialPort.Direction.Output)
        if written:
            return written
        raise OSError("写入超时，请检查流控和目标设备" if timed_out else reason)
    return accepted


def run_serial_worker(pipe: Connection, options: tuple) -> None:
    if sys.platform == "win32":
        from ctypes import windll

        # 端口驱动崩溃时，子进程直接退出，由主窗口报告连接错误。
        windll.kernel32.SetErrorMode(0x0001 | 0x0002)

    name, baudrate, bytesize, parity, stopbits, flow, rts, dtr = options
    app = QCoreApplication(["SerialTool"])
    port = QSerialPort(name)

    def send(kind: str, value) -> bool:
        try:
            pipe.send((kind, value))
            return True
        except (OSError, EOFError):
            app.quit()
            return False

    def receive() -> None:
        data = bytes(port.readAll())
        if data:
            send("rx", (time.monotonic(), time.time(), data))

    def disconnected(error: QSerialPort.SerialPortError) -> None:
        if error in _DISCONNECT_ERRORS:
            send("error", f"{name} 已断开：{port.errorString()}")
            app.quit()

    def handle_command() -> None:
        try:
            if not pipe.poll():
                return
            action, value = pipe.recv()
        except (OSError, EOFError):
            app.quit()
            return

        label = "串口写入" if action == "write" else f"设置 {action.upper()}"
        try:
            if action == "write":
                result = _write(port, value)
            else:
                if not lines[action](value):
                    reason = "RTS 由硬件流控管理" if action == "rts" and flow == "rtscts" else port.errorString()
                    raise OSError(reason)
                result = None
        except Exception as exc:
            send("reply", (False, f"{label}失败：{exc}"))
        else:
            send("reply", (True, result))

    try:
        if not send("stage", "准备 Qt 串口参数"):
            return
        if not _configure(port, (baudrate, bytesize, parity, stopbits, flow)):
            send("error", f"{name} 参数设置失败：{port.errorString()}")
            return
        if not send("stage", "打开和初始化（QSerialPort.open）"):
            return
        if not port.open(QIODeviceBase.OpenModeFlag.ReadWrite):
            send("error", f"{name} 打开失败：{_open_error(port)}")
            return

        # 某些转接器不支持主动控制这些引脚，仍可正常使用串口收发。
        if not send("stage", "设置 DTR"):
            return
        port.setDataTerminalReady(dtr)
        if flow != "rtscts":
            if not send("stage", "设置 RTS"):
                return
            port.setRequestToSend(rts)
        lines = {"rts": port.setRequestToSend, "dtr": port.setDataTerminalReady}
        port.readyRead.connect(receive)
        port.errorOccurred.connect(disconnected)
        if not send("stage", "读取 CTS/DSR 等线路状态"):
            return
        if not send("opened", _pinout(port)):
            return

        commands = QTimer()
        commands.setTimerType(Qt.TimerType.PreciseTimer)
        commands.timeout.connect(handle_command)
        commands.start(5)
        status = QTimer()
        status.timeout.connect(lambda: send("signals", _pinout(port)))
        status.start(500)
        app.exec()
    except Exception as exc:
        send("error", f"{name} 串口后台错误：{exc}")
    finally:
        if port.isOpen():
            port.close()
        pipe.close()
