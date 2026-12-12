"""スロー再生の付与 (クリップの分割 + timeMap)。"""

from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET  # noqa: S405
from fractions import Fraction
from pathlib import Path

import pytest

from fcp_assist_mcp import server as srv
from fcp_assist_mcp import service
from fcp_assist_mcp.errors import FcpAssistError
from fcp_assist_mcp.fcpxml.timecode import parse_time


def _spine(path: Path) -> list[ET.Element]:
    root = ET.parse(path).getroot()  # noqa: S314 (テストの自作ファイル)
    seq = root.find(".//sequence")
    assert seq is not None
    return list(seq.find("spine"))  # type: ignore[arg-type]


def _t(element: ET.Element, name: str) -> Fraction:
    return parse_time(element.get(name, "0s"))


def _seq_duration(path: Path) -> Fraction:
    seq = ET.parse(path).getroot().find(".//sequence")  # noqa: S314
    assert seq is not None
    return parse_time(seq.get("duration", "0s"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _frame(projects_dir: Path, name: str) -> Fraction:
    fmt = ET.parse(projects_dir / name).getroot().find(".//format")  # noqa: S314
    assert fmt is not None
    return parse_time(fmt.get("frameDuration", "0s"))


def _assert_invariants(projects_dir: Path, source: str, output: str) -> None:
    """どんな範囲でも守られるべき性質。"""
    before = ET.parse(projects_dir / source).getroot().find(".//spine")  # noqa: S314
    after = _spine(projects_dir / output)
    fd = _frame(projects_dir, source)
    assert before is not None
    old = [c for c in before if c.tag != "transition"]
    new = [c for c in after if c.tag != "transition"]
    # 1. つながり: 各クリップの offset は、直前の offset + duration (隙間も重なりもない)
    for prev, cur in zip(new, new[1:], strict=False):
        assert _t(prev, "offset") + _t(prev, "duration") == _t(cur, "offset"), (
            "つながりが切れている"
        )
    # 2. 境界はすべてフレーム境界
    for clip in new:
        assert _t(clip, "offset") % fd == 0, f"offset がフレーム境界でない: {clip.attrib}"
        assert _t(clip, "duration") % fd == 0, f"duration がフレーム境界でない: {clip.attrib}"
    # 3. 全体の長さの増加 = シーケンスの長さの増加
    delta = sum((_t(c, "duration") for c in new), Fraction(0)) - sum(
        (_t(c, "duration") for c in old), Fraction(0)
    )
    assert _seq_duration(projects_dir / output) - _seq_duration(projects_dir / source) == delta

    # 4. 素材側の長さは保たれる: スローでないクリップの duration と、スローの素材側の長さの合計
    def source_len(c: ET.Element) -> Fraction:
        tm = c.find("timeMap")
        if tm is None:
            return _t(c, "duration")
        a, b = tm.findall("timept")
        speed = (_t(b, "value") - _t(a, "value")) / (_t(b, "time") - _t(a, "time"))
        return _t(c, "duration") * speed

    assert sum((source_len(c) for c in new), Fraction(0)) == sum(
        (_t(c, "duration") for c in old), Fraction(0)
    ), "素材側の長さの合計が変わった"
    # 5. timeMap は 2 点で、先頭が 0 → 0、interp は smooth2
    for clip in new:
        tm = clip.find("timeMap")
        if tm is not None:
            pts = tm.findall("timept")
            assert len(pts) == 2
            assert (pts[0].get("time"), pts[0].get("value")) == ("0s", "0s")
            assert {p.get("interp") for p in pts} == {"smooth2"}


# --- 基本の動作 (sample_30p: 30p、素材の 11 秒から 10 秒間、素材全体は 30 秒) ---------------------


def test_split_into_three_with_exact_numbers(projects_dir):
    result = service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "3", "end": "5"}])
    out = projects_dir / result["output"]
    before, slow, after = _spine(out)
    # 前: 素材 11 秒から 3 秒
    assert (_t(before, "offset"), _t(before, "start"), _t(before, "duration")) == (0, 11, 3)
    # スロー: 素材の 14 秒から 2 秒を 50% で = 4 秒。start は「素材の時間 ÷ 速度」= 28 秒
    assert (_t(slow, "offset"), _t(slow, "start"), _t(slow, "duration")) == (3, 28, 4)
    pts = slow.find("timeMap").findall("timept")  # type: ignore[union-attr]
    assert [(_t(p, "time"), _t(p, "value")) for p in pts] == [
        (0, 0),
        (60, 30),
    ]  # 素材 30 秒 → 60 秒
    assert slow.find("timeMap").get("frameSampling") == "optical-flow-frc"  # type: ignore[union-attr]
    # 後: 素材の 16 秒から、残りの 5 秒。タイムラインでは 7 秒から
    assert (_t(after, "offset"), _t(after, "start"), _t(after, "duration")) == (7, 16, 5)
    assert _seq_duration(out) == 12  # 10 秒 → 12 秒
    assert result["duration_before_seconds"] == 10.0
    assert result["duration_after_seconds"] == 12.0
    _assert_invariants(projects_dir, "sample_30p.fcpxml", result["output"])


