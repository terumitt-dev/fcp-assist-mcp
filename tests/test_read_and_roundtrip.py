import hashlib
import xml.etree.ElementTree as ET  # noqa: S405
from fractions import Fraction
from pathlib import Path

import pytest

from fcp_assist_mcp import service
from fcp_assist_mcp.errors import FcpAssistError
from fcp_assist_mcp.fcpxml import document
from fcp_assist_mcp.fcpxml.timecode import parse_time

SAMPLES = ["sample_basic.fcpxml", "sample_tc3600.fcpxml", "sample_retime.fcpxml"]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_read_timeline_basic(projects_dir):
    result = service.read_timeline_file("sample_basic.fcpxml")
    assert result["fcpxml_version"] == "1.13"
    assert result["file"] == "sample_basic.fcpxml"  # 絶対パスは返さない
    assert str(projects_dir) not in str(result)
    [project] = result["projects"]
    assert project["name"] == "Game 1"
    assert project["frame_duration"] == "1001/30000s"
    assert [i["kind"] for i in project["items"]] == ["asset-clip", "asset-clip", "gap"]
    second = project["items"][1]
    assert parse_time(second["timeline_start"]["time"]) == Fraction(300300, 30000)
    assert second["timeline_start"]["seconds"] == 10.01
    assert second["duration"]["seconds"] == 20.02


def test_existing_markers_are_listed_with_timeline_time(projects_dir):
    result = service.read_timeline_file("sample_basic.fcpxml")
    [marker] = result["projects"][0]["items"][0]["markers"]
    assert marker["label"] == "existing marker"
    assert marker["timeline_time"]["seconds"] == 5.005


def test_timecode_start_is_removed_from_timeline_time(projects_dir):
    item = service.read_timeline_file("sample_tc3600.fcpxml")["projects"][0]["items"][0]
    assert item["timeline_start"]["time"] == "0s"  # 先頭からの経過時間で返す


def test_retimed_clip_is_flagged(projects_dir):
    item = service.read_timeline_file("sample_retime.fcpxml")["projects"][0]["items"][0]
    assert item["has_time_remap"] is True


@pytest.mark.parametrize("name", SAMPLES)
def test_load_dump_roundtrip_is_semantically_identical(projects_dir, name):
    doc = document.load(projects_dir / name)
    out = projects_dir / f"rt-{name}"
    out.write_bytes(document.dump(doc))
    assert ET.canonicalize(from_file=out) == ET.canonicalize(from_file=projects_dir / name)


@pytest.mark.parametrize("name", SAMPLES)
def test_roundtrip_output_is_valid_per_fcp_dtd(projects_dir, dtd_validator, name):
    doc = document.load(projects_dir / name)
    out = projects_dir / f"rt-{name}"
    out.write_bytes(document.dump(doc))
    dtd_validator(out, doc.version)


def test_reading_does_not_modify_file(projects_dir):
    before = _sha(projects_dir / "sample_basic.fcpxml")
    service.read_timeline_file("sample_basic.fcpxml")
    assert _sha(projects_dir / "sample_basic.fcpxml") == before


def test_bundle_is_read_from_inner_file(projects_dir):
    bundle = projects_dir / "Game.fcpxmld"
    bundle.mkdir()
    (bundle / "Info.fcpxml").write_bytes((projects_dir / "sample_basic.fcpxml").read_bytes())
    result = service.read_timeline_file("Game.fcpxmld")
    assert result["projects"][0]["name"] == "Game 1"


# --- 悪意ある・壊れた入力 ---------------------------------------------------


def test_external_entity_is_refused_and_not_leaked(projects_dir):
    secret = projects_dir.parent / "secret.txt"
    secret.write_text("TOP-SECRET-VALUE")
    evil = projects_dir / "evil.fcpxml"
    evil.write_text(
        f'<?xml version="1.0"?>\n<!DOCTYPE fcpxml [<!ENTITY x SYSTEM "file://{secret}">]>\n'
        '<fcpxml version="1.13"><resources>&x;</resources></fcpxml>'
    )
    with pytest.raises(FcpAssistError) as exc:
        service.read_timeline_file("evil.fcpxml")
    assert "TOP-SECRET-VALUE" not in str(exc.value)


