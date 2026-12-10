"""校验算法注册表。

扩展点：新增算法只需用 ``@register("name")`` 装饰一个函数，
UI 中的校验下拉框会自动出现该项，不需要改任何界面代码。

约定：
- 被装饰函数签名 ``fn(data: bytes, **params) -> bytes``，返回值为**待追加的校验字节**；
- 多字节校验值的字节序由 ``lo_first`` 参数控制（True=低字节先发，标准 MODBUS 习惯）；
- ``compute()`` 不修改原始数据；``append()`` 将校验字节追加到帧尾。
"""
from __future__ import annotations

from typing import Callable

__all__ = [
    "ChecksumError",
    "register",
    "compute",
    "append",
    "list_algorithms",
    "display_names",
    "select_scope",
]


class ChecksumError(ValueError):
    """校验算法名或参数非法。"""


_REGISTRY: dict[str, dict] = {}


def register(name: str, *, display: str = "", lo_first: bool = True, **defaults):
    """注册校验算法。``defaults`` 为该算法的默认参数，可被调用时覆盖。"""

    def deco(fn: Callable[..., bytes]):
        _REGISTRY[name] = {
            "func": fn,
            "display": display or name,
            "lo_first_default": lo_first,
            "defaults": dict(defaults),
        }
        return fn

    return deco


def list_algorithms() -> list[str]:
    """返回全部算法内部名（注册顺序）。"""
    return list(_REGISTRY.keys())


def display_names() -> list[tuple[str, str]]:
    """返回 [(内部名, 显示名), ...]，供 UI 下拉框使用。"""
    return [(k, v["display"]) for k, v in _REGISTRY.items()]


def compute(name: str, data: bytes, *, lo_first: bool | None = None, **params) -> bytes:
    """按算法名计算校验字节（只返回校验字节本身，不追加）。"""
    if name not in _REGISTRY:
        raise ChecksumError(f"未知校验算法: {name}")
    entry = _REGISTRY[name]
    merged = {**entry["defaults"], **params}
    if lo_first is None:
        lo_first = entry["lo_first_default"]
    try:
        return bytes(entry["func"](data, lo_first=lo_first, **merged))
    except TypeError as exc:
        raise ChecksumError(f"算法 {name} 参数非法: {exc}") from exc


def append(name: str, data: bytes, *, lo_first: bool | None = None, **params) -> bytes:
    """计算校验并追加到帧尾，返回完整帧。"""
    return data + compute(name, data, lo_first=lo_first, **params)


def select_scope(data: bytes, scope: str = "all", skip_n: int = 0) -> bytes:
    """C5 计算范围：全部字节 / 跳过前 N 字节。"""
    if scope == "all":
        return data
    if scope == "skip_n":
        n = max(0, int(skip_n))
        return data[n:]
    raise ChecksumError(f"未知计算范围: {scope}")


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------

def _reflect(value: int, width: int) -> int:
    result = 0
    for i in range(width):
        if value & (1 << i):
            result |= 1 << (width - 1 - i)
    return result


def _u16(value: int, lo_first: bool) -> bytes:
    value &= 0xFFFF
    return bytes([value & 0xFF, value >> 8]) if lo_first else bytes([value >> 8, value & 0xFF])


def _crc16_generic(
    data: bytes,
    *,
    poly: int,
    init: int,
    refin: bool,
    refout: bool,
    xorout: int,
    lo_first: bool,
) -> bytes:
    """width=16 通用 CRC（Rocksoft 模型参数）。refin=True 时按反射法处理输入字节。"""
    crc = init & 0xFFFF
    if refin:
        rpoly = _reflect(poly, 16)
        for byte in data:
            crc ^= byte
            for _ in range(8):
                crc = (crc >> 1) ^ rpoly if crc & 1 else (crc >> 1) & 0xFFFF
    else:
        for byte in data:
            crc ^= byte << 8
            for _ in range(8):
                crc = ((crc << 1) ^ poly) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    if refout != refin:
        crc = _reflect(crc, 16)
    crc ^= xorout & 0xFFFF
    return _u16(crc, lo_first)


# ---------------------------------------------------------------------------
# 内置算法
# ---------------------------------------------------------------------------

@register("none", display="None", lo_first=True)
def _none(data: bytes, **_params) -> bytes:
    return b""


@register("modbus_crc16", display="MODBUS CRC16", lo_first=True)
def _modbus(data: bytes, *, lo_first: bool = True, **_params) -> bytes:
    """MODBUS CRC16：poly 0xA001(反射)、init 0xFFFF、结果不取反、低字节先发。"""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else (crc >> 1) & 0xFFFF
    return _u16(crc, lo_first)


@register("crc16_ccitt", display="CRC16-CCITT", lo_first=False)
def _ccitt(data: bytes, *, lo_first: bool = False, **_params) -> bytes:
    """CRC16-CCITT-FALSE：poly 0x1021、init 0xFFFF、不反射、不取反。"""
    return _crc16_generic(
        data, poly=0x1021, init=0xFFFF, refin=False, refout=False, xorout=0, lo_first=lo_first
    )


@register("sum8", display="累加和(1字节)", lo_first=True)
def _sum8(data: bytes, **_params) -> bytes:
    return bytes([sum(data) & 0xFF])


@register("xor8", display="异或(1字节)", lo_first=True)
def _xor8(data: bytes, **_params) -> bytes:
    acc = 0
    for byte in data:
        acc ^= byte
    return bytes([acc])


@register(
    "custom",
    display="自定义",
    lo_first=True,
    poly=0x1021,
    init=0xFFFF,
    refin=False,
    refout=False,
    xorout=0x0000,
)
def _custom(
    data: bytes,
    *,
    poly: int,
    init: int,
    refin: bool,
    refout: bool,
    xorout: int,
    lo_first: bool,
    **_params,
) -> bytes:
    """用户自定义 CRC16：多项式/初值/反射/取反/字节序均可配。"""
    return _crc16_generic(
        data,
        poly=int(poly),
        init=int(init),
        refin=bool(refin),
        refout=bool(refout),
        xorout=int(xorout),
        lo_first=lo_first,
    )
