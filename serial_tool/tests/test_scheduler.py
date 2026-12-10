"""调度器测试：顺序、延时、循环、等应答、失败策略、中止。"""
import threading
import time

from serial_tool.core.scheduler import (
    POLICY_ABORT,
    POLICY_RETRY,
    POLICY_SKIP,
    RunConfig,
    Scheduler,
    SendItem,
)


class FakePort:
    def __init__(self):
        self.sent = []
        self.lock = threading.Lock()

    def send(self, data: bytes) -> int:
        with self.lock:
            self.sent.append(data)
        return len(data)


def run_to_finish(sched: Scheduler, timeout=5.0):
    t0 = time.monotonic()
    while sched.is_running() and time.monotonic() - t0 < timeout:
        time.sleep(0.005)
    assert not sched.is_running(), "调度器未在预期时间内结束"


def make_sched(port: FakePort, collect: dict | None = None):
    sched = Scheduler(send_fn=port.send)
    collect = collect if collect is not None else {}
    collect.setdefault("done", [])
    collect.setdefault("finished", [])
    collect.setdefault("rounds", [])
    sched.on_item_done = lambda idx, item, ok, msg: collect["done"].append((idx, ok, msg))
    sched.on_round_finished = lambda n, st: collect["rounds"].append((n, st.success, st.failed))
    sched.on_finished = lambda st: collect["finished"].append(st)
    return sched


def test_order_delay_and_stats():
    port = FakePort()
    collect = {}
    sched = make_sched(port, collect)
    items = [
        SendItem(text="AA", is_hex=True, delay_ms=30, source_index=0),
        SendItem(text="BB", is_hex=True, delay_ms=0, source_index=1),
    ]
    assert sched.start(items, RunConfig(loops=1))
    run_to_finish(sched)
    assert [s.hex().upper() for s in port.sent] == ["AA", "BB"]
    st = collect["finished"][0]
    assert (st.total, st.success, st.failed) == (2, 2, 0)
    assert st.elapsed_ms >= 30  # 第一条延时


def test_crc_appended_and_scope():
    port = FakePort()
    sched = make_sched(port)
    # 'A55A' + MODBUS CRC = 77 FF？不，直接用已知向量
    items = [SendItem(text="A55A001F00020000FEFF07114953524331323633333030303031373037",
                      is_hex=True)]
    sched.start(items, RunConfig(crc_mode="modbus_crc16", crc_lo_first=True))
    run_to_finish(sched)
    assert port.sent[0].hex().upper().endswith("77FF")


def test_row_crc_overrides_global():
    port = FakePort()
    sched = make_sched(port)
    items = [SendItem(text="A55A", is_hex=True, crc_mode="none")]
    sched.start(items, RunConfig(crc_mode="modbus_crc16"))
    run_to_finish(sched)
    assert port.sent[0] == bytes.fromhex("A55A")  # 行级 none 覆盖全局


def test_variable_substitution_seq():
    port = FakePort()
    sched = make_sched(port)
    items = [SendItem(text="{seq}", is_hex=True)]  # HEX 模式 -> "1" -> 0x31
    sched.start(items, RunConfig())
    run_to_finish(sched)
    assert port.sent == [b"1"]


def test_loop_counts():
    port = FakePort()
    collect = {}
    sched = make_sched(port, collect)
    items = [SendItem(text="A1", is_hex=True)]
    sched.start(items, RunConfig(loops=3, loop_gap_ms=5))
    run_to_finish(sched)
    assert len(port.sent) == 3
    st = collect["finished"][0]
    assert (st.total, st.success, st.rounds) == (3, 3, 3)
    assert len(collect["rounds"]) == 3


def test_expect_any_success_and_timeout_fail():
    port = FakePort()
    collect = {}
    sched = make_sched(port, collect)
    ok_item = SendItem(text="A1", is_hex=True, expect="ANY", expect_timeout_ms=500)
    fail_item = SendItem(text="A2", is_hex=True, expect="ANY", expect_timeout_ms=50)
    sched.start([ok_item, fail_item], RunConfig(fail_policy=POLICY_SKIP))

    def feeder():
        time.sleep(0.05)
        sched.feed_rx(b"RESP")

    threading.Thread(target=feeder, daemon=True).start()
    run_to_finish(sched)
    st = collect["finished"][0]
    assert (st.total, st.success, st.failed) == (2, 1, 1)
    assert st.failures[0][0] == fail_item.source_index
    assert "超时" in st.failures[0][1]


