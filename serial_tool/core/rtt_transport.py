"""通过本机 SEGGER J-Link 驱动收发 RTT 数据。"""
from __future__ import annotations

import re
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path

from serial_tool.config.schema import RttCfg
from serial_tool.core.transport import Transport, TransportError

CHANNEL_TIMEOUT_S = 8.0
WRITE_IDLE_TIMEOUT_S = 1.0


def _registered_dll_paths(library_name: str) -> list[Path]:
    if sys.platform != "win32":
        return []

    import winreg

    key_name = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    installations = []
    for hive, view in (
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
        (winreg.HKEY_CURRENT_USER, 0),
    ):
        with suppress(OSError), winreg.OpenKey(hive, key_name, 0, winreg.KEY_READ | view) as root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                with suppress(OSError), winreg.OpenKey(root, winreg.EnumKey(root, index)) as entry:
                    name = winreg.QueryValueEx(entry, "DisplayName")[0]
                    version = re.match(r"J-Link V(\d+)([a-z]?)", name, re.IGNORECASE)
                    if version:
                        directory = winreg.QueryValueEx(entry, "InstallLocation")[0]
                        path = Path(directory) / (library_name + ".dll")
                        if directory and path.is_file():
                            installations.append((int(version[1]), version[2].lower(), path))
    ordered = sorted(installations, key=lambda item: item[:2], reverse=True)
    return list(dict.fromkeys(path for _, _, path in ordered))


def _create_link(dll_path: str):
    try:
        import pylink
    except ImportError as exc:
        raise TransportError("缺少 PyLink 依赖。开发环境请安装 requirements.txt。") from exc

    if dll_path:
        path = Path(dll_path).expanduser()
        if not path.is_file():
            raise TransportError(f"找不到所选 J-Link DLL：{path}")
        library = pylink.Library(dllpath=str(path.resolve()))
    elif sys.platform == "win32":
        candidates = _registered_dll_paths(pylink.Library.get_appropriate_windows_sdk_name())
        library = None
        for path in candidates:
            with suppress(OSError):
                library = pylink.Library(dllpath=str(path))
                if library.dll() is not None:
                    break
        if library is None or library.dll() is None:
            library = pylink.Library()
    else:
        library = pylink.Library()

    if library.dll() is None:
        raise TransportError("找不到 J-Link 驱动。请安装 SEGGER J-Link 软件包，或在 RTT 参数中选择 DLL。")
    return pylink.JLink(lib=library)


def list_rtt_devices(dll_path: str) -> list[str]:
    """读取 J-Link DLL 的设备目录，无需打开探针。"""
    link = _create_link(dll_path)
    names: dict[str, str] = {}
    try:
        for index in range(link.num_supported_devices()):
            device = link.supported_device(index)
            if device.sName:
                with suppress(UnicodeError):
                    name = device.name.strip()
                    if name and name.isprintable():
                        names.setdefault(name.casefold(), name)
    finally:
        link.close()
    return sorted(names.values(), key=str.casefold)


