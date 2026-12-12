"""締め (過去のプロジェクトの末尾を、素材ごと複製して付ける)。"""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET  # noqa: S405
from fractions import Fraction
from pathlib import Path

import pytest

from scissaihands import service
from scissaihands.errors import FcpAssistError
from scissaihands.fcpxml import outro
from scissaihands.fcpxml import plan as plans
from scissaihands.fcpxml.timecode import parse_time

RAW = "sample_raw.fcpxml"
OUTRO = "sample_outro.fcpxml"
BASE = {"schema_version": 1}


def _root(path: Path) -> ET.Element:
    return ET.parse(path).getroot()  # noqa: S314 (テストの自作ファイル)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _build(projects_dir, data, **kw):
    (projects_dir / "p.json").write_text(json.dumps({**BASE, **data}), encoding="utf-8")
    return service.build_from_plan_file(RAW, "p.json", **kw)


def _ids(root: ET.Element) -> list[str]:
    return [e.get("id") for e in root.iter() if e.get("id")]


def _spine(root: ET.Element) -> list[ET.Element]:
    return list(root.find(".//spine"))  # type: ignore[union-attr]


# --- 取り出し -----------------------------------------------------------------------------


def test_tail_is_found_automatically_at_the_end(projects_dir):
    tail = outro.extract_tail(_root(projects_dir / OUTRO))
    assert [i.tag for i in tail.items] == ["video", "gap"]
    assert sorted(r.tag for r in tail.resources.values()) == ["asset", "effect", "effect", "format"]
    assert "Past" in tail.description


def test_explicit_start_index_and_bad_indexes(projects_dir):
    root = _root(projects_dir / OUTRO)
    assert len(outro.extract_tail(root, None, 1).items) == 2  # 背景と空白
    assert len(outro.extract_tail(root, None, 2).items) == 1  # 空白だけ
    for bad in (-1, 3, 99):
        with pytest.raises(FcpAssistError, match="from_index"):
            outro.extract_tail(root, None, bad)
    with pytest.raises(FcpAssistError, match="使えない要素"):
        outro.extract_tail(root, None, 0)  # 本編のクリップは、締めにできない


def test_a_project_without_a_tail_is_refused_with_a_hint(projects_dir):
    with pytest.raises(FcpAssistError, match="見つかりません"):
        outro.extract_tail(_root(projects_dir / RAW))


def test_extracting_does_not_change_the_source(projects_dir):
    before = _sha(projects_dir / OUTRO)
    root = _root(projects_dir / OUTRO)
    snapshot = ET.tostring(root)
    outro.extract_tail(root)
    assert ET.tostring(root) == snapshot and _sha(projects_dir / OUTRO) == before


# --- 付ける -------------------------------------------------------------------------------

PLAN_WITH_OUTRO = {"outro": {"source": OUTRO}}


def test_outro_is_appended_with_all_its_resources(projects_dir):
    result = _build(projects_dir, PLAN_WITH_OUTRO)
    root = _root(projects_dir / result["output"])
    spine = _spine(root)
    assert [c.tag for c in spine] == ["asset-clip", "video", "gap"]
    # 本編 60 秒のあとに、締め (背景 1.8 秒 + 空白 0.2 秒) が続く
    assert parse_time(spine[1].get("offset")) == 60
    assert parse_time(spine[2].get("offset")) == Fraction(60) + Fraction(11400 - 6000, 3000)
    assert parse_time(root.find(".//sequence").get("duration")) == Fraction(62)
    # 背景の効果・ロゴの素材とその形式・テロップの種類 (1080p30 の形式は、すでにあるので増やさない)
    assert result["outro"]["resources_copied"] == 4
    # 参照が、複製先の resources のどれかを指している
    ids = set(_ids(root))
    for element in root.find(".//spine").iter():
        for key in ("ref", "format"):
            if element.get(key):
                assert element.get(key) in ids, (element.tag, key)


def test_ids_stay_unique_when_the_target_uses_the_same_ids(projects_dir):
    root = _root(projects_dir / _build(projects_dir, PLAN_WITH_OUTRO)["output"])
    ids = _ids(root)
    assert len(ids) == len(set(ids))
    # 元 (sample_raw) の r1 (形式)・r2 (素材) は、そのまま残る
    resources = {r.get("id"): r for r in root.find("resources")}
    assert resources["r2"].get("name") == "raw" and resources["r1"].tag == "format"


def test_resources_that_the_target_already_has_are_reused_not_duplicated(projects_dir):
    """付ける先に同じ効果・素材・形式がある (同じ uid・同じ形式) ときは、定義を増やさない。"""
    (projects_dir / "p.json").write_text(json.dumps({**BASE, **PLAN_WITH_OUTRO}))
    result = service.build_from_plan_file(OUTRO, "p.json")
    assert result["outro"]["resources_copied"] == 0 and result["outro"]["resources_reused"] == 4
    before = len(list(_root(projects_dir / OUTRO).find("resources")))
    after = len(list(_root(projects_dir / result["output"]).find("resources")))
    assert after == before


