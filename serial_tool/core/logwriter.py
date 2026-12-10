"""E1/E2 全量日志：按 ``时间戳,方向,长度,HEX,ASCII`` 逐行追加。

- 默认存 ``logs/YYYY-MM-DD.log``，单文件超过 50MB 自动切分（-1/-2 后缀）；
- 写日志失败（磁盘满/无权限）只提示一次，不中断收发。
"""
from __future__ import annotations

import datetime as _dt
import threading
from pathlib import Path
from typing import Callable

from serial_tool.core.framing import bytes_to_hex, bytes_to_text

__all__ = ["LogWriter"]

DEFAULT_MAX_BYTES = 50 * 1024 * 1024


class LogWriter:
    def __init__(
        self,
        base_dir: str | Path,
        max_bytes: int = DEFAULT_MAX_BYTES,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self._base_dir = Path(base_dir)
        self._max_bytes = max_bytes
        self._on_error = on_error
        self._lock = threading.Lock()
        self._fh = None
        self._path: Path | None = None
        self._enabled = False
        self._error_reported = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def current_path(self) -> Path | None:
        return self._path

    def open(self) -> bool:
        """开启日志。成功返回 True。"""
        with self._lock:
            if self._enabled:
                return True
            try:
                self._base_dir.mkdir(parents=True, exist_ok=True)
                path = self._pick_path()
                self._fh = open(path, "a", encoding="utf-8", newline="")
                self._path = path
                self._enabled = True
                self._error_reported = False
                return True
            except OSError as exc:
                self._report(f"日志文件打开失败: {exc}")
                self._fh = None
                self._enabled = False
                return False

    def close(self) -> None:
        with self._lock:
            self._enabled = False
            if self._fh is not None:
                try:
                    self._fh.flush()
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None

    def log_rx(self, wall_ts: float, data: bytes) -> None:
        self._write(wall_ts, "收", data)

    def log_tx(self, wall_ts: float, data: bytes) -> None:
        self._write(wall_ts, "发", data)

    def log_text(self, wall_ts: float, message: str) -> None:
        """写一条纯文本备注（如"用户中止"）。"""
        stamp = _fmt_ts(wall_ts)
        self._emit(f"{stamp},备注,0,,{message}\n")

    # -- 内部 -------------------------------------------------------------

    def _pick_path(self) -> Path:
        day = _dt.datetime.now().strftime("%Y-%m-%d")
        base = self._base_dir / f"{day}.log"
        if not base.exists() or base.stat().st_size < self._max_bytes:
            return base
        idx = 1
        while True:
            cand = self._base_dir / f"{day}-{idx}.log"
            if not cand.exists() or cand.stat().st_size < self._max_bytes:
                return cand
            idx += 1

    def _write(self, wall_ts: float, direction: str, data: bytes) -> None:
        stamp = _fmt_ts(wall_ts)
        hexs = bytes_to_hex(data)
        ascii_s = bytes_to_text(data, "utf-8").replace("\r", "\\r").replace("\n", "\\n")
        self._emit(f"{stamp},{direction},{len(data)},{hexs},{ascii_s}\n")

    def _emit(self, line: str) -> None:
        with self._lock:
            if not self._enabled or self._fh is None:
                return
            try:
                self._fh.write(line)
                self._fh.flush()
                if self._fh.tell() >= self._max_bytes:
                    self._fh.close()
                    self._fh = open(self._pick_path(), "a", encoding="utf-8", newline="")
            except OSError as exc:
                self._report(f"日志写入失败（已停止记录，不影响收发）: {exc}")
                try:
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None
                self._enabled = False

    def _report(self, message: str) -> None:
        if self._error_reported:
            return
        self._error_reported = True
        if self._on_error:
            try:
                self._on_error(message)
            except Exception:
                pass


def _fmt_ts(wall_ts: float) -> str:
    moment = _dt.datetime.fromtimestamp(wall_ts)
    return f"{moment.strftime('%Y-%m-%d %H:%M:%S')}.{moment.microsecond // 1000:03d}"