def test_output_is_valid_per_fcp_dtd(projects_dir, dtd_validator):
    result = service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "3", "end": "5"}])
    dtd_validator(projects_dir / result["output"], "1.13")


def test_thirty_percent_uses_units_that_land_on_whole_frames(projects_dir):
    # 30% = 3/10: 素材側は 3 の倍数フレーム、タイムライン側は 10 の倍数フレーム
    result = service.apply_slowmo_file(
        "sample_30p.fcpxml", [{"start": "2", "end": "3.5", "speed_percent": 30}]
    )
    _, slow, _ = _spine(projects_dir / result["output"])
    assert _t(slow, "duration") == 5  # 素材 1.5 秒 (45 フレーム) → 150 フレーム = 5 秒
    _assert_invariants(projects_dir, "sample_30p.fcpxml", result["output"])


@pytest.mark.parametrize("percent", [50, 30, 25, 20, 10, 75, 12.5])
@pytest.mark.parametrize(("start", "end"), [("0", "1"), ("2.5", "4"), ("7", "9.9")])
def test_invariants_hold_for_many_speeds_and_ranges(
    projects_dir, dtd_validator, percent, start, end
):
    result = service.apply_slowmo_file(
        "sample_30p.fcpxml", [{"start": start, "end": end, "speed_percent": percent}]
    )
    _assert_invariants(projects_dir, "sample_30p.fcpxml", result["output"])
    dtd_validator(projects_dir / result["output"], "1.13")


def test_awkward_speed_that_cannot_land_on_frames_is_refused_with_advice(projects_dir):
    """33.3% (= 333/1000) は、最小 333 フレーム必要になり、10 秒のクリップに収まらない。"""
    with pytest.raises(FcpAssistError, match="切りのよい速度"):
        service.apply_slowmo_file(
            "sample_30p.fcpxml", [{"start": "1", "end": "2", "speed_percent": 33.3}]
        )


def test_range_at_the_start_and_at_the_end_of_a_clip(projects_dir):
    result = service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "0", "end": "2"}])
    pieces = _spine(projects_dir / result["output"])
    assert [p.find("timeMap") is not None for p in pieces] == [True, False]  # 前の部分は無い
    assert _t(pieces[0], "offset") == 0
    result = service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "8", "end": "10"}])
    pieces = _spine(projects_dir / result["output"])
    assert [p.find("timeMap") is not None for p in pieces] == [False, True]  # 後ろの部分は無い


def test_default_speed_is_fifty_percent(projects_dir):
    result = service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "3", "end": "4"}])
    assert result["ranges"][0]["speed_percent"] == 50.0


# --- 複数の範囲、複数のクリップ、以降のずれ -------------------------------------------------------


def test_following_clips_shift_by_exactly_the_added_time(projects_dir):
    result = service.apply_slowmo_file("sample_basic.fcpxml", [{"start": "6", "end": "8"}])
    out = projects_dir / result["output"]
    old = _spine(projects_dir / "sample_basic.fcpxml")
    new = _spine(out)
    delta = _seq_duration(out) - _seq_duration(projects_dir / "sample_basic.fcpxml")
    assert delta > 0
    assert (
        _t(new[-1], "offset") == _t(old[-1], "offset") + delta
    )  # 最後の gap が、延びた分だけ後ろへ
    assert new[-1].tag == "gap"
    _assert_invariants(projects_dir, "sample_basic.fcpxml", result["output"])


