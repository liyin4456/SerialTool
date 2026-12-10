"""校验算法测试：含提示词第六节自检用例。"""
import pytest

from serial_tool.core import checksum
from serial_tool.core.checksum import ChecksumError, append, compute, select_scope

# 提示词 6.2 自检用例
PROMPT_CASES = [
    (
        "A55A001F00020000FEFF07114953524331323633333030303031373037",
        "A55A001F00020000FEFF0711495352433132363333303030303137303777FF",
    ),
    (
        "A55A001F00020000080000114953524331323633333030303031373037",
        "A55A001F000200000800001149535243313236333330303030313730374009",
    ),
]


@pytest.mark.parametrize("payload,expected", PROMPT_CASES)
def test_modbus_prompt_vectors(payload, expected):
    data = bytes.fromhex(payload)
    frame = append("modbus_crc16", data)
    assert frame.hex().upper() == expected


def test_modbus_check_vector_123456789():
    # CRC-16/MODBUS 标准校验串 "123456789" -> 0x4B37（低字节先发 37 4B）
    assert compute("modbus_crc16", b"123456789") == bytes.fromhex("374B")
    assert compute("modbus_crc16", b"123456789", lo_first=False) == bytes.fromhex("4B37")


def test_crc16_ccitt_false_vector():
    # CRC-16/CCITT-FALSE "123456789" -> 0x29B1（高字节先发 29 B1）
    assert compute("crc16_ccitt", b"123456789") == bytes.fromhex("29B1")


def test_sum8_xor8():
    assert compute("sum8", bytes.fromhex("0102FF")) == bytes([0x02])  # 0x102 & 0xFF
    assert compute("xor8", bytes.fromhex("0F0F01")) == bytes([0x01])


def test_none():
    assert compute("none", b"1234") == b""
    assert append("none", b"1234") == b"1234"


def test_custom_equals_modbus():
    data = bytes.fromhex(PROMPT_CASES[0][0])
    custom = compute(
        "custom", data, poly=0x8005, init=0xFFFF, refin=True, refout=True, xorout=0, lo_first=True
    )
    assert custom == compute("modbus_crc16", data)


def test_custom_equals_ccitt():
    custom = compute(
        "custom", b"123456789", poly=0x1021, init=0xFFFF, refin=False, refout=False, xorout=0,
        lo_first=False,
    )
    assert custom == compute("crc16_ccitt", b"123456789")


def test_select_scope():
    data = b"ABCDEF"
    assert select_scope(data, "all") == data
    assert select_scope(data, "skip_n", 2) == b"CDEF"
    assert select_scope(data, "skip_n", 0) == data
    with pytest.raises(ChecksumError):
        select_scope(data, "bad")


def test_unknown_algorithm():
    with pytest.raises(ChecksumError):
        compute("nope", b"")


def test_registry_lists():
    names = checksum.list_algorithms()
    for expected in ("none", "modbus_crc16", "crc16_ccitt", "sum8", "xor8", "custom"):
        assert expected in names
    displays = dict(checksum.display_names())
    assert displays["modbus_crc16"] == "MODBUS CRC16"