def test_expect_hex_prefix_match_and_mismatch():
    port = FakePort()
    collect = {}
    sched = make_sched(port, collect)
    good = SendItem(text="A1", is_hex=True, expect="01 02", expect_timeout_ms=500)
    bad = SendItem(text="A2", is_hex=True, expect="0102", expect_timeout_ms=500)
    sched.start([good, bad], RunConfig(fail_policy=POLICY_SKIP))

    def feeder():
        # 第一条应答匹配；第二条应答不匹配
        time.sleep(0.05)
        sched.feed_rx(bytes.fromhex("0102AA"))
        time.sleep(0.05)
        sched.feed_rx(bytes.fromhex("0304"))

    threading.Thread(target=feeder, daemon=True).start()
    run_to_finish(sched)
    st = collect["finished"][0]
    assert (st.success, st.failed) == (1, 1)
    assert "不匹配" in st.failures[0][1]


def test_fail_policy_abort():
    port = FakePort()
    collect = {}
    sched = make_sched(port, collect)
    items = [
        SendItem(text="A1", is_hex=True, expect="ANY", expect_timeout_ms=30, source_index=0),
        SendItem(text="A2", is_hex=True, source_index=1),
    ]
    sched.start(items, RunConfig(fail_policy=POLICY_ABORT))
    run_to_finish(sched)
    st = collect["finished"][0]
    assert st.aborted
    assert len(port.sent) == 1  # 第二条不再发


def test_fail_policy_retry():
    port = FakePort()
    collect = {}
    sched = make_sched(port, collect)
    item = SendItem(text="A1", is_hex=True, expect="ANY", expect_timeout_ms=30, source_index=0)
    sched.start([item], RunConfig(fail_policy=POLICY_RETRY, retry_max=2))
    run_to_finish(sched)
    st = collect["finished"][0]
    assert len(port.sent) == 3  # 首发 + 2 次重试
    assert (st.success, st.failed) == (0, 1)


def test_stop_aborts_promptly():
    port = FakePort()
    collect = {}
    sched = make_sched(port, collect)
    items = [SendItem(text="A1", is_hex=True, delay_ms=5000) for _ in range(10)]
    sched.start(items, RunConfig())
    time.sleep(0.05)
    t0 = time.monotonic()
    sched.stop()
    run_to_finish(sched)
    assert time.monotonic() - t0 < 1.0
    st = collect["finished"][0]
    assert st.aborted
    assert len(port.sent) < 10


def test_append_crlf_ascii_only():
    port = FakePort()
    sched = make_sched(port)
    items = [
        SendItem(text="ate 7", is_hex=False, source_index=0),   # ASCII -> 追加 CRLF
        SendItem(text="A55A", is_hex=True, source_index=1),      # HEX -> 不追加
    ]
    sched.start(items, RunConfig(append_crlf=True))
    run_to_finish(sched)
    assert port.sent[0] == b"ate 7\r\n"
    assert port.sent[1] == bytes.fromhex("A55A")


def test_append_crlf_after_checksum():
    port = FakePort()
    sched = make_sched(port)
    items = [SendItem(text="AA", is_hex=True, source_index=0)]  # HEX 行不追加
    sched.start(items, RunConfig(append_crlf=True, crc_mode="sum8"))
    run_to_finish(sched)
    assert port.sent[0] == bytes.fromhex("AAAA")  # AA + sum8(AA)=AA，无 CRLF


def test_invalid_hex_marks_failure():
    port = FakePort()
    collect = {}
    sched = make_sched(port, collect)
    items = [SendItem(text="ZZ", is_hex=True, source_index=5)]
    sched.start(items, RunConfig(fail_policy=POLICY_SKIP))
    run_to_finish(sched)
    st = collect["finished"][0]
    assert st.failed == 1 and st.failures[0][0] == 5
    assert port.sent == []