def test_several_ranges_in_one_clip_and_across_clips(projects_dir, dtd_validator):
    result = service.apply_slowmo_file(
        "sample_basic.fcpxml",
        [
            {"start": "6", "end": "8", "speed_percent": 30},
            {"start": "1", "end": "2"},
            {"start": "15", "end": "17"},
        ],
    )
    # 結果は、入力の順ではなく、タイムラインの順 (1〜2 秒、6〜8 秒、15〜17 秒) で返る
    assert [r["range_number"] for r in result["ranges"]] == [2, 1, 3]
    out = projects_dir / result["output"]
    _assert_invariants(projects_dir, "sample_basic.fcpxml", result["output"])
    assert sum(1 for c in _spine(out) if c.find("timeMap") is not None) == 3
    dtd_validator(out, "1.13")


def test_ranges_result_is_in_timeline_order_with_final_positions(projects_dir):
    result = service.apply_slowmo_file(
        "sample_basic.fcpxml", [{"start": "15", "end": "17"}, {"start": "1", "end": "2"}]
    )
    starts = [r["timeline_seconds"] for r in result["ranges"]]
    assert starts == sorted(starts)
    out = _spine(projects_dir / result["output"])
    for r in result["ranges"]:
        assert out[r["clip_index"]].find("timeMap") is not None


def test_overlapping_ranges_are_refused(projects_dir):
    with pytest.raises(FcpAssistError, match="重なって"):
        service.apply_slowmo_file(
            "sample_30p.fcpxml", [{"start": "2", "end": "5"}, {"start": "4", "end": "6"}]
        )


# --- マーカーと、複製される子要素 ---------------------------------------------------------------


def test_markers_stay_with_the_piece_that_contains_them(projects_dir, dtd_validator):
    # sample_basic の先頭クリップには、5.005 秒に既存のマーカーがある
    result = service.apply_slowmo_file("sample_basic.fcpxml", [{"start": "1", "end": "2"}])
    out = projects_dir / result["output"]
    pieces = _spine(out)
    carriers = [p for p in pieces if p.find("marker") is not None]
    assert len(carriers) == 1
    assert carriers[0].find("timeMap") is None  # スローの部分ではなく、後ろの部分にある
    assert carriers[0].find("marker").get("start") == "150150/30000s"  # 値は変わらない
    dtd_validator(out, "1.13")


def test_range_containing_a_marker_is_refused(projects_dir):
    with pytest.raises(FcpAssistError, match="マーカー"):
        service.apply_slowmo_file("sample_basic.fcpxml", [{"start": "4.5", "end": "5.5"}])


def test_adjustments_are_copied_to_every_piece(projects_dir, dtd_validator):
    # 2 つ目のクリップには adjust-volume がある
    result = service.apply_slowmo_file("sample_basic.fcpxml", [{"start": "15", "end": "17"}])
    out = projects_dir / result["output"]
    clips = [c for c in _spine(out) if c.get("name") == "game2"]
    assert len(clips) == 3
    assert all(c.find("adjust-volume") is not None for c in clips)
    dtd_validator(out, "1.13")


def test_conform_rate_stays_before_time_map(projects_dir, dtd_validator):
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    text = text.replace(
        'tcFormat="NDF"/>\n                    </spine>',
        'tcFormat="NDF">\n                            <conform-rate scaleEnabled="0"/>\n'
        "                        </asset-clip>\n                    </spine>",
        1,
    )
    assert "conform-rate" in text
    (projects_dir / "conformed.fcpxml").write_text(text)
    result = service.apply_slowmo_file("conformed.fcpxml", [{"start": "3", "end": "5"}])
    out = projects_dir / result["output"]
    for clip in _spine(out):
        assert clip.find("conform-rate") is not None
    slow = next(c for c in _spine(out) if c.find("timeMap") is not None)
    assert [c.tag for c in slow][:2] == ["conform-rate", "timeMap"]
    dtd_validator(out, "1.13")


# --- 時間の基準 -------------------------------------------------------------------------------


def test_media_time_basis_gives_the_same_result_as_timeline_time(projects_dir):
    # sample_30p のクリップは素材の 11 秒から。素材の 14〜16 秒 = タイムラインの 3〜5 秒
    a = service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "3", "end": "5"}])
    b = service.apply_slowmo_file(
        "sample_30p.fcpxml", [{"start": "14", "end": "16"}], time_basis="media", clip_index=0
    )
    xa = [c.attrib for c in _spine(projects_dir / a["output"])]
    xb = [c.attrib for c in _spine(projects_dir / b["output"])]
    assert xa == xb