def test_entity_expansion_bomb_is_refused(projects_dir):
    bomb = projects_dir / "bomb.fcpxml"
    bomb.write_text(
        '<?xml version="1.0"?>\n<!DOCTYPE fcpxml [<!ENTITY a "aaaaaaaaaa">'
        '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
        '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>\n'
        '<fcpxml version="1.13"><resources>&c;</resources></fcpxml>'
    )
    with pytest.raises(FcpAssistError):
        service.read_timeline_file("bomb.fcpxml")


def test_broken_xml_gives_actionable_error(projects_dir):
    (projects_dir / "broken.fcpxml").write_text("<fcpxml version='1.13'><resources>")
    with pytest.raises(FcpAssistError, match="XML として読み込めません"):
        service.read_timeline_file("broken.fcpxml")


def test_non_fcpxml_root_is_refused(projects_dir):
    (projects_dir / "other.fcpxml").write_text("<html/>")
    with pytest.raises(FcpAssistError, match="FCPXML ではない"):
        service.read_timeline_file("other.fcpxml")


# --- transition と接続クリップ ------------------------------------------------


def test_connected_clips_and_their_markers_are_listed(projects_dir):
    items = service.read_timeline_file("sample_connected.fcpxml")["projects"][0]["items"]
    first = items[0]
    [overlay] = first["connected_clips"]
    assert overlay["name"] == "overlay"
    assert overlay["lane"] == "1"
    assert overlay["timeline_start"]["seconds"] == 2.0  # 親の先頭から 48 フレーム後
    [marker] = overlay["markers"]
    assert marker["label"] == "overlay marker"
    assert marker["timeline_time"]["seconds"] == 2.5  # 2.0 秒 + 12 フレーム (0.5 秒)


def test_nested_spine_is_reported_as_omitted(projects_dir):
    text = (projects_dir / "sample_connected.fcpxml").read_text()
    text = text.replace(
        '<asset-clip ref="r2" lane="1"',
        '<spine lane="2" offset="0s"><gap offset="0s" duration="24/24s"/></spine>'
        '<asset-clip ref="r2" lane="1"',
        1,
    )
    (projects_dir / "nested.fcpxml").write_text(text)
    first = service.read_timeline_file("nested.fcpxml")["projects"][0]["items"][0]
    assert any("nested spine" in o for o in first["omitted"])


def test_index_matches_between_read_and_add_markers_with_transition(projects_dir):
    read = service.read_timeline_file("sample_connected.fcpxml")["projects"][0]["items"]
    assert [(i["index"], i["name"]) for i in read] == [(0, "first"), (2, "second")]
    added = service.add_markers_file("sample_connected.fcpxml", [{"time": "15", "label": "x"}])
    [placed] = added["markers"]
    assert placed["clip_name"] == "second"
    assert placed["clip_index"] == 2  # 読み取り結果の index と同じ


def test_connected_fixture_is_dtd_valid(projects_dir, dtd_validator):
    dtd_validator(projects_dir / "sample_connected.fcpxml", "1.13")


@pytest.mark.parametrize("lane", ["", ' lane="0"'])
def test_clip_own_video_and_audio_are_not_listed_as_connected(projects_dir, lane):
    """clip の中の映像・音声 (lane 無し・lane="0") は、接続クリップではなく、中身として出す。"""
    text = (projects_dir / "sample_30p.fcpxml").read_text()
    old = (
        '<asset-clip ref="r2" offset="0s" name="clip30" start="33000/3000s" '
        'duration="30000/3000s" format="r1" tcFormat="NDF"/>'
    )
    new = (
        '<clip name="wrapped" offset="0s" start="33000/3000s" duration="30000/3000s">'
        f'<video ref="r2"{lane} offset="33000/3000s" start="33000/3000s" duration="30000/3000s"/>'
        '<title ref="r2" lane="1" name="caption" offset="36000/3000s" duration="3000/3000s"/>'
        "</clip>"
    )
    assert old in text
    (projects_dir / "wrapped.fcpxml").write_text(text.replace(old, new, 1))
    [clip] = service.read_timeline_file("wrapped.fcpxml")["projects"][0]["items"]
    [content] = clip["contents"]
    assert (content["kind"], content["ref"]) == ("video", "r2")
    assert content["timeline_start"]["seconds"] == 0.0  # 親のクリップと同じ位置
    assert "lane" not in content
    assert [c["name"] for c in clip["connected_clips"]] == ["caption"]