class JLinkRttTransport(Transport):
    def __init__(self) -> None:
        super().__init__()
        self._link = None
        self._reader: threading.Thread | None = None
        self._stop = threading.Event()
        self._driver_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self.up_channel = 0
        self.down_channel: int | None = None
        self._write_size = 0

    @property
    def can_write(self) -> bool:
        return self.down_channel is not None

    def open(self, config: RttCfg, *, cancelled: threading.Event | None = None) -> None:
        self.close()
        self._stop = cancelled if cancelled is not None else threading.Event()
        device = config.device.strip()
        if not device or any(char in device for char in ("\r", "\n", "\0")):
            raise TransportError("请输入 SEGGER J-Link 支持的目标芯片名称。")
        probe_serial = config.probe_serial.strip()
        if probe_serial and (not re.fullmatch(r"[0-9]{1,10}", probe_serial) or not 0 < int(probe_serial) <= 0xffffffff):
            raise TransportError("J-Link 序列号必须是有效的十进制编号。")
        address = config.block_address.strip()
        if address and (not re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]{1,8}", address) or not int(address, 16)):
            raise TransportError("RTT 控制块地址应填写非零十六进制地址，留空则自动查找。")

        link = None
        started = False
        try:
            link = _create_link(config.dll_path.strip())
            from pylink.enums import JLinkInterfaces

            if not probe_serial:
                probes = link.connected_emulators()
                if not probes:
                    raise TransportError("未检测到 USB J-Link 探针，请检查连接。")
                if len(probes) > 1:
                    numbers = "、".join(str(probe.SerialNumber) for probe in probes)
                    raise TransportError(f"检测到多个 J-Link（{numbers}）。请在 RTT 参数中填写要连接的序列号。")
                probe_serial = str(probes[0].SerialNumber)
            self._check_cancelled()
            link.open(serial_no=int(probe_serial))
            link.set_tif(JLinkInterfaces.JTAG if config.interface == "JTAG" else JLinkInterfaces.SWD)
            self._check_cancelled()
            link.connect(device, speed=config.speed_khz)
            self._check_cancelled()
            link.rtt_start(block_address=int(address, 16) if address else None)
            started = True
            self._write_size = self._wait_for_channels(link, config)
            self.up_channel = config.up_channel
            self.down_channel = config.down_channel if self._write_size else None
            self._check_cancelled()
            self._link = link
            self._reader = threading.Thread(target=self._read_loop, name="rtt-reader", daemon=True)
            self._reader.start()
        except Exception as exc:
            self._link = None
            self._reader = None
            if link is not None:
                self._release_link(link, started)
            if isinstance(exc, TransportError):
                raise
            raise TransportError(f"无法连接 J-Link RTT（{device}）：{exc}") from exc

    def _check_cancelled(self) -> None:
        if self._stop.is_set():
            raise TransportError("RTT 连接已取消。")

    def _wait_for_channels(self, link, config: RttCfg) -> int:
        from pylink import JLinkRTTException
        from pylink.enums import JLinkRTTErrors

        deadline = time.monotonic() + CHANNEL_TIMEOUT_S
        up_count = 0
        while time.monotonic() < deadline:
            self._check_cancelled()
            try:
                up_count = link.rtt_get_num_up_buffers()
                if up_count:
                    if not 0 <= config.up_channel < up_count:
                        raise TransportError(f"找不到 RTT Up {config.up_channel}，目标提供的编号为 0–{up_count - 1}。")
                    up = link.rtt_get_buf_descriptor(config.up_channel, up=True)
                    if up.SizeOfBuffer > 0:
                        if not 0 <= config.down_channel < link.rtt_get_num_down_buffers():
                            return 0
                        down = link.rtt_get_buf_descriptor(config.down_channel, up=False)
                        return max(0, min(1024, down.SizeOfBuffer - 1))
            except JLinkRTTException as exc:
                if exc.code != JLinkRTTErrors.RTT_ERROR_CONTROL_BLOCK_NOT_FOUND:
                    raise
            self._stop.wait(0.04)
        if up_count:
            raise TransportError(f"RTT Up {config.up_channel} 尚未启用，请核对目标固件和接收通道。")
        raise TransportError("找不到 RTT 控制块。请确认目标固件已启用 RTT 并在运行，或核对控制块地址。")

    def is_open(self) -> bool:
        return self._link is not None and not self._stop.is_set()

    def close(self) -> None:
        self._stop.set()
        reader, self._reader = self._reader, None
        if reader is not None and reader is not threading.current_thread():
            reader.join()
        with self._driver_lock:
            link, self._link = self._link, None
            if link is not None:
                self._release_link(link, started=True)

    @staticmethod
    def _release_link(link, started: bool) -> None:
        if started:
            with suppress(Exception):
                link.rtt_stop()
        with suppress(Exception):
            link.close()

    def _read_loop(self) -> None:
        from pylink import JLinkRTTException
        from pylink.enums import JLinkRTTErrors

        missing_since = None
        while not self._stop.is_set():
            try:
                with self._driver_lock:
                    data = bytes(self._link.rtt_read(self.up_channel, 4096))
                missing_since = None
            except Exception as exc:
                if isinstance(exc, JLinkRTTException) and exc.code == JLinkRTTErrors.RTT_ERROR_CONTROL_BLOCK_NOT_FOUND:
                    now = time.monotonic()
                    missing_since = now if missing_since is None else missing_since
                    if now - missing_since < CHANNEL_TIMEOUT_S:
                        self._stop.wait(0.04)
                        continue
                if not self._stop.is_set() and self.on_error is not None:
                    self.on_error(f"J-Link RTT 已断开：{exc}")
                self._stop.set()
                return
            if data:
                self.rx_queue.put((time.monotonic(), time.time(), data))
            self._stop.wait(0.002 if data else 0.012)

    def write(self, data: bytes) -> int:
        if not self.is_open():
            raise TransportError("RTT 未连接。")
        if not self.can_write:
            raise TransportError("当前 RTT 通道仅接收，请检查固件和 Down 通道设置。")

        sent = 0
        with self._write_lock:
            deadline = time.monotonic() + WRITE_IDLE_TIMEOUT_S
            while sent < len(data) and not self._stop.is_set():
                try:
                    with self._driver_lock:
                        if self._stop.is_set():
                            break
                        part = data[sent : sent + self._write_size]
                        count = self._link.rtt_write(self.down_channel, part)
                except Exception as exc:
                    if sent:
                        return sent
                    raise TransportError(f"RTT 写入失败：{exc}") from exc
                if count:
                    sent += count
                    deadline = time.monotonic() + WRITE_IDLE_TIMEOUT_S
                elif time.monotonic() >= deadline:
                    break
                else:
                    self._stop.wait(0.01)
        return sent
