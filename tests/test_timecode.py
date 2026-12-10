from fractions import Fraction

import pytest

from fcp_assist_mcp.errors import FcpAssistError
from fcp_assist_mcp.fcpxml.timecode import (
    format_time,
    format_time_on_grid,
    parse_time,
    parse_user_time,
    snap_to_frame,
)


def test_parse_fraction_and_integer():
    assert parse_time("342/24s") == Fraction(342, 24)
    assert parse_time("3600s") == Fraction(3600)
    assert parse_time("0s") == 0
    assert parse_time("1001/30000s") == Fraction(1001, 30000)


@pytest.mark.parametrize("bad", ["", "12", "1/0s", "abc", "1.5s", "1/2/3s", "9" * 40 + "s"])
def test_parse_time_rejects_bad_input(bad):
    with pytest.raises(FcpAssistError):
        parse_time(bad)


def test_format_time_roundtrip_is_exact():
    for text in ["0s", "3600s", "1001/30000s", "7/24s"]:
        assert format_time(parse_time(text)) == text


def test_user_time_decimal_is_exact_not_float():
    # 0.1 は 2 進浮動小数では正確に表せないが、ここでは 1/10 になる
    assert parse_user_time("0.1") == Fraction(1, 10)
    assert parse_user_time("12.5s") == Fraction(25, 2)
    assert parse_user_time("-0.5") == Fraction(-1, 2)
    assert parse_user_time("300/24s") == Fraction(25, 2)


@pytest.mark.parametrize("bad", ["", "1e3", "1,5", "NaN", "inf", "12.5.1", None, 3])
def test_user_time_rejects_bad_input(bad):
    with pytest.raises(FcpAssistError):
        parse_user_time(bad)


def test_snap_floors_to_frame_grid_without_rounding_error():
    fd = Fraction(1001, 30000)
    snapped = snap_to_frame(Fraction(5), fd)  # 5 秒 -> 149 フレーム目 (149*1001/30000 = 4.9715...)
    assert snapped == 149 * fd
    assert snapped <= 5 < snapped + fd
    assert snap_to_frame(snapped, fd) == snapped  # すでに境界ならそのまま


def test_format_on_grid_keeps_value_and_uses_frame_denominator():
    assert format_time_on_grid(Fraction(1001, 100), 30000) == "300300/30000s"
    assert format_time_on_grid(Fraction(4), 24) == "96/24s"
    assert format_time_on_grid(Fraction(0), 24) == "0s"
    # 値は変わらない
    assert parse_time(format_time_on_grid(Fraction(1001, 100), 30000)) == Fraction(1001, 100)
    # 揃えられない値は約分した形
    assert format_time_on_grid(Fraction(1, 7), 24) == "1/7s"


def test_raw_denominator_keeps_the_unreduced_form():
    from fcp_assist_mcp.fcpxml.timecode import raw_denominator

    assert raw_denominator("100/3000s") == 3000
    assert raw_denominator("1001/30000s") == 30000
    assert raw_denominator("3600s") is None
    assert raw_denominator("garbage") is None
    assert raw_denominator("1/0s") is None