def test_media_time_basis_needs_a_clip_index(projects_dir):
    with pytest.raises(FcpAssistError, match="clip_index"):
        service.apply_slowmo_file(
            "sample_30p.fcpxml", [{"start": "14", "end": "16"}], time_basis="media"
        )


def test_timecode_start_is_taken_into_account(projects_dir):
    # sample_tc3600 は 01:00:00:00 から。タイムライン先頭からの 1〜2 秒を指定する
    result = service.apply_slowmo_file("sample_tc3600.fcpxml", [{"start": "1", "end": "2"}])
    out = projects_dir / result["output"]
    slow = next(c for c in _spine(out) if c.find("timeMap") is not None)
    assert _t(slow, "offset") == 3600 + 1
    assert result["ranges"][0]["timeline_seconds"] == 1.0


# --- 拒否するもの (黙って壊さない) -------------------------------------------------------------


def test_clip_with_connected_items_is_refused_but_a_plain_clip_next_to_it_works(projects_dir):
    with pytest.raises(FcpAssistError, match="接続"):
        service.apply_slowmo_file("sample_connected.fcpxml", [{"start": "1", "end": "2"}])
    # 2 つ目のクリップ (接続なし) は、transition をはさんでいても扱える
    result = service.apply_slowmo_file("sample_connected.fcpxml", [{"start": "12", "end": "14"}])
    out = _spine(projects_dir / result["output"])
    assert [c.tag for c in out][:2] == ["asset-clip", "transition"]
    assert any(c.find("timeMap") is not None for c in out)


def test_already_retimed_clip_is_refused(projects_dir):
    with pytest.raises(FcpAssistError, match="すでに速度変更"):
        service.apply_slowmo_file("sample_retime.fcpxml", [{"start": "1", "end": "2"}])


def test_gap_is_refused(projects_dir):
    with pytest.raises(FcpAssistError, match="gap"):
        service.apply_slowmo_file("sample_basic.fcpxml", [{"start": "31", "end": "32"}])


def test_range_crossing_the_end_of_a_clip_is_refused(projects_dir):
    with pytest.raises(FcpAssistError, match="終わりを超えます"):
        service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "9", "end": "12"}])


def test_range_outside_the_timeline_is_refused(projects_dir):
    with pytest.raises(FcpAssistError, match="範囲外"):
        service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "50", "end": "52"}])


@pytest.mark.parametrize("percent", [0, -5, 100, 150, 4, "abc", ""])
def test_invalid_speeds_are_refused(projects_dir, percent):
    with pytest.raises(FcpAssistError):
        service.apply_slowmo_file(
            "sample_30p.fcpxml", [{"start": "3", "end": "4", "speed_percent": percent}]
        )


def test_bad_inputs_are_refused_with_hints(projects_dir):
    with pytest.raises(FcpAssistError, match="終わりが開始より後"):
        service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "4", "end": "3"}])
    with pytest.raises(FcpAssistError, match="end"):
        service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "4"}])
    with pytest.raises(FcpAssistError, match="形式が不正"):
        service.apply_slowmo_file("sample_30p.fcpxml", ["x"])  # type: ignore[list-item]
    with pytest.raises(FcpAssistError, match="ranges"):
        service.apply_slowmo_file("sample_30p.fcpxml", [])
    with pytest.raises(FcpAssistError, match="frame_sampling"):
        service.apply_slowmo_file(
            "sample_30p.fcpxml", [{"start": "3", "end": "4"}], frame_sampling="magic"
        )
    with pytest.raises(FcpAssistError, match="time_basis"):
        service.apply_slowmo_file(
            "sample_30p.fcpxml", [{"start": "3", "end": "4"}], time_basis="frames"
        )
    with pytest.raises(FcpAssistError, match="多すぎ"):
        service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "1", "end": "2"}] * 101)


def test_failure_writes_nothing_and_original_is_never_modified(projects_dir):
    original = projects_dir / "sample_30p.fcpxml"
    before = _sha(original)
    names = sorted(p.name for p in projects_dir.iterdir())
    with pytest.raises(FcpAssistError):
        service.apply_slowmo_file(
            "sample_30p.fcpxml", [{"start": "3", "end": "4"}, {"start": "50", "end": "52"}]
        )
    assert (
        sorted(p.name for p in projects_dir.iterdir()) == names
    )  # 一部だけ適用したファイルを作らない
    service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "3", "end": "4"}])
    assert _sha(original) == before


