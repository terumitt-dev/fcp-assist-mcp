"""FCPXML の時間。浮動小数にせず、分数 (Fraction) のまま扱う。"""

from __future__ import annotations

import re
from fractions import Fraction

from ..errors import FcpAssistError

# FCPXML の時間表記: "342/24s", "3600s", "0s"
_FCPXML_TIME = re.compile(r"^(-?\d{1,18})(?:/(\d{1,18}))?s$")
# 利用者が入力する秒: "12", "12.5", "12.5s"
_DECIMAL_SECONDS = re.compile(r"^(-?\d{1,12})(?:\.(\d{1,9}))?s?$")


def parse_time(text: str) -> Fraction:
    """FCPXML の時間表記 (例: "1001/30000s") を Fraction にする。"""
    match = _FCPXML_TIME.match(text.strip()) if isinstance(text, str) else None
    if not match:
        raise FcpAssistError(
            f"時間の形式を読めません: {text!r}",
            hint='FCPXML の時間表記 ("342/24s" や "3600s") で指定してください。',
        )
    numerator = int(match.group(1))
    denominator = int(match.group(2)) if match.group(2) is not None else 1
    if denominator == 0:
        raise FcpAssistError(f"時間の分母が 0 です: {text!r}")
    return Fraction(numerator, denominator)


def parse_user_time(text: str) -> Fraction:
    """利用者が指定する時間を Fraction にする。

    "342/24s" のような分数表記と、"12.5" や "12.5s" のような秒 (小数) を受け付ける。
    小数は 10 進数として厳密に分数へ変換する (2 進浮動小数を経由しない)。
    """
    if not isinstance(text, str):
        raise FcpAssistError("時間は文字列で指定してください。")
    stripped = text.strip()
    if _FCPXML_TIME.match(stripped):
        return parse_time(stripped)
    match = _DECIMAL_SECONDS.match(stripped)
    if not match:
        raise FcpAssistError(
            f"時間の形式を読めません: {text!r}",
            hint='秒 ("12.5") か FCPXML の時間表記 ("300/24s") で指定してください。',
        )
    whole, frac = match.group(1), match.group(2) or ""
    # "-0.5" のように符号つきでも int("-05") = -5 となり、-5/10 で正しく -0.5 になる
    return Fraction(int(whole + frac), 10 ** len(frac))


def format_time(value: Fraction) -> str:
    """Fraction を FCPXML の時間表記にする。"""
    if value.denominator == 1:
        return f"{value.numerator}s"
    return f"{value.numerator}/{value.denominator}s"


def format_time_on_grid(value: Fraction, denominator: int) -> str:
    """FCP の書き方に合わせ、分母を denominator (例: 30000) に揃えて書く。

    値は変わらない (分数として等しい)。揃えられない値は、約分した形で書く。
    """
    if value == 0:
        return "0s"
    scaled = value * denominator
    if scaled.denominator == 1:
        return f"{scaled.numerator}/{denominator}s"
    return format_time(value)


def raw_denominator(text: str) -> int | None:
    """時間表記の、約分する前の分母を返す ("100/3000s" なら 3000)。分母がなければ None。

    FCP は "100/3000s" のように、フレームレートに応じた分母で書く。
    Fraction にすると 1/30 に約分されてしまうため、元の書き方を知るために使う。
    """
    match = _FCPXML_TIME.match(text.strip()) if isinstance(text, str) else None
    if not match or match.group(2) is None:
        return None
    denominator = int(match.group(2))
    return denominator if denominator > 0 else None


def snap_to_frame(value: Fraction, frame_duration: Fraction) -> Fraction:
    """value を、フレーム境界のうち手前側 (切り捨て) に揃える。分数のまま計算する。"""
    if frame_duration <= 0:
        raise FcpAssistError("フレーム長が 0 以下です。")
    return (value // frame_duration) * frame_duration


def to_seconds(value: Fraction) -> float:
    """表示用の秒 (近似)。計算には使わない。"""
    return round(float(value), 3)
