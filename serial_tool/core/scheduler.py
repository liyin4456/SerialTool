"""批量/循环/等应答调度器（纯逻辑，不依赖 Qt，可单测）。

调度语义（第八节，必须与 UI 表现一致）：
1. 按行顺序遍历；``enabled=False`` 的行在 UI 组装时已剔除。
2. 发送前按行配置计算校验并追加（行级覆盖全局）。
3. 发送后等待 ``delay_ms``；若该行配置了期望应答，则改为等待应答或
   ``expect_timeout_ms`` 超时。
4. 任一步骤收到"停止"指令，立即终止，不再发下一条，日志记录"用户中止"。
5. 循环执行时，每轮结束回调汇总，再等"轮间隔"进入下一轮。
6. 所有发送动作与时间计算使用 ``time.monotonic()``，避免时间跳变导致时序错乱。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from serial_tool.core import checksum
from serial_tool.core.framing import HexParseError, parse_ascii, parse_hex, substitute_variables

__all__ = ["SendItem", "RunConfig", "RunStats", "Scheduler"]

EXPECT_NONE = ""
EXPECT_ANY = "ANY"

POLICY_SKIP = "skip"
POLICY_ABORT = "abort"
POLICY_RETRY = "retry"


@dataclass
class SendItem:
    """一条待发命令（变量未替换，校验未追加）。"""

    text: str = ""
    is_hex: bool = False
    delay_ms: int = 0
    expect: str = ""              # ""=不等应答; "ANY"=任意数据; 其它=期望 HEX 前缀
    expect_timeout_ms: int = 1000
    comment: str = ""
    crc_mode: str | None = None   # None=继承全局
    source_index: int = -1        # 原表行号（汇总/高亮用），UI 装填


@dataclass
class RunConfig:
    """一次批量/循环执行的全局参数。"""

    loops: int = 1                # 0=无限
    loop_gap_ms: int = 0
    fail_policy: str = POLICY_SKIP    # skip | abort | retry
    retry_max: int = 1            # retry 策略下每条最多重试次数
    crc_mode: str = "none"
    crc_lo_first: bool = True
    crc_scope: str = "all"        # all | skip_n
    crc_skip_n: int = 0
    crc_params: dict = field(default_factory=dict)  # 自定义算法参数（poly/init/…）
    append_crlf: bool = False     # 发送加回车：ASCII 发送在帧尾（校验之后）追加 \r\n


@dataclass
class RunStats:
    total: int = 0
    success: int = 0
    failed: int = 0
    rounds: int = 0
    aborted: bool = False
    elapsed_ms: int = 0
    failures: list[tuple[int, str]] = field(default_factory=list)  # (source_index, 原因)


class Scheduler:
    """批量发送调度器。

    - ``send_fn(data) -> int``：实际写串口（线程安全）；
    - ``feed_rx(data)``：由 UI 的接收刷新循环调用，用于匹配期望应答；
    - 回调 ``on_item_start/on_item_done/on_round_finished/on_finished/on_log``
      均在调度线程触发，UI 端必须跨线程投递（信号/队列），不得直接操作控件。
    """

    def __init__(
        self,
        send_fn: Callable[[bytes], int],
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._send_fn = send_fn
        self._now = now_fn
        self.on_item_start: Callable[[int, SendItem], None] | None = None
        self.on_item_done: Callable[[int, SendItem, bool, str], None] | None = None
        self.on_round_finished: Callable[[int, RunStats], None] | None = None
        self.on_finished: Callable[[RunStats], None] | None = None
        self.on_log: Callable[[str], None] | None = None

        self._thread: threading.Thread | None = None
        self._abort = threading.Event()
        self._rx_cond = threading.Condition()
        self._rx_acc = bytearray()
        self._rx_wait = False

    # -- 对外接口 ---------------------------------------------------------

    def start(self, items: list[SendItem], config: RunConfig | None = None) -> bool:
        """启动一次批量执行。已在运行时返回 False。"""
        if self.is_running():
            return False
        cfg = config or RunConfig()
        self._abort.clear()
        self._thread = threading.Thread(
            target=self._run, args=(list(items), cfg), name="send-scheduler", daemon=True
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        """立即中止（Esc / 停止按钮）。"""
        self._abort.set()
        with self._rx_cond:
            self._rx_cond.notify_all()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def feed_rx(self, data: bytes) -> None:
        """接收数据进入应答匹配（无等待时直接丢弃）。"""
        with self._rx_cond:
            if self._rx_wait:
                self._rx_acc += data
                self._rx_cond.notify_all()

    # -- 内部实现 ---------------------------------------------------------

    def _log(self, message: str) -> None:
        if self.on_log:
            try:
                self.on_log(message)
            except Exception:
                pass

    def _sleep(self, ms: float) -> bool:
        """可中断等待；返回 False 表示被中止。"""
        deadline = self._now() + max(0.0, ms) / 1000.0
        while True:
            if self._abort.is_set():
                return False
            remain = deadline - self._now()
            if remain <= 0:
                return True
            self._abort.wait(timeout=min(0.02, remain))

    def _build_frame(self, item: SendItem, seq: int, cfg: RunConfig) -> bytes:
        text = substitute_variables(item.text, item.is_hex, seq=seq)
        raw = parse_hex(text) if item.is_hex else parse_ascii(text)
        mode = item.crc_mode if item.crc_mode not in (None, "", "inherit") else cfg.crc_mode
        frame = raw
        if mode and mode != "none":
            payload = checksum.select_scope(raw, cfg.crc_scope, cfg.crc_skip_n)
            # 计算范围只影响校验值，校验字节仍追加到完整帧尾
            frame = raw + checksum.compute(mode, payload, lo_first=cfg.crc_lo_first, **cfg.crc_params)
        if cfg.append_crlf and not item.is_hex:
            frame += b"\r\n"
        return frame

    def _wait_response(self, item: SendItem) -> tuple[bool, str]:
        """等待期望应答。返回 (是否成功, 说明)。"""
        timeout_s = max(1, item.expect_timeout_ms) / 1000.0
        expect = item.expect.strip()
        if not expect or expect == EXPECT_NONE:
            return True, ""
        want: bytes | None = None
        if expect.upper() != EXPECT_ANY:
            try:
                want = parse_hex(expect)
            except HexParseError as exc:
                return False, f"期望应答 HEX 非法: {exc}"
            if not want:
                return True, ""

        deadline = self._now() + timeout_s
        with self._rx_cond:
            self._rx_acc.clear()
            self._rx_wait = True
        try:
            while True:
                if self._abort.is_set():
                    return False, "用户中止"
                with self._rx_cond:
                    if self._rx_acc:
                        if want is None:
                            return True, "收到应答"
                        if bytes(self._rx_acc).startswith(want):
                            return True, "应答匹配"
                        if len(self._rx_acc) >= len(want):
                            return False, "应答不匹配"
                    remain = deadline - self._now()
                    if remain <= 0:
                        return False, "等待应答超时"
                    self._rx_cond.wait(timeout=min(0.02, remain))
        finally:
            with self._rx_cond:
                self._rx_wait = False
                self._rx_acc.clear()

    def _run(self, items: list[SendItem], cfg: RunConfig) -> None:
        stats = RunStats()
        t0 = self._now()
        seq = 0
        round_no = 0
        try:
            while True:
                if self._abort.is_set():
                    stats.aborted = True
                    break
                round_no += 1
                stats.rounds = round_no
                round_ok = True
                for idx, item in enumerate(items):
                    if self._abort.is_set():
                        stats.aborted = True
                        round_ok = False
                        break
                    stats.total += 1
                    seq += 1
                    ok, msg = self._run_item(idx, item, cfg, stats, seq)
                    if ok:
                        stats.success += 1
                    else:
                        stats.failed += 1
                        stats.failures.append((item.source_index, msg))
                        if cfg.fail_policy == POLICY_ABORT:
                            self._log(f"失败中止流程：{msg}")
                            stats.aborted = True
                            round_ok = False
                            break
                if self.on_round_finished:
                    try:
                        self.on_round_finished(round_no, stats)
                    except Exception:
                        pass
                if stats.aborted:
                    break
                if cfg.loops != 0 and round_no >= cfg.loops:
                    break
                if not round_ok:
                    break
                if not self._sleep(cfg.loop_gap_ms):
                    stats.aborted = True
                    break
        finally:
            stats.elapsed_ms = int((self._now() - t0) * 1000)
            if stats.aborted:
                self._log("用户中止")
            if self.on_finished:
                try:
                    self.on_finished(stats)
                except Exception:
                    pass

    def _run_item(
        self, idx: int, item: SendItem, cfg: RunConfig, stats: RunStats, seq: int
    ) -> tuple[bool, str]:
        attempts = 1 + (cfg.retry_max if cfg.fail_policy == POLICY_RETRY else 0)
        last_msg = ""
        for attempt in range(attempts):
            if self._abort.is_set():
                return False, "用户中止"
            if self.on_item_start:
                try:
                    self.on_item_start(idx, item)
                except Exception:
                    pass
            try:
                frame = self._build_frame(item, seq, cfg)
            except HexParseError as exc:
                last_msg = f"数据解析失败: {exc}"
                self._emit_done(idx, item, False, last_msg)
                return False, last_msg
            except checksum.ChecksumError as exc:
                last_msg = f"校验失败: {exc}"
                self._emit_done(idx, item, False, last_msg)
                return False, last_msg

            try:
                self._send_fn(frame)
            except Exception as exc:
                last_msg = f"发送失败: {exc}"
                self._emit_done(idx, item, False, last_msg)
                if attempt + 1 < attempts:
                    continue
                return False, last_msg

            if item.expect.strip():
                ok, msg = self._wait_response(item)
                if ok:
                    self._emit_done(idx, item, True, msg)
                    return True, msg
                last_msg = msg
                self._emit_done(idx, item, False, msg)
                if attempt + 1 < attempts:
                    self._log(f"重试 {attempt + 2}/{attempts}: {item.comment or item.text}")
                    continue
                return False, last_msg

            # 无应答要求：等待该条的延时
            if not self._sleep(item.delay_ms):
                self._emit_done(idx, item, False, "用户中止")
                return False, "用户中止"
            self._emit_done(idx, item, True, "")
            return True, ""
        return False, last_msg

    def _emit_done(self, idx: int, item: SendItem, ok: bool, msg: str) -> None:
        if self.on_item_done:
            try:
                self.on_item_done(idx, item, ok, msg)
            except Exception:
                pass
