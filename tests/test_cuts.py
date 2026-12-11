"""見せ場の候補の範囲だけを残す粗編集 (cut_by_candidates)。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import xml.etree.ElementTree as ET  # noqa: S405
from fractions import Fraction
from pathlib import Path

import pytest
from mcp.types import TextContent

from fcp_assist_mcp import server as srv
from fcp_assist_mcp import service
from fcp_assist_mcp.errors import FcpAssistError
from fcp_assist_mcp.fcpxml.timecode import parse_time

FD_2997 = Fraction(1001, 30000)


def _root(path: Path) -> ET.Element:
    return ET.parse(path).getroot()  # noqa: S314 (テストの自作ファイル)


def _seq(path: Path) -> ET.Element:
    seq = _root(path).find(".//sequence")
    assert seq is not None
    return seq


def _t(element: ET.Element, name: str) -> Fraction:
    return parse_time(element.get(name, "0s"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _source_at(seq: ET.Element, t: Fraction) -> tuple[str, Fraction] | None:
    """タイムライン先頭から t の位置で見えている素材 (ref と、素材の中の時刻)。"""
    absolute = _t(seq, "tcStart") + t
    spine = seq.find("spine")
    assert spine is not None
    for item in spine:
        if item.tag == "transition":
            continue
        offset, duration = _t(item, "offset"), _t(item, "duration")
        if offset <= absolute < offset + duration:
            return (item.get("ref") or item.tag, _t(item, "start") + (absolute - offset))
    return None


def _assert_in_sync(projects_dir: Path, source: str, output: str, ranges) -> None:
    """出力の各範囲が、元のタイムラインの同じ素材・同じ時刻を指している (ずれていない)。"""
    before = _seq(projects_dir / source)
    after = _seq(projects_dir / output)
    fd = FD_2997 if "basic" in source else Fraction(1, 24)
    for r in ranges:
        src0, new0 = Fraction(r["source_start"]), Fraction(r["new_start"])
        src0 = round(src0 / fd) * fd
        new0 = round(new0 / fd) * fd
        length = round((Fraction(r["source_end"]) - Fraction(r["source_start"])) / fd)
        for k in (0, 1, length // 2, length - 1):
            assert _source_at(after, new0 + k * fd) == _source_at(before, src0 + k * fd)


def _cut(**kwargs):
    kwargs.setdefault("path", "sample_basic.fcpxml")
    return service.cut_by_candidates_file(kwargs.pop("path"), kwargs.pop("ranges"), **kwargs)


# --- 基本 -----------------------------------------------------------------------------------


def test_rough_cut_keeps_only_the_ranges_in_order_and_in_sync(projects_dir):
    original = _sha(projects_dir / "sample_basic.fcpxml")
    result = _cut(ranges=[{"start": "12", "end": "14"}, {"start": "5", "end": "7"}])
    assert result["output"] == "sample_basic.roughcut.fcpxml"
    assert _sha(projects_dir / "sample_basic.fcpxml") == original  # 元は変えない
    # 余白 1 秒を足し、開始はフレーム境界へ切り下げ、終わりは切り上げる (範囲を削らない)
    assert [(r["source_start"], r["source_end"]) for r in result["ranges"]] == [
        pytest.approx((3.971, 8.008), abs=0.001),
        pytest.approx((10.978, 15.015), abs=0.001),
    ]
    assert result["duration_seconds"] == pytest.approx(8.075, abs=0.001)
    _assert_in_sync(projects_dir, "sample_basic.fcpxml", result["output"], result["ranges"])


def test_output_timeline_has_no_holes_and_lands_on_frames(projects_dir):
    result = _cut(ranges=[{"start": "3", "end": "5"}, {"start": "9", "end": "12"}])
    seq = _seq(projects_dir / result["output"])
    spine = list(seq.find("spine"))  # type: ignore[arg-type]
    position = _t(seq, "tcStart")
    for item in spine:
        assert _t(item, "offset") == position  # 隙間も重なりもない
        for name in ("offset", "start", "duration"):
            assert (_t(item, name) / FD_2997).denominator == 1  # フレーム境界
        position += _t(item, "duration")
    assert _t(seq, "duration") == position - _t(seq, "tcStart")
    # 9〜12 秒は 2 つのクリップの境目 (10.01 秒) をまたぐので、2 つに分かれる
    assert [i.get("name") for i in spine] == ["game1", "game1", "game2"]


def test_output_has_only_the_new_project(projects_dir):
    result = _cut(ranges=[{"start": "5", "end": "7"}])
    projects = list(_root(projects_dir / result["output"]).iter("project"))
    assert [p.get("name") for p in projects] == ["Game 1 粗編集"]
    assert projects[0].get("uid") is None
    assert result["project"] == "Game 1 粗編集"
    named = _cut(ranges=[{"start": "5", "end": "7"}], name="ハイライト")
    assert named["output"] == "sample_basic.roughcut-2.fcpxml"  # 上書きしない
    assert [p.get("name") for p in _root(projects_dir / named["output"]).iter("project")] == [
        "ハイライト"
    ]


def test_overlapping_and_touching_ranges_are_merged(projects_dir):
    result = _cut(
        ranges=[
            {"start": "5", "end": "7"},
            {"start": "6", "end": "8"},
            {"start": "10", "end": "11"},
        ],
        pad_before_s=0,
        pad_after_s=1,
    )
    # 5〜8 (+1 で 9) と 10〜11 (+1 で 12)。9 と 10 は離れているので 2 つ
    assert len(result["ranges"]) == 2
    merged = _cut(
        ranges=[{"start": "5", "end": "7"}, {"start": "8", "end": "9"}]
    )  # 余白 1 秒で接する
    assert len(merged["ranges"]) == 1


def test_padding_is_clamped_to_the_timeline(projects_dir):
    result = _cut(ranges=[{"start": "0.2", "end": "1"}, {"start": "34", "end": "35"}])
    assert result["ranges"][0]["source_start"] == 0
    assert result["ranges"][-1]["source_end"] == pytest.approx(35.035, abs=0.001)


def test_markers_outside_the_kept_part_are_removed(projects_dir):
    kept = _cut(ranges=[{"start": "4", "end": "6"}], pad_before_s=0, pad_after_s=0)
    gone = _cut(ranges=[{"start": "7", "end": "9"}], pad_before_s=0, pad_after_s=0)
    assert [m.get("value") for m in _root(projects_dir / kept["output"]).iter("marker")] == [
        "existing marker"
    ]
    assert list(_root(projects_dir / gone["output"]).iter("marker")) == []


def test_ranged_keywords_are_trimmed_to_the_kept_part(projects_dir):
    path = projects_dir / "sample_basic.fcpxml"
    text = path.read_text().replace(
        '<marker start="150150/30000s"',
        '<keyword start="0s" duration="300300/30000s" value="打席"/>\n'
        '<marker start="150150/30000s"',
    )
    path.write_text(text)
    result = _cut(ranges=[{"start": "4", "end": "6"}], pad_before_s=0, pad_after_s=0)
    clip = _seq(projects_dir / result["output"]).find("spine/asset-clip")
    assert clip is not None
    keyword = clip.find("keyword")
    assert keyword is not None
    assert _t(keyword, "start") == _t(clip, "start")
    assert _t(keyword, "duration") == _t(clip, "duration")


# --- 素材の時間・開始タイムコード -------------------------------------------------------------


def test_media_time_basis_converts_through_the_clip(projects_dir):
    # クリップは素材の 2 秒目から始まり、タイムラインは 1 時間 (tcStart) から始まる
    result = _cut(
        path="sample_tc3600.fcpxml",
        ranges=[{"start": "5", "end": "7"}],
        time_basis="media",
        clip_index=0,
        pad_before_s=0,
        pad_after_s=0,
    )
    assert (result["ranges"][0]["source_start"], result["ranges"][0]["source_end"]) == (3.0, 5.0)
    clip = _seq(projects_dir / result["output"]).find("spine/asset-clip")
    assert clip is not None
    assert _t(clip, "start") == 5  # 素材の 5 秒目から
    assert _t(clip, "offset") == 3600  # 新しいタイムラインの先頭 (開始タイムコード)
    assert _t(clip, "duration") == 2


def test_media_range_stays_inside_the_clip(projects_dir):
    """素材の時間で指定したとき、クリップで使われていない部分 (別のクリップの上) は使わない。"""
    # sample_basic の 2 つ目のクリップは、素材 game2 の 3.003〜23.023 秒を使っている
    result = _cut(
        ranges=[{"start": "20", "end": "30"}],
        time_basis="media",
        clip_index=1,
    )
    spine = _seq(projects_dir / result["output"]).find("spine")
    assert spine is not None
    assert [c.get("name") for c in spine] == ["game2"]  # 後ろの gap は入らない
    clip = spine[0]
    assert _t(clip, "start") + _t(clip, "duration") == Fraction(690690, 30000)
    with pytest.raises(FcpAssistError, match="使われている範囲"):
        _cut(
            ranges=[{"start": "0", "end": "1"}],
            time_basis="media",
            clip_index=1,
            pad_before_s=0,
            pad_after_s=0,
        )


def test_media_basis_needs_a_clip_index(projects_dir):
    with pytest.raises(FcpAssistError, match="clip_index"):
        _cut(ranges=[{"start": "5", "end": "7"}], time_basis="media")


# --- 接続クリップ・トランジション・速度変更 ---------------------------------------------------


def test_connected_clip_inside_the_range_is_kept(projects_dir):
    result = _cut(
        path="sample_connected.fcpxml",
        ranges=[{"start": "1", "end": "5"}],
        pad_before_s=0,
        pad_after_s=0,
    )
    clip = _seq(projects_dir / result["output"]).find("spine/asset-clip")
    assert clip is not None
    overlay = clip.find("asset-clip")
    assert overlay is not None and overlay.get("name") == "overlay"
    assert result["removed_connected"] == []
    assert result["removed_transitions"] == 1


def test_connected_clip_sticking_out_is_removed_and_reported(projects_dir):
    result = _cut(
        path="sample_connected.fcpxml",
        ranges=[{"start": "3", "end": "6"}],
        pad_before_s=0,
        pad_after_s=0,
    )
    clip = _seq(projects_dir / result["output"]).find("spine/asset-clip")
    assert clip is not None and clip.find("asset-clip") is None
    assert result["removed_connected"] == [
        {
            "kind": "asset-clip",
            "name": "overlay",
            "parent": "first",
            "reason": "残す範囲からはみ出すため",
        }
    ]
    _assert_in_sync(projects_dir, "sample_connected.fcpxml", result["output"], result["ranges"])


_OVERLAY = 'lane="1" offset="48/24s" name="overlay" start="0s" duration="48/24s"'


def _connected_variant(projects_dir: Path, overlay: str) -> str:
    """sample_connected.fcpxml の overlay (2〜4 秒) の属性を変えたファイルを作る。"""
    text = (projects_dir / "sample_connected.fcpxml").read_text()
    assert text.count(_OVERLAY) == 1
    (projects_dir / "connected_variant.fcpxml").write_text(text.replace(_OVERLAY, overlay, 1))
    return "connected_variant.fcpxml"


def test_connected_clip_crossing_the_parent_end_is_kept_inside_the_range(projects_dir):
    """BGM のように親クリップの終わりをまたいでも、残す範囲に収まれば残す。"""
    path = _connected_variant(
        projects_dir, 'lane="1" offset="48/24s" name="overlay" start="0s" duration="15s"'
    )  # 2〜17 秒
    result = _cut(path=path, ranges=[{"start": "0", "end": "20"}], pad_before_s=0, pad_after_s=0)
    assert result["removed_connected"] == []
    clip = _seq(projects_dir / result["output"]).find("spine/asset-clip")
    assert clip is not None
    overlay = clip.find("asset-clip")
    assert overlay is not None and _t(overlay, "duration") == 15


def test_connected_clip_split_audio_is_cut_at_the_range_edge(projects_dir):
    """接続クリップの J/L カットの音声も、残す範囲の外 (除いた区間) まで続けない。"""
    path = _connected_variant(
        projects_dir, _OVERLAY + ' audioStart="0s" audioDuration="10s"'
    )  # 音声は 2〜12 秒
    result = _cut(
        path=path,
        ranges=[{"start": "0", "end": "5"}, {"start": "15", "end": "20"}],
        pad_before_s=0,
        pad_after_s=0,
    )
    assert result["removed_connected"] == []
    clip = _seq(projects_dir / result["output"]).find("spine/asset-clip")
    assert clip is not None
    overlay = clip.find("asset-clip")
    assert overlay is not None
    # 範囲の終わり (5 秒) は、overlay の中の時間で 3 秒 (2 秒の位置から始まるため)
    assert _t(overlay, "audioStart") == 0 and _t(overlay, "audioDuration") == 3


_NESTED = (
    '<asset-clip ref="r2" lane="1" offset="0s" name="nested" start="0s" duration="10s"'
    ' format="r1" tcFormat="NDF"/>'
)


def _overlay_with_nested(projects_dir: Path, nested: str) -> str:
    """overlay (2〜4 秒) に、さらに接続クリップ (入れ子) を付けたファイルを作る。"""
    text = (projects_dir / "sample_connected.fcpxml").read_text()
    marker = '<marker start="12/24s" duration="1/24s" value="overlay marker"/>'
    assert text.count(marker) == 1
    (projects_dir / "nested.fcpxml").write_text(text.replace(marker, marker + nested, 1))
    return "nested.fcpxml"


def test_nested_connected_clip_sticking_out_is_removed(projects_dir):
    """接続クリップの接続クリップも、残す範囲からはみ出せば外して報告する。"""
    path = _overlay_with_nested(projects_dir, _NESTED)  # 元のタイムラインの 2〜12 秒
    result = _cut(
        path=path,
        ranges=[{"start": "0", "end": "5"}, {"start": "15", "end": "20"}],
        pad_before_s=0,
        pad_after_s=0,
    )
    assert [(r["name"], r["parent"]) for r in result["removed_connected"]] == [
        ("nested", "overlay")
    ]
    overlay = _seq(projects_dir / result["output"]).find("spine/asset-clip/asset-clip")
    assert overlay is not None and overlay.find("asset-clip") is None
    assert overlay.find("marker") is not None  # overlay 自身のマーカーは残る


def test_nested_connected_clip_inside_the_range_is_kept(projects_dir):
    path = _overlay_with_nested(projects_dir, _NESTED.replace('duration="10s"', 'duration="2s"'))
    result = _cut(path=path, ranges=[{"start": "0", "end": "5"}], pad_before_s=0, pad_after_s=0)
    assert result["removed_connected"] == []
    overlay = _seq(projects_dir / result["output"]).find("spine/asset-clip/asset-clip")
    assert overlay is not None and overlay.find("asset-clip") is not None


def test_transitions_are_not_copied(projects_dir):
    result = _cut(path="sample_connected.fcpxml", ranges=[{"start": "8", "end": "12"}])
    spine = _seq(projects_dir / result["output"]).find("spine")
    assert spine is not None
    assert [c.tag for c in spine] == ["asset-clip", "asset-clip"]
    _assert_in_sync(projects_dir, "sample_connected.fcpxml", result["output"], result["ranges"])


def test_range_over_a_retimed_clip_is_refused(projects_dir):
    with pytest.raises(FcpAssistError, match="速度を変えたクリップ"):
        _cut(path="sample_retime.fcpxml", ranges=[{"start": "2", "end": "4"}])
    assert not list(projects_dir.glob("*.roughcut*"))


def _retime_with_overlay(projects_dir: Path, overlay_offset: str) -> str:
    """速度を変えたクリップ (0〜20 秒) に接続クリップを付け、後ろに gap と通常のクリップを足す。"""
    text = (projects_dir / "sample_retime.fcpxml").read_text()
    clip_end = "                        </asset-clip>\n"
    assert text.count(clip_end) == 1
    overlay = (
        f'                            <asset-clip ref="r2" lane="1" offset="{overlay_offset}"'
        ' name="overlay" start="0s" duration="3s"/>\n'
    )
    after = (
        '                        <gap name="Gap" offset="20s" start="0s" duration="10s"/>\n'
        '                        <asset-clip ref="r2" offset="30s" name="after" start="0s"'
        ' duration="10s" format="r1" tcFormat="NDF"/>\n'
    )
    text = text.replace(clip_end, overlay + clip_end + after, 1)
    text = text.replace(
        '<sequence format="r1" duration="480/24s"', '<sequence format="r1" duration="40s"', 1
    )
    (projects_dir / "retime_overlay.fcpxml").write_text(text)
    return "retime_overlay.fcpxml"


def test_connected_clip_sticking_out_of_a_whole_retimed_clip_is_removed(projects_dir):
    """丸ごと残す速度変更クリップでも、範囲の外まで続く接続クリップは外して報告する。"""
    path = _retime_with_overlay(projects_dir, "19s")  # 19〜22 秒 (gap に重なる)
    result = _cut(path=path, ranges=[{"start": "0", "end": "20"}, {"start": "30", "end": "40"}])
    assert [r["name"] for r in result["removed_connected"]] == ["overlay"]
    spine = _seq(projects_dir / result["output"]).find("spine")
    assert spine is not None
    first = spine[0]
    assert first.find("timeMap") is not None
    assert first.find("asset-clip") is None


def test_markers_of_a_whole_retimed_clip_are_all_kept(projects_dir):
    """速度を変えたクリップの中の時間は換算できないので、丸ごと残すときマーカーは外さない。"""
    text = (projects_dir / "sample_retime.fcpxml").read_text()
    clip_end = "                        </asset-clip>\n"  # timeMap の後ろ (DTD の並び順)
    assert text.count(clip_end) == 1
    markers = (
        '                            <marker start="5s" duration="1/24s" value="inside"/>\n'
        '                            <marker start="25s" duration="1/24s" value="beyond"/>\n'
    )
    (projects_dir / "retime_markers.fcpxml").write_text(
        text.replace(clip_end, markers + clip_end, 1)
    )
    result = _cut(path="retime_markers.fcpxml", ranges=[{"start": "0", "end": "20"}])
    clip = _seq(projects_dir / result["output"]).find("spine/asset-clip")
    assert clip is not None
    assert [m.get("value") for m in clip.findall("marker")] == ["inside", "beyond"]


def test_connected_clip_inside_a_whole_retimed_clip_is_kept(projects_dir):
    path = _retime_with_overlay(projects_dir, "5s")  # 5〜8 秒 (クリップの中)
    result = _cut(path=path, ranges=[{"start": "0", "end": "20"}, {"start": "30", "end": "40"}])
    assert result["removed_connected"] == []
    spine = _seq(projects_dir / result["output"]).find("spine")
    assert spine is not None
    overlay = spine[0].find("asset-clip")
    assert overlay is not None and overlay.get("name") == "overlay"


# --- 入力の誤り ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ranges", "message"),
    [
        ([{"start": "7", "end": "5"}], "終わりが開始より後"),
        ([{"start": "5", "end": "5"}], "終わりが開始より後"),
        ([{"start": "100", "end": "110"}], "タイムラインの外"),
        ([{"start": "-1", "end": "2"}], "負の時刻"),
        ([{"start": "abc", "end": "2"}], "形式を読めません"),
        ([{"end": "2"}], "start が指定されていません"),
    ],
)
def test_bad_ranges_are_refused_and_nothing_is_written(projects_dir, ranges, message):
    with pytest.raises(FcpAssistError, match=message):
        _cut(ranges=ranges)
    assert not list(projects_dir.glob("*.roughcut*"))


def test_bad_options_are_refused(projects_dir):
    with pytest.raises(FcpAssistError, match="time_basis"):
        _cut(ranges=[{"start": "5", "end": "7"}], time_basis="frames")
    with pytest.raises(FcpAssistError, match="余白"):
        _cut(ranges=[{"start": "5", "end": "7"}], pad_before_s=-1)
    with pytest.raises(FcpAssistError, match="name"):
        _cut(ranges=[{"start": "5", "end": "7"}], name="  ")


def test_file_outside_the_allowed_folder_is_refused(projects_dir, tmp_path):
    outside = tmp_path / "outside.fcpxml"
    outside.write_bytes((projects_dir / "sample_basic.fcpxml").read_bytes())
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        _cut(path=str(outside), ranges=[{"start": "5", "end": "7"}])


# --- MCP -----------------------------------------------------------------------------------


def test_cut_tool_is_registered_with_safe_annotations():
    tools = {t.name: t for t in asyncio.run(srv.server.list_tools())}
    tool = tools["cut_by_candidates"]
    assert tool.annotations is not None
    assert tool.annotations.read_only_hint is False
    assert tool.annotations.destructive_hint is False
    assert tool.annotations.open_world_hint is False


def test_cut_tool_end_to_end(projects_dir):
    result = asyncio.run(
        srv.server.call_tool(
            "cut_by_candidates",
            {
                "path": "sample_basic.fcpxml",
                "ranges": [{"start": "5", "end": "7"}],
                "pad_before_s": 0.5,
                "pad_after_s": 0,
            },
        )
    )
    content = result.content if hasattr(result, "content") else result
    data = json.loads(next(c.text for c in content if isinstance(c, TextContent)))
    assert data["output"] == "sample_basic.roughcut.fcpxml"
    assert data["ranges"][0]["source_start"] == pytest.approx(4.471, abs=0.001)


# --- 指摘の修正: クリップの中身・素材の開始タイムコード・余白の上限 ---


def _asset_starts_at_one_hour(projects_dir: Path) -> str:
    """素材 (カメラのタイムコード) が 01:00:00:00 から始まり、クリップは素材の 11 秒目から使う。"""
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    text = text.replace('name="clip30" start="0s"', 'name="clip30" start="3600s"', 1)
    text = text.replace('start="33000/3000s"', 'start="10833000/3000s"', 1)
    (projects_dir / "tc_asset.fcpxml").write_text(text)
    return "tc_asset.fcpxml"


def test_media_basis_adds_the_asset_start_timecode(projects_dir):
    """分析結果は動画ファイルの先頭からの秒。素材の開始タイムコードを足して換算する。"""
    name = _asset_starts_at_one_hour(projects_dir)
    by_media = _cut(
        path=name,
        ranges=[{"start": "14", "end": "16"}],
        time_basis="media",
        clip_index=0,
        pad_before_s=0,
        pad_after_s=0,
    )
    by_timeline = _cut(
        path=name, ranges=[{"start": "3", "end": "5"}], pad_before_s=0, pad_after_s=0
    )
    assert by_media["ranges"][0]["source_start"] == 3.0
    a = _seq(projects_dir / by_media["output"]).find("spine/asset-clip")
    b = _seq(projects_dir / by_timeline["output"]).find("spine/asset-clip")
    assert a is not None and b is not None
    assert a.attrib == b.attrib
    assert _t(a, "start") == 3600 + 14


def _clip_with_content(projects_dir: Path) -> str:
    """spine の clip の中に、映像・音声 (lane 無し = クリップ自身の中身) と、接続クリップを持つ。"""
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    old = (
        '<asset-clip ref="r2" offset="0s" name="clip30" start="33000/3000s" '
        'duration="30000/3000s" format="r1" tcFormat="NDF"/>'
    )
    assert old in text
    new = (
        '<clip name="wrapped" offset="0s" start="33000/3000s" duration="30000/3000s" '
        'format="r1" tcFormat="NDF">'
        '<video ref="r2" offset="33000/3000s" start="33000/3000s" duration="30000/3000s">'
        '<audio ref="r2" offset="33000/3000s" start="33000/3000s" duration="30000/3000s"/>'
        "</video>"
        '<asset-clip ref="r2" lane="1" name="overlay" offset="51000/3000s" start="0s" '
        'duration="6000/3000s" format="r1"/>'
        "</clip>"
    )
    (projects_dir / "wrapped.fcpxml").write_text(text.replace(old, new, 1))
    return "wrapped.fcpxml"


def test_clip_own_video_and_audio_are_kept(projects_dir):
    """clip の中の映像・音声は接続クリップではない。外すと空のクリップになる。"""
    name = _clip_with_content(projects_dir)
    result = _cut(path=name, ranges=[{"start": "3", "end": "5"}], pad_before_s=0, pad_after_s=0)
    clip = _seq(projects_dir / result["output"]).find("spine/clip")
    assert clip is not None
    video = clip.find("video")
    assert video is not None and video.find("audio") is not None
    assert clip.find("asset-clip") is None  # lane 付き (接続クリップ) で、範囲の外
    assert [r["name"] for r in result["removed_connected"]] == ["overlay"]
    # クリップの中で見える素材の位置も元と同じ
    assert _t(clip, "start") == 11 + 3 and _t(clip, "duration") == 2


def test_connected_clip_with_lane_inside_a_clip_is_kept_when_inside(projects_dir):
    name = _clip_with_content(projects_dir)
    result = _cut(path=name, ranges=[{"start": "6", "end": "9"}], pad_before_s=0, pad_after_s=0)
    clip = _seq(projects_dir / result["output"]).find("spine/clip")
    assert clip is not None
    assert clip.find("video") is not None and clip.find("asset-clip") is not None
    assert result["removed_connected"] == []


def test_media_basis_on_a_clip_without_a_file_is_refused(projects_dir):
    name = _clip_with_content(projects_dir)
    with pytest.raises(FcpAssistError, match="動画ファイルを直接使うクリップではありません"):
        _cut(path=name, ranges=[{"start": "14", "end": "16"}], time_basis="media", clip_index=0)


def test_padding_limit_is_checked_in_the_core_too(projects_dir):
    from fcp_assist_mcp.fcpxml import cuts

    root = _root(projects_dir / "sample_basic.fcpxml")
    with pytest.raises(FcpAssistError, match="余白"):
        cuts.build_rough_cut(
            root, [cuts.CutRange(Fraction(1), Fraction(2))], pad_before=Fraction(61)
        )


def test_events_left_empty_are_removed(projects_dir):
    """ほかのプロジェクトだけが入っていたイベントは、空のまま残さない。"""
    text = (projects_dir / "sample_basic.fcpxml").read_text()
    text = text.replace(
        "    </library>",
        '        <event name="Other Event"><project name="Other">'
        '<sequence format="r1" duration="0s"><spine/></sequence></project></event>\n'
        "    </library>",
        1,
    )
    (projects_dir / "two_events.fcpxml").write_text(text)
    result = _cut(path="two_events.fcpxml", ranges=[{"start": "1", "end": "2"}], project="Game 1")
    events = _root(projects_dir / result["output"]).findall(".//event")
    assert [e.get("name") for e in events] == ["Example Event"]


def test_split_title_gets_unique_style_ids(projects_dir):
    """1 つのタイトルを 2 つに分けても、文字スタイルの ID (text-style-def/@id) が重ならない。"""
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    old = (
        '<asset-clip ref="r2" offset="0s" name="clip30" start="33000/3000s" '
        'duration="30000/3000s" format="r1" tcFormat="NDF"/>'
    )
    new = (
        '<title ref="r2" offset="0s" name="caption" start="0s" duration="30000/3000s">'
        '<text><text-style ref="ts1">Hi</text-style></text>'
        '<text-style-def id="ts1"><text-style font="Helvetica"/></text-style-def>'
        "</title>"
    )
    assert old in text
    (projects_dir / "title.fcpxml").write_text(text.replace(old, new, 1))
    result = _cut(
        path="title.fcpxml",
        ranges=[{"start": "1", "end": "2"}, {"start": "5", "end": "6"}],
        pad_before_s=0,
        pad_after_s=0,
    )
    root = _root(projects_dir / result["output"])
    ids = [e.get("id") for e in root.iter() if e.get("id")]
    assert len(ids) == len(set(ids))
    titles = root.findall(".//spine/title")
    assert len(titles) == 2
    for title in titles:
        definition = title.find("text-style-def")
        style = title.find("text/text-style")
        assert definition is not None and style is not None
        assert style.get("ref") == definition.get("id")
    assert [t.find("text-style-def").get("id") for t in titles] == ["ts1", "ts1-2"]


# --- 指摘の修正: duration を省略したクリップ・J/L カットの音声の範囲 ---

_CLIP30 = (
    '<asset-clip ref="r2" offset="0s" name="clip30" start="33000/3000s" '
    'duration="30000/3000s" format="r1" tcFormat="NDF"/>'
)


def _write_spine(projects_dir: Path, name: str, spine: str, seq_duration: str) -> str:
    """sample_30p (素材 r2 は 0〜30 秒) の spine と長さを差し替えたファイルを作る。"""
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    assert _CLIP30 in text
    text = text.replace(_CLIP30, spine, 1)
    text = text.replace(
        '<sequence format="r1" duration="30000/3000s"',
        f'<sequence format="r1" duration="{seq_duration}"',
        1,
    )
    (projects_dir / name).write_text(text)
    return name


def test_clip_without_duration_uses_the_asset_length(projects_dir):
    """duration を省略した asset-clip は、素材の終わりまでの長さとして扱う (黙って落とさない)。"""
    name = _write_spine(
        projects_dir,
        "no_duration.fcpxml",
        '<asset-clip ref="r2" offset="0s" name="a" start="20s" format="r1"/>'
        '<asset-clip ref="r2" offset="10s" name="b" start="0s" duration="10s" format="r1"/>',
        "20s",
    )
    result = _cut(path=name, ranges=[{"start": "5", "end": "15"}], pad_before_s=0, pad_after_s=0)
    assert result["duration_seconds"] == 10
    clips = _seq(projects_dir / result["output"]).findall("spine/asset-clip")
    assert [c.get("name") for c in clips] == ["a", "b"]
    assert _t(clips[0], "start") == 25 and _t(clips[0], "duration") == 5
    assert _t(clips[1], "start") == 0 and _t(clips[1], "duration") == 5


def test_item_without_a_known_duration_is_refused(projects_dir):
    name = _write_spine(
        projects_dir,
        "no_duration_title.fcpxml",
        '<title ref="r2" offset="0s" name="caption" start="0s"/>'
        '<asset-clip ref="r2" offset="10s" name="b" start="0s" duration="10s" format="r1"/>',
        "20s",
    )
    with pytest.raises(FcpAssistError, match=r"長さ \(duration\) が分かりません"):
        _cut(path=name, ranges=[{"start": "12", "end": "14"}])
    assert not (projects_dir / "no_duration_title.roughcut.fcpxml").exists()


def _split_edit(projects_dir: Path) -> str:
    """clip2 は音声だけ 1 秒前から始まる (J カット)。clip1 は音声を映像より短くしてある。"""
    return _write_spine(
        projects_dir,
        "split_edit.fcpxml",
        '<asset-clip ref="r2" offset="0s" name="c1" start="0s" duration="10s" '
        'audioStart="0s" audioDuration="3s" format="r1"/>'
        '<asset-clip ref="r2" offset="10s" name="c2" start="5s" duration="10s" '
        'audioStart="4s" audioDuration="11s" format="r1"/>',
        "20s",
    )


def _audio(clip: ET.Element) -> tuple[Fraction, Fraction]:
    return _t(clip, "audioStart"), _t(clip, "audioDuration")


def test_split_audio_is_cut_with_the_kept_part(projects_dir):
    """分けた各部分に、元の音声の範囲 (除いた区間の音声) が残らない。"""
    name = _split_edit(projects_dir)
    result = _cut(
        path=name,
        ranges=[{"start": "12", "end": "14"}, {"start": "16", "end": "18"}],
        pad_before_s=0,
        pad_after_s=0,
    )
    clips = _seq(projects_dir / result["output"]).findall("spine/asset-clip")
    assert [_audio(c) for c in clips] == [(7, 2), (11, 2)]


def test_split_audio_is_kept_on_a_side_that_was_not_cut(projects_dir):
    """切っていない側の音声のずらし (J カットの前の 1 秒) はそのまま残す。"""
    name = _split_edit(projects_dir)
    result = _cut(path=name, ranges=[{"start": "1", "end": "20"}], pad_before_s=0, pad_after_s=0)
    c1, c2 = _seq(projects_dir / result["output"]).findall("spine/asset-clip")
    assert _audio(c1) == (1, 2)  # 前を切った (音声は 0〜3 秒のうち 1〜3 秒)
    assert _audio(c2) == (4, 11)  # 切っていない


def test_split_audio_does_not_stick_out_before_the_new_timeline(projects_dir):
    name = _split_edit(projects_dir)
    result = _cut(path=name, ranges=[{"start": "10", "end": "20"}], pad_before_s=0, pad_after_s=0)
    (c2,) = _seq(projects_dir / result["output"]).findall("spine/asset-clip")
    assert _audio(c2) == (5, 10)


def test_kept_part_without_any_audio_is_refused(projects_dir):
    name = _split_edit(projects_dir)
    with pytest.raises(FcpAssistError, match="音声がありません"):
        _cut(path=name, ranges=[{"start": "5", "end": "7"}], pad_before_s=0, pad_after_s=0)


def _l_cut(projects_dir: Path) -> str:
    """c1 (0〜10 秒) の音声が 12 秒まで続く (L カット)。c2 は 10〜30 秒。"""
    return _write_spine(
        projects_dir,
        "l_cut.fcpxml",
        '<asset-clip ref="r2" offset="0s" name="c1" start="0s" duration="10s" '
        'audioStart="0s" audioDuration="12s" format="r1"/>'
        '<asset-clip ref="r2" offset="10s" name="c2" start="10s" duration="20s" format="r1"/>',
        "30s",
    )


def test_split_audio_is_cut_at_the_edge_of_a_kept_range(projects_dir):
    """クリップの境目で範囲が終わっても、除いた区間 (10〜12 秒) の音声を次の範囲に重ねない。"""
    name = _l_cut(projects_dir)
    result = _cut(
        path=name,
        ranges=[{"start": "0", "end": "10"}, {"start": "20", "end": "25"}],
        pad_before_s=0,
        pad_after_s=0,
    )
    c1 = _seq(projects_dir / result["output"]).findall("spine/asset-clip")[0]
    assert _audio(c1) == (0, 10)


def test_split_audio_inside_one_kept_range_is_unchanged(projects_dir):
    name = _l_cut(projects_dir)
    result = _cut(path=name, ranges=[{"start": "0", "end": "15"}], pad_before_s=0, pad_after_s=0)
    c1 = _seq(projects_dir / result["output"]).findall("spine/asset-clip")[0]
    assert _audio(c1) == (0, 12)


def test_lane_zero_children_are_the_clip_content(projects_dir):
    """lane="0" は lane の省略と同じ (クリップ自身の中身)。外すと空のクリップになる。"""
    name = _clip_with_content(projects_dir)
    text = (projects_dir / name).read_text()
    text = text.replace('<video ref="r2" offset', '<video ref="r2" lane="0" offset', 1)
    (projects_dir / "lane0.fcpxml").write_text(text)
    result = _cut(
        path="lane0.fcpxml", ranges=[{"start": "3", "end": "5"}], pad_before_s=0, pad_after_s=0
    )
    clip = _seq(projects_dir / result["output"]).find("spine/clip")
    assert clip is not None and clip.find("video") is not None
    assert [r["name"] for r in result["removed_connected"]] == ["overlay"]


def test_item_without_duration_after_the_ranges_is_not_read(projects_dir):
    """長さの分からない要素でも、指定した範囲より後ろにあるなら、粗編集は作れる。"""
    name = _write_spine(
        projects_dir,
        "no_duration_tail.fcpxml",
        '<asset-clip ref="r2" offset="0s" name="b" start="0s" duration="10s" format="r1"/>'
        '<title ref="r2" offset="10s" name="caption" start="0s"/>',
        "20s",
    )
    result = _cut(path=name, ranges=[{"start": "2", "end": "4"}], pad_before_s=0, pad_after_s=0)
    assert result["duration_seconds"] == 2


def test_clip_without_duration_and_start_on_a_timecoded_asset_is_refused(projects_dir):
    """start も duration も省略され、素材が 0 秒以外から始まるときは、長さを推測しない。"""
    name = _write_spine(
        projects_dir,
        "no_duration_tc.fcpxml",
        '<asset-clip ref="r2" offset="0s" name="a" format="r1"/>',
        "30s",
    )
    path = projects_dir / name
    path.write_text(
        path.read_text().replace('name="clip30" start="0s"', 'name="clip30" start="3600s"', 1)
    )
    with pytest.raises(FcpAssistError, match=r"長さ \(duration\) が分かりません"):
        _cut(path=name, ranges=[{"start": "1", "end": "2"}])


def test_clip_without_duration_and_start_reads_start_as_zero(projects_dir):
    name = _write_spine(
        projects_dir,
        "no_duration_start.fcpxml",
        '<asset-clip ref="r2" offset="0s" name="a" format="r1"/>',
        "30s",
    )
    result = _cut(path=name, ranges=[{"start": "25", "end": "30"}], pad_before_s=0, pad_after_s=0)
    assert result["duration_seconds"] == 5


def test_range_with_only_the_audio_of_an_l_cut_is_refused(projects_dir):
    """10〜12 秒には c1 の音声 (L カット) だけが入る。外すと音声が消えるので断る。"""
    name = _l_cut(projects_dir)
    with pytest.raises(FcpAssistError, match="音声だけが入るクリップ「c1」"):
        _cut(path=name, ranges=[{"start": "10", "end": "12"}], pad_before_s=0, pad_after_s=0)
    assert not (projects_dir / "l_cut.roughcut.fcpxml").exists()


def test_range_with_only_the_audio_of_a_j_cut_is_refused(projects_dir):
    """9〜10 秒には c2 の音声 (J カット、1 秒前から) だけが入る。"""
    name = _write_spine(
        projects_dir,
        "j_cut.fcpxml",
        '<asset-clip ref="r2" offset="0s" name="c1" start="0s" duration="10s" format="r1"/>'
        '<asset-clip ref="r2" offset="10s" name="c2" start="5s" duration="10s" '
        'audioStart="4s" audioDuration="11s" format="r1"/>',
        "20s",
    )
    with pytest.raises(FcpAssistError, match="音声だけが入るクリップ「c2」"):
        _cut(path=name, ranges=[{"start": "8", "end": "10"}], pad_before_s=0, pad_after_s=0)


def test_audio_outside_the_range_is_not_refused(projects_dir):
    name = _l_cut(projects_dir)
    result = _cut(path=name, ranges=[{"start": "13", "end": "15"}], pad_before_s=0, pad_after_s=0)
    assert result["duration_seconds"] == 2
