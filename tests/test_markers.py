import hashlib
import xml.etree.ElementTree as ET  # noqa: S405
from fractions import Fraction
from pathlib import Path

import pytest

from fcp_assist_mcp import service
from fcp_assist_mcp.errors import FcpAssistError
from fcp_assist_mcp.fcpxml import document


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _markers_of(path: Path):
    return [m for m in ET.parse(path).getroot().iter("marker")]  # noqa: S314 (テストの自作ファイル)


def test_marker_start_is_mapped_into_clip_source_time_exactly(projects_dir):
    # 15 秒 -> 449 フレーム (449 * 1001/30000)。クリップ game2 (offset 10.01s, start 3.003s) の中。
    result = service.add_markers_file(
        "sample_basic.fcpxml", [{"time": "15", "label": "ホームラン"}]
    )
    [placed] = result["markers"]
    assert placed["placed_time"] == "449449/30000s"
    assert placed["clip_name"] == "game2"
    # start = 90090/30000 + (449449 - 300300)/30000 = 239239/30000
    assert placed["marker_start_in_clip"] == "239239/30000s"
    out = projects_dir / result["output"]
    new = [m for m in _markers_of(out) if m.get("value") == "ホームラン"]
    assert new[0].get("start") == "239239/30000s"
    assert new[0].get("duration") == "1001/30000s"  # 既定は 1 フレーム


def test_original_file_is_never_modified(projects_dir):
    original = projects_dir / "sample_basic.fcpxml"
    before = _sha(original)
    result = service.add_markers_file("sample_basic.fcpxml", [{"time": "1", "label": "a"}])
    assert result["output"] == "sample_basic.markers.fcpxml"
    assert _sha(original) == before
    assert (projects_dir / result["output"]).exists()


def test_second_run_does_not_overwrite_first_output(projects_dir):
    a = service.add_markers_file("sample_basic.fcpxml", [{"time": "1", "label": "a"}])
    first_hash = _sha(projects_dir / a["output"])
    b = service.add_markers_file("sample_basic.fcpxml", [{"time": "2", "label": "b"}])
    assert a["output"] != b["output"]
    assert _sha(projects_dir / a["output"]) == first_hash


def test_timecode_start_offset_is_applied(projects_dir):
    result = service.add_markers_file("sample_tc3600.fcpxml", [{"time": "2", "label": "x"}])
    [placed] = result["markers"]
    # 絶対 86448/24s、クリップ offset 86400/24s、start 48/24s -> 48/24 + 48/24 = 4s
    assert placed["marker_start_in_clip"] == "96/24s"  # = 4 秒。分母は 24fps に揃える


def test_marker_in_gap_and_beside_existing_markers_and_filters_is_dtd_valid(
    projects_dir, dtd_validator
):
    result = service.add_markers_file(
        "sample_basic.fcpxml",
        [
            {"time": "1", "label": "既存マーカーのあるクリップ"},  # game1: 既存マーカーの後ろ
            {"time": "12", "label": "adjust-volume のあるクリップ"},  # game2
            {"time": "31", "label": "gap の上", "duration": "1"},  # 子のない gap
            {"time": "31.5", "label": "gap の上 2"},
        ],
    )
    out = projects_dir / result["output"]
    dtd_validator(out, "1.13")
    assert len(_markers_of(out)) == 1 + 4


def test_special_characters_in_label_are_escaped_not_injected(projects_dir, dtd_validator):
    label = '<filter-video name="x"/> & "q" \' 日本語\n2行目'
    result = service.add_markers_file("sample_basic.fcpxml", [{"time": "1", "label": label}])
    out = projects_dir / result["output"]
    root = ET.parse(out).getroot()  # noqa: S314
    assert [m.get("value") for m in root.iter("marker") if m.get("value") == label]
    assert list(root.iter("filter-video")) == []  # ラベルが要素として解釈されていない
    dtd_validator(out, "1.13")


def test_output_differs_from_original_only_by_added_markers(projects_dir):
    result = service.add_markers_file("sample_basic.fcpxml", [{"time": "1", "label": "a"}])
    original = ET.parse(projects_dir / "sample_basic.fcpxml").getroot()  # noqa: S314
    new = ET.parse(projects_dir / result["output"]).getroot()  # noqa: S314
    for root in (original, new):
        for m in list(root.iter("marker")):
            if m.get("value") == "a":
                for parent in root.iter():
                    if m in list(parent):
                        parent.remove(m)
    assert ET.canonicalize(ET.tostring(original), strip_text=True) == ET.canonicalize(
        ET.tostring(new), strip_text=True
    )