def test_style_ids_do_not_clash_with_the_telops_added_before(projects_dir):
    data = {
        "telops": [{"time": 5, "text": "テロップ", "duration": 1, "template": 0}],
        **PLAN_WITH_OUTRO,
    }
    root = _root(
        projects_dir
        / _build(projects_dir, data, template_sources=["sample_titles.fcpxml"])["output"]
    )
    style_ids = [d.get("id") for d in root.iter("text-style-def")]
    assert len(style_ids) == len(set(style_ids)) and len(style_ids) >= 2
    # 締めのテロップの文字が、締めの書式を指したまま
    outro_title = next(t for t in _spine(root)[1].iter("title"))
    ref = outro_title.find("text/text-style").get("ref")
    definition = next(d for d in root.iter("text-style-def") if d.get("id") == ref)
    assert definition.find("text-style").get("fontSize") == "135"


def test_outro_comes_after_cuts_slowmo_and_telops(projects_dir):
    data = {
        "cuts": [{"start": 10, "end": 20}],
        "slowmo": [{"start": 12, "end": 13}],
        "telops": [{"time": 15, "text": "a", "duration": 1, "template": 1}],
        **PLAN_WITH_OUTRO,
    }
    root = _root(
        projects_dir
        / _build(projects_dir, data, template_sources=["sample_titles.fcpxml"])["output"]
    )
    spine = _spine(root)
    assert spine[-2].tag == "video" and spine[-1].tag == "gap"
    # 本編 = 10 秒 + スローの 1 秒、そのあとに締め 2 秒
    assert parse_time(root.find(".//sequence").get("duration")) == Fraction(13)


def test_result_is_valid_fcpxml(projects_dir, dtd_validator):
    out = projects_dir / _build(projects_dir, PLAN_WITH_OUTRO)["output"]
    dtd_validator(out, "1.15")


def test_original_files_are_untouched(projects_dir):
    before = (_sha(projects_dir / RAW), _sha(projects_dir / OUTRO))
    _build(projects_dir, PLAN_WITH_OUTRO)
    assert (_sha(projects_dir / RAW), _sha(projects_dir / OUTRO)) == before


def test_newer_outro_source_is_refused(projects_dir):
    text = (
        (projects_dir / OUTRO).read_text().replace('fcpxml version="1.15"', 'fcpxml version="1.16"')
    )
    (projects_dir / "newer.fcpxml").write_text(text)
    with pytest.raises(FcpAssistError, match="版"):
        _build(projects_dir, {"outro": {"source": "newer.fcpxml"}})
    assert not list(projects_dir.glob("*.draft*.fcpxml"))


def test_outro_source_must_be_inside_the_allowed_folder(projects_dir):
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        _build(projects_dir, {"outro": {"source": "../etc.fcpxml"}})
    with pytest.raises(FcpAssistError):
        _build(projects_dir, {"outro": {"source": "/etc/hosts"}})


def test_dry_run_reports_the_outro_without_writing(projects_dir):
    result = _build(projects_dir, PLAN_WITH_OUTRO, dry_run=True)
    assert result["applied"]["outro"] == 1 and result["outro"]["items"] == 2
    assert not list(projects_dir.glob("*.draft*.fcpxml"))


def test_multicam_or_compound_resources_are_refused(projects_dir):
    text = (
        (projects_dir / OUTRO)
        .read_text()
        .replace(
            '<effect id="r6"',
            '<media id="r6" name="複合"><sequence format="r1" duration="0s"/></media>'
            '<effect id="r7"',
        )
        .replace('<title ref="r6"', '<title ref="r6"')
    )
    (projects_dir / "compound.fcpxml").write_text(text)
    with pytest.raises(FcpAssistError, match="複製できない"):
        outro.extract_tail(_root(projects_dir / "compound.fcpxml"))


def test_missing_resource_definition_is_refused(projects_dir):
    text = (projects_dir / OUTRO).read_text().replace('<effect id="r3"', '<effect id="rX"')
    (projects_dir / "broken.fcpxml").write_text(text)
    with pytest.raises(FcpAssistError, match="resources にありません"):
        outro.extract_tail(_root(projects_dir / "broken.fcpxml"))


# --- プランの検査と説明 ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        [],
        {},
        {"source": ""},
        {"source": 5},
        {"source": "a\x00b"},
        {"source": "x" * 2000},
        {"source": "a", "from_index": -1},
        {"source": "a", "from_index": True},
        {"source": "a", "from_index": 1.5},
        {"source": "a", "extra": 1},
        {"source": "a", "reason": "x" * 500},
    ],
)
def test_invalid_outro_entries_are_refused(value):
    with pytest.raises(FcpAssistError):
        plans.parse_plan({**BASE, "outro": value})


def test_outro_is_described_for_approval():
    parsed = plans.parse_plan(
        {**BASE, "outro": {"source": "past.fcpxmld", "from_index": 6, "reason": "いつもの締め"}}
    )
    text = "\n".join(plans.describe(parsed))
    assert "締め" in text and "past.fcpxmld" in text and "6 番目" in text and "いつもの締め" in text


