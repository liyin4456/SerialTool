"""帧解析：HEX/ASCII 解析、转义、变量替换、空闲分包。

- B4 分包显示：以"接收空闲超时"为界把连续字节归为一个包，一个包只打一个时间戳。
- 单包最大 64KB，超出分块处理（第九节）。
"""
from __future__ import annotations

import re
import time

__all__ = [
    "HexParseError",
    "parse_hex",
    "parse_ascii",
    "bytes_to_hex",
    "bytes_to_text",
    "substitute_variables",
    "Packetizer",
    "MAX_PACKET",
]

MAX_PACKET = 64 * 1024

_ESCAPE_RE = re.compile(
    rb"\\x([0-9a-fA-F]{2})|\\(r|n|t|\\\\|x)"
)


class HexParseError(ValueError):
    """HEX 文本非法。"""

    def __init__(self, message: str, position: int = -1):
        super().__init__(message)
        self.position = position


def parse_hex(text: str) -> bytes:
    """解析 HEX 文本为字节。

    忽略空格、换行、制表符与 ``-``；必须是偶数个十六进制数字。
    """
    cleaned = re.sub(r"[\s\-]+", "", text)
    if not cleaned:
        return b""
    if len(cleaned) % 2 != 0:
        raise HexParseError(f"HEX 长度必须为偶数（当前 {len(cleaned)} 个字符）")
    out = bytearray()
    for i in range(0, len(cleaned), 2):
        chunk = cleaned[i : i + 2]
        try:
            out.append(int(chunk, 16))
        except ValueError:
            raise HexParseError(f"非法 HEX 字符: '{chunk}'", position=i) from None
    return bytes(out)


def parse_ascii(text: str) -> bytes:
    """解析 ASCII 文本，支持转义 ``\\r \\n \\t \\xHH \\\\``；其余字符按 UTF-8 编码。"""
    out = bytearray()
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch != "\\":
            out += ch.encode("utf-8")
            i += 1
            continue
        if i + 1 >= n:
            out += b"\\"
            break
        nxt = text[i + 1]
        if nxt == "r":
            out += b"\r"
            i += 2
        elif nxt == "n":
            out += b"\n"
            i += 2
        elif nxt == "t":
            out += b"\t"
            i += 2
        elif nxt == "\\":
            out += b"\\"
            i += 2
        elif nxt in ("x", "X"):
            hexpart = text[i + 2 : i + 4]
            if len(hexpart) < 2 or not re.fullmatch(r"[0-9a-fA-F]{2}", hexpart):
                raise HexParseError(f"非法 \\x 转义（位置 {i}）", position=i)
            out.append(int(hexpart, 16))
            i += 4
        else:
            # 未知转义：保留原文（反斜杠 + 字符）
            out += ("\\" + nxt).encode("utf-8")
            i += 2
    return bytes(out)


def bytes_to_hex(data: bytes) -> str:
    """``A5 5A`` 形式（空格分隔、大写）。"""
    return " ".join(f"{b:02X}" for b in data)


def bytes_to_text(data: bytes, encoding: str = "utf-8") -> str:
    """按显示编码解码，错误用替换符，不抛异常。"""
    enc = {"gbk": "gbk", "utf-8": "utf-8", "utf8": "utf-8", "ascii": "ascii"}.get(
        encoding.lower(), "utf-8"
    )
    try:
        return data.decode(enc, errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


_ESCAPABLE_CTRL = {"\r": "\\r", "\n": "\\n", "\t": "\\t"}


def substitute_variables(text: str, is_hex: bool, seq: int = 0, now: float | None = None) -> str:
    """D12 变量替换：``{date}`` ``{time}`` ``{ms}`` ``{seq}``。

    - ``{date}`` -> ``YYYYMMDD``
    - ``{time}`` -> ``HHMMSS``
    - ``{ms}``   -> 毫秒 3 位
    - ``{seq}``  -> 本次运行的发送序号（从 1 起）
    HEX 模式下变量展开为对应 ASCII 的 HEX 表示，保证结果仍是合法 HEX。
    """
    import datetime as _dt

    moment = _dt.datetime.fromtimestamp(now if now is not None else time.time())
    date_s = moment.strftime("%Y%m%d")
    time_s = moment.strftime("%H%M%S")
    ms_s = f"{moment.microsecond // 1000:03d}"
    seq_s = str(seq)

    def expand(value: str) -> str:
        if is_hex:
            return value.encode("ascii").hex().upper()
        return value

    out = text
    out = out.replace("{date}", expand(date_s))
    out = out.replace("{time}", expand(time_s))
    out = out.replace("{ms}", expand(ms_s))
    out = out.replace("{seq}", expand(seq_s))
    return out


class Packetizer:
    """B4：按接收空闲超时分包。

    - ``feed(data, mono, wall)`` 追加字节；``mono`` 为单调时钟（分包判界），
      ``wall`` 为墙钟时间（显示时间戳，取包内第一个字节的到达时刻）。
    - 空闲超过 ``gap_ms`` 后，后到的字节开启新包；
    - ``poll(mono)`` 由 UI 定时调用，关闭空闲超时但暂无新数据的包。
    """

    def __init__(self, gap_ms: int = 20):
        self._gap_ms = max(1, min(2000, int(gap_ms)))
        self._buf = bytearray()
        self._wall: float = 0.0
        self._last_mono: float = 0.0

    @property
    def gap_ms(self) -> int:
        return self._gap_ms

    @gap_ms.setter
    def gap_ms(self, value: int) -> None:
        self._gap_ms = max(1, min(2000, int(value)))

    def _idle_exceeded(self, mono: float) -> bool:
        return self._buf and (mono - self._last_mono) * 1000.0 > self._gap_ms

    def feed(self, data: bytes, mono: float, wall: float) -> list[tuple[float, bytes]]:
        done: list[tuple[float, bytes]] = []
        if not data:
            return done
        if self._idle_exceeded(mono):
            done.append((self._wall, bytes(self._buf)))
            self._buf.clear()
        if not self._buf:
            self._wall = wall
        self._buf += data
        self._last_mono = mono
        # 单包最大 64KB，超出分块
        while len(self._buf) >= MAX_PACKET:
            done.append((self._wall, bytes(self._buf[:MAX_PACKET])))
            del self._buf[:MAX_PACKET]
            self._wall = wall
        return done

    def poll(self, mono: float) -> list[tuple[float, bytes]]:
        """空闲超时后吐出最后一个包。"""
        if self._idle_exceeded(mono):
            pkt = bytes(self._buf)
            self._buf.clear()
            return [(self._wall, pkt)]
        return []

    def flush(self) -> list[tuple[float, bytes]]:
        """强制输出剩余字节（如串口关闭时）。"""
        if not self._buf:
            return []
        pkt = bytes(self._buf)
        self._buf.clear()
        return [(self._wall, pkt)]