def test_out_of_range_is_refused_and_nothing_is_written(projects_dir):
    before = sorted(p.name for p in projects_dir.iterdir())
    with pytest.raises(FcpAssistError, match="範囲外"):
        service.add_markers_file("sample_basic.fcpxml", [{"time": "100", "label": "x"}])
    # ちょうど末尾 (35.035s) も範囲外
    with pytest.raises(FcpAssistError, match="範囲外"):
        service.add_markers_file("sample_basic.fcpxml", [{"time": "1051050/30000s", "label": "x"}])
    assert sorted(p.name for p in projects_dir.iterdir()) == before


def test_all_or_nothing_when_one_marker_is_invalid(projects_dir):
    before = sorted(p.name for p in projects_dir.iterdir())
    with pytest.raises(FcpAssistError, match="2 件目"):
        service.add_markers_file(
            "sample_basic.fcpxml",
            [{"time": "1", "label": "ok"}, {"time": "999", "label": "範囲外"}],
        )
    assert sorted(p.name for p in projects_dir.iterdir()) == before


@pytest.mark.parametrize(
    "label",
    ["", "   ", "a\x00b", "a\x08b", "x" * 201],
)
def test_invalid_labels_are_refused(projects_dir, label):
    with pytest.raises(FcpAssistError):
        service.add_markers_file("sample_basic.fcpxml", [{"time": "1", "label": label}])


def test_retimed_clip_is_refused(projects_dir):
    with pytest.raises(FcpAssistError, match="速度変更"):
        service.add_markers_file("sample_retime.fcpxml", [{"time": "1", "label": "x"}])


def test_negative_time_and_missing_keys_are_refused(projects_dir):
    with pytest.raises(FcpAssistError, match="負"):
        service.add_markers_file("sample_basic.fcpxml", [{"time": "-1", "label": "x"}])
    with pytest.raises(FcpAssistError, match="label"):
        service.add_markers_file("sample_basic.fcpxml", [{"time": "1"}])
    with pytest.raises(FcpAssistError, match="markers"):
        service.add_markers_file("sample_basic.fcpxml", [])


def test_too_many_markers_is_refused(projects_dir):
    many = [{"time": "1", "label": "x"}] * 1001
    with pytest.raises(FcpAssistError, match="多すぎ"):
        service.add_markers_file("sample_basic.fcpxml", many)


def test_project_selection(projects_dir):
    text = (projects_dir / "sample_basic.fcpxml").read_text()
    # 2 つ目のプロジェクトを足した FCPXML
    second = text.split("<project", 1)[1].split("</project>", 1)[0]
    doubled = text.replace(
        "</event>", f"<project{second.replace('Game 1', 'Game 2')}</project></event>"
    )
    (projects_dir / "two.fcpxml").write_text(doubled)
    with pytest.raises(FcpAssistError, match="複数"):
        service.add_markers_file("two.fcpxml", [{"time": "1", "label": "x"}])
    ok = service.add_markers_file("two.fcpxml", [{"time": "1", "label": "x"}], project="Game 2")
    assert ok["added"] == 1
    with pytest.raises(FcpAssistError, match="見つかりません"):
        service.add_markers_file("two.fcpxml", [{"time": "1", "label": "x"}], project="nope")


def test_bundle_input_writes_plain_fcpxml_next_to_bundle(projects_dir):
    bundle = projects_dir / "Game.fcpxmld"
    bundle.mkdir()
    (bundle / "Info.fcpxml").write_bytes((projects_dir / "sample_basic.fcpxml").read_bytes())
    inner_hash = _sha(bundle / "Info.fcpxml")
    result = service.add_markers_file("Game.fcpxmld", [{"time": "1", "label": "x"}])
    assert result["output"] == "Game.markers.fcpxml"
    assert _sha(bundle / "Info.fcpxml") == inner_hash