def test_second_run_does_not_overwrite_the_first_output(projects_dir):
    a = service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "3", "end": "4"}])
    first = _sha(projects_dir / a["output"])
    b = service.apply_slowmo_file("sample_30p.fcpxml", [{"start": "5", "end": "6"}])
    assert a["output"] != b["output"]
    assert _sha(projects_dir / a["output"]) == first


def test_tool_end_to_end(projects_dir):
    result = srv.fcp_apply_slowmo(
        "sample_30p.fcpxml",
        [srv.SlowRangeInput(start="3", end="5", speed_percent=None)],
        None,
    )
    assert result["ranges"][0]["speed_percent"] == 50.0
    assert (projects_dir / result["output"]).exists()
    assert str(projects_dir) not in str(result)


# --- レビュー指摘への対応 -----------------------------------------------------------------------


def test_media_range_outside_the_target_clip_is_refused_not_applied_to_another_clip(projects_dir):
    """素材時間の範囲が、指定したクリップの使用範囲の外だと、別のクリップが変わってしまっていた。"""
    names = sorted(p.name for p in projects_dir.iterdir())
    # sample_basic の clip_index=1 は game2 (素材の 3.003〜23.023 秒を使用)。素材の 0〜1 秒は範囲外
    with pytest.raises(FcpAssistError, match="使われている範囲"):
        service.apply_slowmo_file(
            "sample_basic.fcpxml", [{"start": "0", "end": "1"}], time_basis="media", clip_index=1
        )
    # 範囲が一部だけはみ出す場合も拒否
    with pytest.raises(FcpAssistError, match="使われている範囲"):
        service.apply_slowmo_file(
            "sample_basic.fcpxml", [{"start": "2", "end": "5"}], time_basis="media", clip_index=1
        )
    with pytest.raises(FcpAssistError, match="使われている範囲"):
        service.apply_slowmo_file(
            "sample_basic.fcpxml", [{"start": "22", "end": "25"}], time_basis="media", clip_index=1
        )
    assert sorted(p.name for p in projects_dir.iterdir()) == names  # 何も書かれていない


def test_media_range_inside_the_target_clip_changes_only_that_clip(projects_dir):
    result = service.apply_slowmo_file(
        "sample_basic.fcpxml", [{"start": "5", "end": "6"}], time_basis="media", clip_index=1
    )
    slowed = [
        c.get("name")
        for c in _spine(projects_dir / result["output"])
        if c.find("timeMap") is not None
    ]
    assert slowed == ["game2"]


def _with_markers_and_trailer(projects_dir: Path) -> str:
    """素材の 12 秒と 17 秒にマーカー、マーカーより後ろに来る metadata を持つクリップ。"""
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    text = text.replace(
        'tcFormat="NDF"/>\n                    </spine>',
        'tcFormat="NDF">\n<marker start="12s" duration="100/3000s" value="A"/>\n'
        '<marker start="17s" duration="100/3000s" value="B"/>\n<metadata/>\n</asset-clip>\n'
        "                    </spine>",
        1,
    )
    assert 'value="B"' in text
    (projects_dir / "mk.fcpxml").write_text(text)
    return "mk.fcpxml"


def test_markers_keep_dtd_order_when_a_clip_has_several_markers_and_a_trailer(
    projects_dir, dtd_validator
):
    """前のマーカーが別の区間に移ると、残したマーカーが metadata の後ろに入っていた。"""
    name = _with_markers_and_trailer(projects_dir)
    result = service.apply_slowmo_file(name, [{"start": "3", "end": "5"}])
    out = projects_dir / result["output"]
    before, slow, after = _spine(out)
    assert [c.tag for c in before] == ["marker", "metadata"]  # 12 秒 (A) は前の部分
    assert [c.get("value") for c in before.findall("marker")] == ["A"]
    assert [c.tag for c in slow] == ["timeMap", "metadata"]
    assert [c.tag for c in after] == [
        "marker",
        "metadata",
    ]  # 17 秒 (B) は後ろの部分。metadata より前
    assert [c.get("value") for c in after.findall("marker")] == ["B"]
    dtd_validator(out, "1.13")


def test_markers_are_neither_lost_nor_duplicated(projects_dir):
    name = _with_markers_and_trailer(projects_dir)
    result = service.apply_slowmo_file(name, [{"start": "3", "end": "5"}])
    values = [
        m.get("value") for c in _spine(projects_dir / result["output"]) for m in c.findall("marker")
    ]
    assert sorted(values) == ["A", "B"]


