"""編集のくせ (プロファイル) の集計と、新しい素材への当てはめ (build_profile / apply_profile)。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import xml.etree.ElementTree as ET  # noqa: S405
from fractions import Fraction
from pathlib import Path

import pytest
from mcp.types import TextContent

from scissaihands import server as srv
from scissaihands import service
from scissaihands.errors import FcpAssistError
from scissaihands.fcpxml import profile as profiles
from scissaihands.fcpxml.timecode import parse_time

FD_2997 = Fraction(1001, 30000)


def _root(path: Path) -> ET.Element:
    return ET.parse(path).getroot()  # noqa: S314 (テストの自作ファイル)


def _spine(path: Path) -> list[ET.Element]:
    spine = _root(path).find(".//sequence/spine")
    assert spine is not None
    return list(spine)


def _t(element: ET.Element, name: str) -> Fraction:
    return parse_time(element.get(name, "0s"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_profile(projects_dir: Path, genre_data: dict, name: str = "my.json") -> str:
    data = profiles.new_profile_document({"softball": genre_data})
    (projects_dir / name).write_text(json.dumps(data), encoding="utf-8")
    return name


def _genre(median=4.0, p90=6.0, before=1.0, after=2.0) -> dict:
    def dist(v, n=3):
        keys = ("mean", "median", "p10", "p25", "p75", "p90", "min", "max")
        return {"count": n, **{k: v for k in keys}}

    lengths = dist(median)
    lengths["p90"] = p90
    margins = {
        "before": dist(before) if before is not None else {"count": 0},
        "after": dist(after) if after is not None else {"count": 0},
    }
    return {"cut_length_seconds": lengths, "marker_margin_seconds": margins}


# --- 集計 -----------------------------------------------------------------------------------


def test_stats_count_clips_gaps_markers_and_roles(projects_dir):
    stats = profiles.collect_stats(_root(projects_dir / "sample_basic.fcpxml"))
    assert stats.cut_lengths == [Fraction(300300, 30000), Fraction(600600, 30000)]
    assert stats.gaps == 1
    assert stats.markers == 1
    # game1 の 5.005 秒にマーカー。クリップの先頭から 5.005 秒、終わりまで 5.005 秒
    assert stats.margins_before == [Fraction(150150, 30000)]
    assert stats.margins_after == [Fraction(150150, 30000)]
    assert stats.roles == {"dialogue": 2}


def test_markers_of_a_retimed_clip_are_not_counted_as_margins(projects_dir):
    """速度を変えたクリップのマーカーは、素材の時間なので余白を等速として集計しない。"""
    text = (projects_dir / "sample_retime.fcpxml").read_text()
    # 半速のクリップ (素材 10 秒をタイムライン 20 秒) の、素材 5 秒目にマーカー
    tail = "</timeMap>"
    assert text.count(tail) == 1
    text = text.replace(tail, tail + '<marker start="5s" duration="1/24s" value="hit"/>', 1)
    (projects_dir / "retime_marker.fcpxml").write_text(text)
    stats = profiles.collect_stats(_root(projects_dir / "retime_marker.fcpxml"))
    assert stats.cut_lengths == [Fraction(20)]
    assert stats.markers == 0
    assert stats.margins_before == [] and stats.margins_after == []


def test_sub_roles_are_counted_under_the_main_role(projects_dir):
    text = (projects_dir / "sample_basic.fcpxml").read_text()
    text = text.replace('audioRole="dialogue"', 'audioRole="dialogue.dialogue-1"', 1)
    (projects_dir / "roles.fcpxml").write_text(text)
    stats = profiles.collect_stats(_root(projects_dir / "roles.fcpxml"))
    assert stats.roles == {"dialogue": 2}


def test_clip_content_with_lane_zero_is_not_counted_as_connected(projects_dir):
    """clip の中の映像 (lane="0") は接続クリップではない。lane="1" のタイトルだけ数える。"""
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    old = (
        '<asset-clip ref="r2" offset="0s" name="clip30" start="33000/3000s" '
        'duration="30000/3000s" format="r1" tcFormat="NDF"/>'
    )
    new = (
        '<clip name="wrapped" offset="0s" start="33000/3000s" duration="30000/3000s">'
        '<video ref="r2" lane="0" offset="33000/3000s" start="33000/3000s" '
        'duration="30000/3000s"/>'
        '<title ref="r2" lane="1" name="caption" offset="36000/3000s" duration="3000/3000s"/>'
        "</clip>"
    )
    assert old in text
    (projects_dir / "lane0.fcpxml").write_text(text.replace(old, new, 1))
    assert profiles.collect_stats(_root(projects_dir / "lane0.fcpxml")).connected == 1


def test_build_profile_saves_only_numbers(projects_dir):
    original = _sha(projects_dir / "sample_basic.fcpxml")
    result = service.build_profile_file(
        [{"path": "sample_basic.fcpxml"}, {"path": "sample_30p.fcpxml"}], "softball"
    )
    assert result["output"] == "profile.json"
    assert _sha(projects_dir / "sample_basic.fcpxml") == original  # 読んだ側は変えない
    text = (projects_dir / "profile.json").read_text(encoding="utf-8")
    data = json.loads(text)
    assert data["schema_version"] == 1 and data["tool"] == "scissaihands"
    g = data["genres"]["softball"]
    assert g["projects"] == 2
    lengths = g["cut_length_seconds"]
    assert lengths["count"] == 3  # 10.01, 20.02, 10 (gap は数えない)
    assert lengths["median"] == 10.01
    assert lengths["min"] == 10.0 and lengths["max"] == 20.02
    assert g["cuts_per_minute"] == pytest.approx(3 / ((35.035 + 10) / 60), abs=0.001)
    assert g["marker_margin_seconds"]["before"]["median"] == 5.005
    assert g["audio_role_share"] == {"dialogue": 1.0}
    assert g["kept_ratio"] is None
    assert g["not_measured"] == ["silence_trim"]
    # 素材名、プロジェクト名、マーカーの文言、パスは入らない
    for word in ("game1", "Game 1", "existing marker", "Example", "Volumes", "clip30"):
        assert word not in text


def test_build_profile_never_overwrites(projects_dir):
    first = service.build_profile_file([{"path": "sample_basic.fcpxml"}], "softball")
    before = _sha(projects_dir / first["output"])
    second = service.build_profile_file(["sample_30p.fcpxml"], "softball")
    assert second["output"] == "profile-2.json"
    assert _sha(projects_dir / "profile.json") == before


def test_kept_ratio_from_raw_and_final_pairs(projects_dir):
    result = service.build_profile_file(
        [{"path": "sample_30p.fcpxml"}],
        "softball",
        pairs=[{"raw": "sample_basic.fcpxml", "final": "sample_30p.fcpxml"}],
    )
    ratio = result["profile"]["kept_ratio"]
    assert ratio["pairs"] == 1
    assert ratio["mean"] == pytest.approx(10 / 35.035, abs=0.001)


def test_base_profile_keeps_other_genres(projects_dir):
    service.build_profile_file(["sample_basic.fcpxml"], "softball", name="base")
    result = service.build_profile_file(
        ["sample_30p.fcpxml"], "baseball", base_profile="base.json", name="both"
    )
    assert result["genres"] == ["baseball", "softball"]
    assert result["replaced_existing_genre"] is False
    again = service.build_profile_file(
        ["sample_30p.fcpxml"], "softball", base_profile="both.json", name="both"
    )
    assert again["output"] == "both-2.json"
    assert again["replaced_existing_genre"] is True
    data = json.loads((projects_dir / "both-2.json").read_text())
    assert data["genres"]["softball"]["cut_length_seconds"]["count"] == 1


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"sources": [], "genre": "softball"}, "sources が空"),
        ({"sources": ["sample_basic.fcpxml"], "genre": " "}, "genre が空"),
        ({"sources": ["sample_basic.fcpxml"], "genre": "a\nb"}, "使えない文字"),
        ({"sources": ["sample_basic.fcpxml"], "genre": "x", "name": "../evil"}, "name"),
        ({"sources": ["sample_basic.fcpxml"], "genre": "x", "name": "a/b"}, "name"),
        ({"sources": [{"project": "x"}], "genre": "x"}, "path が指定されていません"),
        ({"sources": ["sample_basic.fcpxml"], "genre": "x", "pairs": [{"raw": "a"}]}, "final"),
        ({"sources": ["sample_basic.fcpxml"], "genre": "x", "base_profile": "nope.json"}, "外"),
    ],
)
def test_build_profile_bad_inputs(projects_dir, kwargs, message):
    names = sorted(p.name for p in projects_dir.iterdir())
    with pytest.raises(FcpAssistError, match=message):
        service.build_profile_file(kwargs.pop("sources"), kwargs.pop("genre"), **kwargs)
    assert sorted(p.name for p in projects_dir.iterdir()) == names


def test_build_profile_source_outside_the_folder_is_refused(projects_dir, tmp_path):
    outside = tmp_path / "outside.fcpxml"
    outside.write_bytes((projects_dir / "sample_basic.fcpxml").read_bytes())
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.build_profile_file([str(outside)], "softball")


# --- 当てはめ -------------------------------------------------------------------------------


def test_apply_trims_around_markers_and_shortens_long_clips(projects_dir):
    name = _write_profile(projects_dir, _genre(median=4.0, p90=6.0, before=1.0, after=2.0))
    original = _sha(projects_dir / "sample_basic.fcpxml")
    result = service.apply_profile_file("sample_basic.fcpxml", name, "softball")
    assert result["output"] == "sample_basic.profiled.fcpxml"
    assert _sha(projects_dir / "sample_basic.fcpxml") == original
    assert [p["action"] for p in result["plan"]] == ["around_markers", "shortened", "removed"]
    assert result["changed"] is True
    pieces = _spine(projects_dir / result["output"])
    assert [p.get("name") for p in pieces] == ["game1", "game2"]
    first, second = pieces
    # マーカー (5.005 秒) の 1 秒前から 2 秒後。境界はフレームに揃える
    assert _t(first, "start") == (Fraction(150150, 30000) - 1) // FD_2997 * FD_2997
    assert _t(first, "start") + _t(first, "duration") >= Fraction(150150, 30000) + 2
    assert first.find("marker") is not None  # 範囲の中のマーカーは残る
    # 長いクリップは、素材の使い始め (3.003 秒) から中央値の 4 秒
    assert _t(second, "start") == Fraction(90090, 30000)
    assert abs(_t(second, "duration") - 4) < FD_2997
    # 位置は詰めて、すき間なく並ぶ
    assert _t(second, "offset") == _t(first, "offset") + _t(first, "duration")
    assert result["rules"]["margin_from_profile"] is True


def test_apply_with_nothing_to_trim_reports_no_change(projects_dir):
    name = _write_profile(projects_dir, _genre(median=50.0, p90=100.0))
    result = service.apply_profile_file("sample_30p.fcpxml", name, "softball")
    assert result["changed"] is False
    assert [p["action"] for p in result["plan"]] == ["kept"]
    [clip] = _spine(projects_dir / result["output"])
    assert _t(clip, "duration") == 10


def test_apply_without_marker_stats_uses_the_default_margin(projects_dir):
    name = _write_profile(projects_dir, _genre(before=None, after=None))
    result = service.apply_profile_file("sample_basic.fcpxml", name, "softball")
    assert result["rules"]["margin_from_profile"] is False
    assert result["rules"]["margin_before_seconds"] == 2.0


def test_apply_keeps_a_retimed_clip_whole(projects_dir):
    name = _write_profile(projects_dir, _genre(median=4.0, p90=6.0))
    original = _spine(projects_dir / "sample_retime.fcpxml")[0]
    result = service.apply_profile_file("sample_retime.fcpxml", name, "softball")
    assert result["plan"][0]["action"] == "kept"
    [clip] = _spine(projects_dir / result["output"])
    assert clip.find("timeMap") is not None
    assert {k: clip.get(k) for k in ("start", "duration")} == {
        k: original.get(k) for k in ("start", "duration")
    }


def test_apply_round_trip_from_a_built_profile(projects_dir):
    """過去の編集から作ったプロファイルを当てはめると、編集が変わる (受け入れ条件の形)。"""
    built = service.build_profile_file(["sample_basic.fcpxml"], "softball")
    result = service.apply_profile_file("sample_basic.fcpxml", built["output"], "softball")
    assert result["changed"] is True
    assert result["duration_seconds"] < result["source_duration_seconds"]
    # 長いクリップ (20.02 秒) は、カットの長さの中央値 (15.015 秒) 前後に短くなる
    second = _spine(projects_dir / result["output"])[1]
    assert abs(_t(second, "duration") - Fraction(15015, 1000)) < FD_2997


def test_profiled_output_stays_in_sync(projects_dir):
    """各クリップの、新しい位置で見える素材の時刻が、元のタイムラインと同じ。"""
    name = _write_profile(projects_dir, _genre(median=4.0, p90=6.0, before=1.0, after=2.0))
    result = service.apply_profile_file("sample_basic.fcpxml", name, "softball")
    before = {c.get("name"): c for c in _spine(projects_dir / "sample_basic.fcpxml")}
    for piece in _spine(projects_dir / result["output"]):
        src = before[piece.get("name")]
        # 素材の時刻 s は、元ではタイムラインの offset + (s - start) にあった
        s = _t(piece, "start")
        assert _t(src, "start") <= s
        assert s + _t(piece, "duration") <= _t(src, "start") + _t(src, "duration")
        assert piece.get("ref") == src.get("ref")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json", "JSON として読めません"),
        ('{"tool": "other", "schema_version": 1, "genres": {}}', "このツールで作った"),
        ('{"tool": "scissaihands", "schema_version": 2, "genres": {}}', "版"),
        ('{"tool": "scissaihands", "schema_version": 1, "genres": {}}', "ジャンル「softball」"),
        ("[1, 2]", "形式が不正"),
    ],
)
def test_bad_profiles_are_refused(projects_dir, content, message):
    (projects_dir / "bad.json").write_text(content)
    names = sorted(p.name for p in projects_dir.iterdir())
    with pytest.raises(FcpAssistError, match=message):
        service.apply_profile_file("sample_basic.fcpxml", "bad.json", "softball")
    assert sorted(p.name for p in projects_dir.iterdir()) == names


@pytest.mark.parametrize("bad", [float("nan"), -1.0, 1e9, True, "4"])
def test_bad_numbers_in_a_profile_are_refused(projects_dir, bad):
    genre = _genre()
    genre["cut_length_seconds"]["median"] = bad
    data = profiles.new_profile_document({"softball": genre})
    (projects_dir / "bad.json").write_text(json.dumps(data))  # NaN は JSON の NaN として書かれる
    with pytest.raises(FcpAssistError):
        service.apply_profile_file("sample_basic.fcpxml", "bad.json", "softball")


def test_profile_must_be_a_json_file_inside_the_folder(projects_dir, tmp_path):
    (projects_dir / "p.txt").write_text("{}")
    with pytest.raises(FcpAssistError, match=".json"):
        service.apply_profile_file("sample_basic.fcpxml", "p.txt", "softball")
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(profiles.new_profile_document({"softball": _genre()})))
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.apply_profile_file("sample_basic.fcpxml", str(outside), "softball")
    (projects_dir / "big.json").write_text(" " * (service.MAX_PROFILE_BYTES + 1))
    with pytest.raises(FcpAssistError, match="大きすぎます"):
        service.apply_profile_file("sample_basic.fcpxml", "big.json", "softball")


# --- MCP -----------------------------------------------------------------------------------


def test_profile_tools_are_registered_with_safe_annotations():
    tools = {t.name: t for t in asyncio.run(srv.server.list_tools())}
    for name in ("build_profile", "apply_profile"):
        annotations = tools[name].annotations
        assert annotations is not None
        assert annotations.read_only_hint is False
        assert annotations.destructive_hint is False
        assert annotations.open_world_hint is False


def _call(name: str, args: dict) -> dict:
    result = asyncio.run(srv.server.call_tool(name, args))
    content = result.content if hasattr(result, "content") else result
    return json.loads(next(c.text for c in content if isinstance(c, TextContent)))


def test_profile_tools_end_to_end(projects_dir):
    built = _call(
        "build_profile",
        {"sources": [{"path": "sample_basic.fcpxml"}], "genre": "softball", "name": "sb"},
    )
    assert built["output"] == "sb.json"
    applied = _call(
        "apply_profile",
        {"path": "sample_basic.fcpxml", "profile": "sb.json", "genre": "softball"},
    )
    assert applied["output"] == "sample_basic.profiled.fcpxml"
    assert applied["changed"] is True


# --- レビュー指摘の修正 ---------------------------------------------------------------------


def test_zero_margin_from_the_profile_is_used_and_reported_as_zero(projects_dir):
    """中央値が 0 秒の余白は、既定値 (2 秒) に置き換えず、0 秒として使い、0 秒と返す。"""
    name = _write_profile(projects_dir, _genre(median=4.0, p90=6.0, before=0.0, after=1.0))
    result = service.apply_profile_file("sample_basic.fcpxml", name, "softball")
    assert result["rules"]["margin_before_seconds"] == 0.0
    first = _spine(projects_dir / result["output"])[0]
    # マーカー (5.005 秒) の位置から始まる (フレームに揃えて切り捨て)
    assert _t(first, "start") == Fraction(150150, 30000) // FD_2997 * FD_2997


def test_zero_margins_still_keep_the_marker_frame(projects_dir):
    name = _write_profile(projects_dir, _genre(median=4.0, p90=6.0, before=0.0, after=0.0))
    result = service.apply_profile_file("sample_basic.fcpxml", name, "softball")
    first = _spine(projects_dir / result["output"])[0]
    assert _t(first, "duration") >= FD_2997
    assert first.find("marker") is not None


def test_zero_after_margin_still_keeps_the_marker_frame(projects_dir):
    """前の余白だけあり、後ろが 0 秒でも、マーカーのフレーム (見せ場) とマーカーは残る。"""
    name = _write_profile(projects_dir, _genre(median=4.0, p90=6.0, before=1.0, after=0.0))
    result = service.apply_profile_file("sample_basic.fcpxml", name, "softball")
    first = _spine(projects_dir / result["output"])[0]
    marker = first.find("marker")
    assert marker is not None
    m = _t(marker, "start")
    assert _t(first, "start") <= m < _t(first, "start") + _t(first, "duration")


def test_cut_length_that_rounds_to_zero_is_refused(projects_dir):
    name = _write_profile(projects_dir, _genre(median=0.0004, p90=6.0))
    with pytest.raises(FcpAssistError, match="短すぎます"):
        service.apply_profile_file("sample_basic.fcpxml", name, "softball")


def test_broken_genre_in_the_base_profile_is_not_carried_over(projects_dir):
    data = profiles.new_profile_document({"broken": {"cut_length_seconds": {"count": "x"}}})
    (projects_dir / "base.json").write_text(json.dumps(data))
    names = sorted(p.name for p in projects_dir.iterdir())
    with pytest.raises(FcpAssistError, match="ジャンル「broken」の値が不正"):
        service.build_profile_file(["sample_basic.fcpxml"], "softball", base_profile="base.json")
    assert sorted(p.name for p in projects_dir.iterdir()) == names
    # 置き換えるジャンル自体は壊れていてもよい
    data = profiles.new_profile_document({"softball": {"cut_length_seconds": {"count": "x"}}})
    (projects_dir / "base2.json").write_text(json.dumps(data))
    result = service.build_profile_file(
        ["sample_basic.fcpxml"], "softball", base_profile="base2.json"
    )
    assert result["replaced_existing_genre"] is True


def test_pairs_given_as_plain_strings_get_a_clear_message(projects_dir):
    with pytest.raises(FcpAssistError, match="文字列では指定できません"):
        service.build_profile_file(
            ["sample_basic.fcpxml"], "softball", pairs=["sample_basic.fcpxml"]
        )


# --- 長さを省略したクリップ・音声だけずらした編集 (P4 の指摘と同じ書き方の箇所) ---


def _no_duration(projects_dir: Path) -> str:
    """duration を省略したクリップ (素材 r2 の 20〜30 秒 = 10 秒) だけのタイムライン。"""
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    text = text.replace(
        ' duration="30000/3000s" format="r1" tcFormat="NDF"/>', ' format="r1" tcFormat="NDF"/>', 1
    )
    text = text.replace('start="33000/3000s"', 'start="60000/3000s"', 1)
    (projects_dir / "nodur.fcpxml").write_text(text)
    return "nodur.fcpxml"


def test_stats_use_the_asset_length_when_duration_is_omitted(projects_dir):
    stats = profiles.collect_stats(_root(projects_dir / _no_duration(projects_dir)))
    assert stats.cut_lengths == [10]


def test_apply_shortens_a_clip_without_duration(projects_dir):
    """長さを省略したクリップも、0 秒として消さずに、中央値の長さに短くする。"""
    name = _write_profile(projects_dir, _genre(median=4.0, p90=6.0))
    result = service.apply_profile_file(_no_duration(projects_dir), name, "softball")
    assert result["plan"][0]["action"] == "shortened"
    [clip] = _spine(projects_dir / result["output"])
    assert _t(clip, "start") == 20 and _t(clip, "duration") == 4


def test_retimed_clip_with_split_audio_does_not_stick_out_before_the_start(projects_dir):
    """丸ごと残す速度変更クリップでも、新しい先頭より前にはみ出す音声は切る。"""
    text = (projects_dir / "sample_retime.fcpxml").read_text()
    head = 'offset="0s" name="slow" start="0s"'
    assert head in text
    # 映像は素材の 1 秒目から、音声はその 1 秒前 (0 秒目) から 2 秒 (J カット)
    text = text.replace(
        head, 'offset="0s" name="slow" start="1s" audioStart="0s" audioDuration="2s"', 1
    )
    (projects_dir / "retime_split.fcpxml").write_text(text)
    name = _write_profile(projects_dir, _genre(median=4.0, p90=6.0))
    result = service.apply_profile_file("retime_split.fcpxml", name, "softball")
    [out] = _spine(projects_dir / result["output"])
    assert _t(out, "audioStart") == 1 and _t(out, "audioDuration") == 1


def _rename_tool(projects_dir, src, dst, old):
    data = json.loads((projects_dir / src).read_text(encoding="utf-8"))
    data["tool"] = old
    (projects_dir / dst).write_text(json.dumps(data), encoding="utf-8")


def test_profile_saved_under_the_old_name_still_works(projects_dir):
    """名前を変える前 (fcp-assist-mcp) に保存したプロファイルも、読める。"""
    service.build_profile_file(["sample_basic.fcpxml"], "softball", name="new")
    _rename_tool(projects_dir, "new.json", "old.json", "fcp-assist-mcp")
    applied = service.apply_profile_file("sample_basic.fcpxml", "old.json", "softball")
    assert applied["output"]
    merged = service.build_profile_file(
        ["sample_30p.fcpxml"], "baseball", base_profile="old.json", name="merged"
    )
    assert merged["genres"] == ["baseball", "softball"]
    saved = json.loads((projects_dir / merged["output"]).read_text(encoding="utf-8"))
    assert saved["tool"] == "scissaihands"  # 新しく書くときは新しい名前