def test_fraction_arithmetic_has_no_float_drift(projects_dir):
    # 10 万フレーム先でも、フレーム境界にぴったり乗る (float なら誤差が出る)
    fd = Fraction(1001, 30000)
    frames = 99_999
    t = frames * fd
    doc = document.load(projects_dir / "sample_basic.fcpxml")
    assert doc.version == "1.13"
    assert (t // fd) == frames


# --- レビュー指摘への対応 -----------------------------------------------------


def test_marker_duration_may_end_exactly_at_clip_end_but_not_beyond(projects_dir):
    # sample_tc3600: クリップは 0〜20 秒 (480/24s)。19 秒から 1 秒 = ちょうど終端
    ok = service.add_markers_file(
        "sample_tc3600.fcpxml", [{"time": "19", "label": "end", "duration": "1"}]
    )
    assert ok["added"] == 1
    with pytest.raises(FcpAssistError, match="終わりを超えます"):
        service.add_markers_file(
            "sample_tc3600.fcpxml", [{"time": "19", "label": "too long", "duration": "1.5"}]
        )


def test_lone_surrogate_in_label_is_refused_cleanly(projects_dir):
    with pytest.raises(FcpAssistError):
        service.add_markers_file("sample_basic.fcpxml", [{"time": "1", "label": "a\ud800b"}])


def test_non_dict_marker_item_is_refused(projects_dir):
    with pytest.raises(FcpAssistError, match="形式が不正"):
        service.add_markers_file("sample_basic.fcpxml", ["not a dict"])  # type: ignore[list-item]


def test_output_permissions_follow_the_source_file(projects_dir):
    source = projects_dir / "sample_basic.fcpxml"
    source.chmod(0o644)
    out = (
        projects_dir
        / service.add_markers_file("sample_basic.fcpxml", [{"time": "1", "label": "a"}])["output"]
    )
    assert (out.stat().st_mode & 0o777) == 0o644


# --- 時刻の書き方を FCP に揃える (実際の FCP の書き出しは /3000s のような分母) -----------


def test_times_are_written_with_the_unreduced_denominator_fcp_uses(projects_dir, dtd_validator):
    # frameDuration="100/3000s" (約分すると 1/30)。FCP は /3000s で書くので、それに揃える。
    result = service.add_markers_file(
        "sample_30p.fcpxml",
        [{"time": "3", "label": "x"}, {"time": "3.5", "label": "y", "duration": "1"}],
    )
    first, second = result["markers"]
    assert first["placed_time"] == "9000/3000s"
    assert first["marker_start_in_clip"] == "42000/3000s"  # 11 秒 + 3 秒 = 14 秒
    assert second["marker_start_in_clip"] == "43500/3000s"
    out = projects_dir / result["output"]
    marks = _markers_of(out)
    assert marks[0].get("start") == "42000/3000s"
    assert marks[0].get("duration") == "100/3000s"  # 既定は 1 フレーム
    assert marks[1].get("duration") == "3000/3000s"
    dtd_validator(out, "1.13")


# --- conform-rate (実際の iPhone 素材に付いていた設定) --------------------------------------


def _with_conform_rate(projects_dir, scale_enabled):
    text = (projects_dir / "sample_basic.fcpxml").read_text()
    attr = "" if scale_enabled is None else f' scaleEnabled="{scale_enabled}"'
    # game1 の既存のマーカーの前に conform-rate を入れる (DTD の順序は、設定が先でマーカーが後)
    marker = '<marker start="150150/30000s"'
    assert marker in text
    text = text.replace(marker, f"<conform-rate{attr}/>\n{marker}", 1)
    name = f"conform_{scale_enabled}.fcpxml"
    (projects_dir / name).write_text(text)
    return name


def test_conform_rate_without_scaling_is_not_a_speed_change(projects_dir, dtd_validator):
    """scaleEnabled="0" は時間を伸び縮みさせない (フレームを合わせるだけ) ので追加できる。"""
    name = _with_conform_rate(projects_dir, "0")
    result = service.add_markers_file(name, [{"time": "1", "label": "x"}])
    assert result["added"] == 1
    # 1 秒はフレーム境界 (29 フレーム = 29029/30000s) に切り下げられ、その先は 1 対 1 のまま
    assert result["markers"][0]["marker_start_in_clip"] == "29029/30000s"
    dtd_validator(projects_dir / result["output"], "1.13")
    # 読み取りでも、速度変更とは表示しない
    item = service.read_timeline_file(name)["projects"][0]["items"][0]
    assert "has_time_remap" not in item


@pytest.mark.parametrize("scale", ["1", None])
def test_conform_rate_that_scales_time_is_still_refused(projects_dir, scale):
    name = _with_conform_rate(projects_dir, scale)
    with pytest.raises(FcpAssistError, match="速度変更"):
        service.add_markers_file(name, [{"time": "1", "label": "x"}])
    item = service.read_timeline_file(name)["projects"][0]["items"][0]
    assert item["has_time_remap"] is True


def test_marker_on_a_clip_without_duration(projects_dir):
    """duration を省略した asset-clip でも、素材の長さから範囲を判断する。"""
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    text = text.replace(
        ' duration="30000/3000s" format="r1" tcFormat="NDF"/>', ' format="r1" tcFormat="NDF"/>', 1
    )
    text = text.replace('start="33000/3000s"', 'start="60000/3000s"', 1)
    (projects_dir / "nodur.fcpxml").write_text(text)
    result = service.add_markers_file("nodur.fcpxml", [{"time": "9", "label": "a"}])
    assert result["markers"][0]["clip_name"] == "clip30"