def _without_overlay(projects_dir: Path) -> str:
    """sample_connected から、接続されたクリップを取り除く (transition の判定だけを試すため)。"""
    text = (projects_dir / "sample_connected.fcpxml").read_text()
    start = text.index('<asset-clip ref="r2" lane="1"')
    end = text.index("</asset-clip>", start) + len("</asset-clip>")
    (projects_dir / "no_overlay.fcpxml").write_text(text[:start] + text[end:])
    return "no_overlay.fcpxml"


def test_range_overlapping_a_transition_is_refused(projects_dir):
    # 1 つ目が 0〜10 秒、transition が 9.5〜10.5 秒、2 つ目が 10〜20 秒
    name = _without_overlay(projects_dir)
    with pytest.raises(FcpAssistError, match="トランジション"):
        service.apply_slowmo_file(name, [{"start": "9.6", "end": "9.9"}])  # 1 つ目の終わり
    with pytest.raises(FcpAssistError, match="トランジション"):
        service.apply_slowmo_file(name, [{"start": "10.2", "end": "10.4"}])  # 2 つ目の始まり
    # トランジションから離れていれば扱える
    assert service.apply_slowmo_file(name, [{"start": "15", "end": "16"}])["ranges"]
    assert service.apply_slowmo_file(name, [{"start": "2", "end": "3"}])["ranges"]


@pytest.mark.parametrize("bad", ["1e1", "5/3", "0x10", " ", "5e0", "٥٠", "50%", "1000"])
def test_speed_strings_must_be_plain_decimal_numbers(projects_dir, bad):
    with pytest.raises(FcpAssistError):
        service.apply_slowmo_file(
            "sample_30p.fcpxml", [{"start": "3", "end": "4", "speed_percent": bad}]
        )


def test_media_basis_adds_the_asset_start_timecode(projects_dir):
    """素材が 01:00:00:00 から始まっても、動画ファイルの先頭からの秒で指定できる。"""
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    text = text.replace('name="clip30" start="0s"', 'name="clip30" start="3600s"', 1)
    text = text.replace('start="33000/3000s"', 'start="10833000/3000s"', 1)
    (projects_dir / "tc_asset.fcpxml").write_text(text)
    # スローは素材の開始時間が 0 でない素材にまだ対応していない (未対応として拒否)。
    # ただし素材の時間での指定は、正しくクリップの範囲内と判断され、同じ理由で止まること
    for kwargs in ({}, {"time_basis": "media", "clip_index": 0}):
        start, end = ("3", "5") if not kwargs else ("14", "16")
        with pytest.raises(FcpAssistError, match="素材の開始時間が 0 ではない"):
            service.apply_slowmo_file("tc_asset.fcpxml", [{"start": start, "end": end}], **kwargs)
    with pytest.raises(FcpAssistError, match="使われている範囲 \\(11〜21 秒\\)"):
        service.apply_slowmo_file(
            "tc_asset.fcpxml", [{"start": "3600", "end": "3601"}], time_basis="media", clip_index=0
        )


def test_split_edit_clip_is_refused(projects_dir):
    """J/L カット (音声の範囲だけずらしたクリップ) は、分割すると音声が合わなくなるため断る。"""
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    text = text.replace(
        'name="clip30" start="33000/3000s"',
        'name="clip30" start="33000/3000s" audioStart="30000/3000s" audioDuration="36000/3000s"',
        1,
    )
    (projects_dir / "split.fcpxml").write_text(text)
    with pytest.raises(FcpAssistError, match="J/L カット"):
        service.apply_slowmo_file("split.fcpxml", [{"start": "3", "end": "5"}])


def test_clip_without_duration_uses_the_asset_length(projects_dir):
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    text = text.replace(
        ' duration="30000/3000s" format="r1" tcFormat="NDF"/>', ' format="r1" tcFormat="NDF"/>', 1
    )
    text = text.replace('start="33000/3000s"', 'start="60000/3000s"', 1)  # 20〜30 秒 (10 秒)
    (projects_dir / "nodur.fcpxml").write_text(text)
    result = service.apply_slowmo_file("nodur.fcpxml", [{"start": "3", "end": "5"}])
    assert len(result["ranges"]) == 1