def test_no_outro_is_still_valid():
    assert plans.parse_plan(BASE).outro is None


# --- レビュー指摘: from_index の数え方 / トランジション / 境界の丸め / 注意 ---------------------


def _with_transition(projects_dir: Path, where: str) -> Path:
    """spine に、トランジションを入れたコピー。where は、その前に入れる要素の目印。"""
    text = (
        (projects_dir / OUTRO)
        .read_text()
        .replace(
            where, f'<transition name="t" offset="5900/3000s" duration="100/3000s"/>{where}', 1
        )
    )
    out = projects_dir / "with_transition.fcpxml"
    out.write_text(text)
    return out


def test_from_index_counts_transitions_like_read_timeline(projects_dir):
    """read_timeline の index (トランジションも数える) で指定した位置から、複製する。"""
    from scissaihands.fcpxml import reader

    path = _with_transition(projects_dir, '<video ref="r3"')
    root = _root(path)
    listed = {
        i["kind"]: i["index"] for i in reader.read_timeline(root, "1.15")["projects"][0]["items"]
    }
    assert listed["video"] == 2  # トランジションが 1 の位置にあるので、背景は 2
    tail = outro.extract_tail(root, None, listed["video"])
    assert [i.tag for i in tail.items] == ["video", "gap"]  # 背景が欠けない
    assert [i.tag for i in outro.extract_tail(root).items] == ["video", "gap"]  # 自動でも同じ


def test_transition_inside_the_tail_is_refused_not_dropped(projects_dir):
    root = _root(_with_transition(projects_dir, "<gap "))
    with pytest.raises(FcpAssistError, match="トランジション"):
        outro.extract_tail(root, None, 1)


def test_index_pointing_at_a_transition_is_refused(projects_dir):
    root = _root(_with_transition(projects_dir, '<video ref="r3"'))
    with pytest.raises(FcpAssistError, match="トランジション"):
        outro.extract_tail(root, None, 1)


def _outro_25fps(projects_dir: Path) -> str:
    """25fps の締め。背景 3 フレーム + 空白 2 フレーム (30fps に直すと、境界が半端になる)。"""
    text = (projects_dir / OUTRO).read_text()
    text = text.replace('frameDuration="100/3000s"', 'frameDuration="1/25s"')
    text = text.replace(
        'offset="6000/3000s" name="オーガニック" start="3600s" duration="5400/3000s"',
        'offset="50/25s" name="オーガニック" start="3600s" duration="3/25s"',
    )
    text = text.replace(
        'offset="11400/3000s" start="3600s" duration="600/3000s"',
        'offset="53/25s" start="3600s" duration="2/25s"',
    )
    (projects_dir / "outro25.fcpxml").write_text(text)
    return "outro25.fcpxml"


def test_neighbouring_items_stay_contiguous_when_the_frame_rate_differs(projects_dir):
    source = _outro_25fps(projects_dir)
    root = _root(projects_dir / _build(projects_dir, {"outro": {"source": source}})["output"])
    video, gap = _spine(root)[1], _spine(root)[2]
    video_end = parse_time(video.get("offset")) + parse_time(video.get("duration"))
    assert video_end == parse_time(gap.get("offset"))  # 重なりも隙間もない
    fd = Fraction(100, 3000)
    for item in (video, gap):
        assert (
            parse_time(item.get("offset")) % fd == 0 and parse_time(item.get("duration")) % fd == 0
        )


def test_notes_warn_about_linked_media_and_frame_rate(projects_dir):
    notes = _build(projects_dir, PLAN_WITH_OUTRO, dry_run=True)["outro"]["notes"]
    assert any("ロゴ" in n and "元のファイル" in n for n in notes)
    assert not any("フレームレート" in n for n in notes)  # 同じ 30fps
    notes25 = _build(projects_dir, {"outro": {"source": _outro_25fps(projects_dir)}}, dry_run=True)[
        "outro"
    ]["notes"]
    assert any("フレームレート" in n for n in notes25)


def test_auto_detection_refuses_a_transition_inside_the_tail(projects_dir):
    """背景 → トランジション → 空白、のとき、空白だけを黙って選ばない。"""
    root = _root(_with_transition(projects_dir, "<gap "))
    with pytest.raises(FcpAssistError, match="トランジション"):
        outro.extract_tail(root)


def test_transition_at_the_junction_with_the_main_part_is_not_part_of_the_tail(projects_dir):
    root = _root(_with_transition(projects_dir, '<video ref="r3"'))
    assert [i.tag for i in outro.extract_tail(root).items] == ["video", "gap"]


def test_plan_build_refuses_the_inner_transition_and_writes_nothing(projects_dir):
    _with_transition(projects_dir, "<gap ")
    with pytest.raises(FcpAssistError, match="トランジション"):
        _build(projects_dir, {"outro": {"source": "with_transition.fcpxml"}})
    assert not list(projects_dir.glob("*.draft*.fcpxml"))
