"""帧解析与分包测试。"""
import pytest

from serial_tool.core.framing import (
    HexParseError,
    Packetizer,
    bytes_to_hex,
    parse_ascii,
    parse_hex,
    substitute_variables,
)


def test_parse_hex_basic():
    assert parse_hex("A5 5A 00") == bytes.fromhex("A55A00")
    assert parse_hex("a5-5a\n00") == bytes.fromhex("A55A00")
    assert parse_hex("") == b""
    assert parse_hex("  \n ") == b""


def test_parse_hex_errors():
    with pytest.raises(HexParseError):
        parse_hex("A55")  # 奇数
    with pytest.raises(HexParseError):
        parse_hex("GG")  # 非法字符


def test_parse_ascii_escapes():
    assert parse_ascii("AT\\r\\n") == b"AT\r\n"
    assert parse_ascii("a\\x41b") == b"aAb"
    assert parse_ascii("tab\\there") == b"tab\there"
    assert parse_ascii("back\\\\slash") == b"back\\slash"
    assert parse_ascii("中文") == "中文".encode("utf-8")


def test_parse_ascii_bad_escape():
    with pytest.raises(HexParseError):
        parse_ascii("\\xZZ")
    with pytest.raises(HexParseError):
        parse_ascii("\\x4")  # 不足两位


def test_bytes_to_hex():
    assert bytes_to_hex(bytes.fromhex("a55a")) == "A5 5A"
    assert bytes_to_hex(b"") == ""


def test_substitute_variables_ascii():
    now = 1765340000.0  # 固定时刻
    out = substitute_variables("n{seq}", False, seq=7, now=now)
    assert out == "n7"
    out = substitute_variables("{date}", False, now=now)
    assert len(out) == 8 and out.isdigit()


def test_substitute_variables_hex_is_hex_safe():
    out = substitute_variables("{seq}", True, seq=12, now=1765340000.0)
    assert parse_hex(out) == b"12"  # "12" 的 ASCII 的 HEX


def test_packetizer_gap():
    pk = Packetizer(gap_ms=20)
    # 包1：两个分片连续到达
    assert pk.feed(b"AAA", mono=0.000, wall=100.0) == []
    assert pk.feed(b"BBB", mono=0.010, wall=100.1) == []
    # 超过 20ms 空闲后 poll 应输出包1
    done = pk.poll(mono=0.050)
    assert done == [(100.0, b"AAABBB")]
    # 包2：新数据
    assert pk.feed(b"CC", mono=0.060, wall=101.0) == []
    # 新数据到达且中间空闲超时 -> 先闭合包2 再开包3
    done = pk.feed(b"DD", mono=0.200, wall=102.0)
    assert done == [(101.0, b"CC")]
    assert pk.flush() == [(102.0, b"DD")]


def test_packetizer_max_packet_chunking():
    pk = Packetizer(gap_ms=20)
    big = b"\x00" * (64 * 1024 + 10)
    done = pk.feed(big, mono=0.0, wall=50.0)
    assert len(done) == 1
    assert len(done[0][1]) == 64 * 1024
    assert pk.flush() == [(50.0, b"\x00" * 10)]
