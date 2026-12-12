"""過去のタイトルを複製して、文字と時間を差し替えたテロップを付ける。"""

from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET  # noqa: S405
from pathlib import Path

import pytest

from fcp_assist_mcp import server as srv
from fcp_assist_mcp import service
from fcp_assist_mcp.errors import FcpAssistError
from fcp_assist_mcp.fcpxml.timecode import parse_time
from fcp_assist_mcp.fcpxml.titles import split_trailing_emoji

TEMPLATES = ["sample_titles.fcpxml"]


def _v15(projects_dir: Path, name: str) -> str:
    """付ける先を、テンプレートと同じ版 (1.15) にしたコピー。"""
    text = (
        (projects_dir / name)
        .read_text()
        .replace('<fcpxml version="1.13">', '<fcpxml version="1.15">')
    )
    out = f"v15_{name}"
    (projects_dir / out).write_text(text)
    return out


def _root(path: Path) -> ET.Element:
    return ET.parse(path).getroot()  # noqa: S314 (テストの自作ファイル)


def _titles(path: Path) -> list[ET.Element]:
    return list(_root(path).iter("title"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _all_ids(root: ET.Element) -> list[str]:
    return [e.get("id") for e in root.iter() if e.get("id")]


def _run_texts(title: ET.Element) -> list[str]:
    return ["".join(r.itertext()) for r in title.find("text")]  # type: ignore[union-attr]


# --- 絵文字の分け方 --------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ナイス！🔥", ("ナイス！", "🔥")),
        ("OK 👍", ("OK", "👍")),
        ("全然ちげー 🙏", ("全然ちげー", "🙏")),
        ("ありがとう🙏🏻", ("ありがとう", "🙏🏻")),
        ("やった 👨‍👩‍👧", ("やった", "👨‍👩‍👧")),
        ("🔥🔥", ("🔥🔥", "")),  # 絵文字だけは分けない
        ("ただの文字", ("ただの文字", "")),
        ("!!", ("!!", "")),
        ("🔥 先頭だけ", ("🔥 先頭だけ", "")),
        ("", ("", "")),
    ],
)
def test_split_trailing_emoji(text, expected):
    assert split_trailing_emoji(text) == expected


# --- テンプレートの一覧 --------------------


def test_templates_are_listed_with_their_look_and_duplicates_are_merged(projects_dir):
    result = service.list_title_templates_file(TEMPLATES)
    assert result["count"] == 2  # 3 つのうち、見た目が同じ 2 つは 1 つにまとまる
    first, second = result["templates"]
    assert (first["index"], first["effect"], first["font"], first["font_size"]) == (
        0,
        "Basic Title",
        "Helvetica",
        "120",
    )
    assert first["color"] == "#E633E6" and first["bold"] is True
    assert first["duration_seconds"] == 2.0 and first["animated"] is True
    assert (second["index"], second["effect"], second["lane"]) == (1, "Lower Third", "2")
    assert first["sample_text"] == "Sample👍"


def test_listing_is_read_only_and_does_not_leak_absolute_paths(projects_dir):
    before = _sha(projects_dir / "sample_titles.fcpxml")
    result = service.list_title_templates_file(TEMPLATES)
    assert _sha(projects_dir / "sample_titles.fcpxml") == before
    assert str(projects_dir) not in str(result)


def test_file_without_titles_gives_an_actionable_error(projects_dir):
    with pytest.raises(FcpAssistError, match="テンプレート"):
        service.add_titles_file(
            "sample_basic.fcpxml",
            [{"time": "1", "text": "x"}],
            template_sources=["sample_basic.fcpxml"],
        )


# --- 付ける --------------------


def test_clone_replaces_text_and_time_but_keeps_the_look(projects_dir, dtd_validator):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    result = service.add_titles_file(
        target, [{"time": "3", "text": "ナイス！🔥", "template": 0}], TEMPLATES
    )
    out = projects_dir / result["output"]
    [title] = _titles(out)
    assert _run_texts(title) == ["ナイス！", "🔥"]
    # 時刻: 親クリップは素材の 11 秒から。タイムラインの 3 秒 = 親の中の 14 秒
    assert parse_time(title.get("offset")) == 14
    assert parse_time(title.get("duration")) == 2  # テンプレートの長さ
    assert title.get("lane") == "1"
    # 見た目はそのまま (位置・アニメーション・フォント・色)
    assert title.find("param").get("value") == "-100 200"
    assert title.find(".//keyframeAnimation") is not None
    style = title.find("text-style-def/text-style")
    assert (style.get("font"), style.get("fontSize"), style.get("fontColor")) == (
        "Helvetica",
        "120",
        "0.9 0.2 0.9 1",
    )
    assert title.get("name") == "ナイス！🔥 - Basic Title"  # FCP と同じ付け方 (文字 - 種類)
    dtd_validator(out, "1.15")


def test_effect_is_copied_once_and_ids_stay_unique(projects_dir, dtd_validator):
    target = _v15(projects_dir, "sample_30p.fcpxml")  # 付ける先には effect が無い
    result = service.add_titles_file(
        target,
        [
            {"time": "1", "text": "a", "template": 0},
            {"time": "5", "text": "b", "template": 0},  # 同じテンプレートをもう一度
            {"time": "8", "text": "c", "template": 1},
        ],
        TEMPLATES,
    )
    root = _root(projects_dir / result["output"])
    effects = root.find("resources").findall("effect")  # type: ignore[union-attr]
    assert sorted(e.get("name") for e in effects) == ["Basic Title", "Lower Third"]  # 重複なし
    ids = _all_ids(root)
    assert len(ids) == len(set(ids)), "ID が重なっている"
    refs = {t.get("ref") for t in root.iter("title")}
    assert refs <= {e.get("id") for e in effects}
    # text-style の参照が、実在する定義を指している
    defs = {d.get("id") for d in root.iter("text-style-def")}
    assert {s.get("ref") for s in root.iter("text-style") if s.get("ref")} <= defs
    dtd_validator(projects_dir / result["output"], "1.15")


def test_effect_is_reused_when_the_target_already_has_it(projects_dir):
    # テンプレートと同じファイルに付ける: effect は増えない
    result = service.add_titles_file(
        "sample_titles.fcpxml", [{"time": "5", "text": "again", "template": 0}]
    )
    root = _root(projects_dir / result["output"])
    assert len(root.find("resources").findall("effect")) == 2  # type: ignore[union-attr]
    assert len(list(root.iter("title"))) == 4
    ids = _all_ids(root)
    assert len(ids) == len(set(ids))


def test_text_without_emoji_drops_the_second_run_and_its_definition(projects_dir, dtd_validator):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    result = service.add_titles_file(target, [{"time": "3", "text": "いけー"}], TEMPLATES)
    out = projects_dir / result["output"]
    [title] = _titles(out)
    assert _run_texts(title) == ["いけー"]
    assert len(title.findall("text-style-def")) == 1  # 使われなくなった定義は外す
    dtd_validator(out, "1.15")


def test_single_run_template_keeps_the_whole_text_including_emoji(projects_dir):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    result = service.add_titles_file(
        target, [{"time": "3", "text": "ここ 🔥", "template": 1}], TEMPLATES
    )
    [title] = _titles(projects_dir / result["output"])
    assert _run_texts(title) == ["ここ 🔥"]


def test_multiline_text_is_kept(projects_dir):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    result = service.add_titles_file(target, [{"time": "3", "text": "1 行目\n2 行目"}], TEMPLATES)
    [title] = _titles(projects_dir / result["output"])
    assert "1 行目\n2 行目" in "".join(title.find("text").itertext())  # type: ignore[union-attr]
    assert title.get("name").startswith("1 行目 - ")


def test_special_characters_are_escaped_not_injected(projects_dir, dtd_validator):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    text = '<filter-video name="x"/> & "q"'
    result = service.add_titles_file(target, [{"time": "3", "text": text}], TEMPLATES)
    out = projects_dir / result["output"]
    root = _root(out)
    assert list(root.iter("filter-video")) == []
    assert text in "".join(next(iter(root.iter("title"))).find("text").itertext())  # type: ignore[union-attr]
    dtd_validator(out, "1.15")


# --- 時間・長さ・lane --------------------


def test_duration_can_be_overridden_and_is_cut_at_the_end_of_the_clip(projects_dir):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    result = service.add_titles_file(
        target,
        [
            {"time": "1", "text": "a", "duration": "1.5"},
            {"time": "9.5", "text": "b", "duration": "5"},  # クリップは 10 秒まで
        ],
        TEMPLATES,
    )
    a, b = sorted(
        _titles(projects_dir / result["output"]), key=lambda t: parse_time(t.get("offset"))
    )
    assert parse_time(a.get("duration")) == pytest.approx(1.5, abs=0.04)
    end = parse_time(b.get("offset")) + parse_time(b.get("duration"))
    assert end <= 21  # 親の中の時間でクリップの終わり (素材の 11 + 10 秒)


def test_overlapping_titles_get_different_lanes_and_distant_ones_share(projects_dir):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    result = service.add_titles_file(
        target,
        [
            {"time": "1", "text": "a"},
            {"time": "1.5", "text": "b"},  # a (1〜3 秒) と重なる
            {"time": "6", "text": "c"},  # 離れている
        ],
        TEMPLATES,
    )
    lanes = {t["text"]: t["lane"] for t in result["titles"]}
    assert lanes["a"] == 1 and lanes["b"] == 2 and lanes["c"] == 1


def test_existing_connected_clips_are_taken_into_account(projects_dir):
    # sample_connected の 1 つ目のクリップには、2〜4 秒に lane 1 の接続クリップがある
    text = (
        (projects_dir / "sample_connected.fcpxml")
        .read_text()
        .replace('<fcpxml version="1.13">', '<fcpxml version="1.15">')
    )
    (projects_dir / "conn15.fcpxml").write_text(text)
    result = service.add_titles_file(
        "conn15.fcpxml", [{"time": "3", "text": "x"}], template_sources=TEMPLATES
    )
    assert result["titles"][0]["lane"] == 2


def test_title_order_inside_the_parent_follows_the_dtd(projects_dir, dtd_validator):
    # sample_basic の 1 つ目のクリップにはマーカー、2 つ目には adjust-volume がある
    target = _v15(projects_dir, "sample_basic.fcpxml")
    result = service.add_titles_file(
        target, [{"time": "2", "text": "a"}, {"time": "15", "text": "b"}], TEMPLATES
    )
    out = projects_dir / result["output"]
    for clip in _root(out).iter("asset-clip"):
        tags = [c.tag for c in clip]
        if "title" in tags:
            last_title = max(i for i, t in enumerate(tags) if t == "title")
            for tag in ("marker", "filter-audio", "metadata"):
                if tag in tags:
                    assert tags.index(tag) > last_title, f"{tag} が title より前: {tags}"
            if "adjust-volume" in tags:
                assert tags.index("adjust-volume") < tags.index("title")
    dtd_validator(out, "1.15")


def test_title_on_a_slowed_clip_uses_the_retimed_local_time(projects_dir, dtd_validator):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    slow = service.apply_slowmo_file(target, [{"start": "3", "end": "5"}])
    # スロー後のタイムライン: 前 0〜3 秒、スロー 3〜7 秒、後 7〜12 秒。スローの中の 4 秒に付ける
    result = service.add_titles_file(slow["output"], [{"time": "4", "text": "slow"}], TEMPLATES)
    out = projects_dir / result["output"]
    clips = list(_root(out).iter("asset-clip"))
    parent = next(c for c in clips if c.find("title") is not None)
    assert parent.find("timeMap") is not None
    expected = parse_time(parent.get("start")) + (4 - parse_time(parent.get("offset")))
    assert parse_time(parent.find("title").get("offset")) == expected
    dtd_validator(out, "1.15")


def test_title_works_on_a_rough_cut_output(projects_dir, dtd_validator):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    cut = service.cut_by_candidates_file(
        target, [{"start": "2", "end": "4"}], pad_before_s=0, pad_after_s=0
    )
    result = service.add_titles_file(cut["output"], [{"time": "0.5", "text": "cut"}], TEMPLATES)
    dtd_validator(projects_dir / result["output"], "1.15")


# --- 拒否するもの --------------------


def test_newer_template_version_than_the_target_is_refused(projects_dir):
    # 付ける先 (sample_30p) は 1.13、テンプレートは 1.15
    with pytest.raises(FcpAssistError, match="版"):
        service.add_titles_file("sample_30p.fcpxml", [{"time": "3", "text": "x"}], TEMPLATES)


@pytest.mark.parametrize(
    ("item", "match"),
    [
        ({"time": "3", "text": ""}, "空"),
        ({"time": "3", "text": "   "}, "空"),
        ({"time": "3", "text": "x" * 101}, "長すぎ"),
        ({"time": "3", "text": "a\x00b"}, "制御文字"),
        ({"time": "3", "text": "a\x08b"}, "制御文字"),
        ({"time": "3", "text": "a\ud800b"}, "制御文字"),
        ({"time": "-1", "text": "x"}, "負"),
        ({"time": "99", "text": "x"}, "範囲外"),
        ({"time": "3", "text": "x", "template": 9}, "テンプレート"),
        ({"time": "3", "text": "x", "template": -1}, "テンプレート"),
        ({"time": "3", "text": "x", "duration": "0.01"}, "長さ"),
        ({"time": "3", "text": "x", "duration": "99"}, "長さ"),
        ({"time": "3"}, "text"),
        ({"text": "x"}, "time"),
    ],
)
def test_bad_inputs_are_refused_and_nothing_is_written(projects_dir, item, match):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    names = sorted(p.name for p in projects_dir.iterdir())
    with pytest.raises(FcpAssistError, match=match):
        service.add_titles_file(target, [item], TEMPLATES)
    assert sorted(p.name for p in projects_dir.iterdir()) == names


def test_title_on_a_gap_is_refused(projects_dir):
    target = _v15(projects_dir, "sample_basic.fcpxml")
    with pytest.raises(FcpAssistError, match="gap"):
        service.add_titles_file(target, [{"time": "31", "text": "x"}], TEMPLATES)


def test_too_many_and_malformed_requests_are_refused(projects_dir):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    with pytest.raises(FcpAssistError, match="多すぎ"):
        service.add_titles_file(target, [{"time": "3", "text": "x"}] * 101, TEMPLATES)
    with pytest.raises(FcpAssistError, match="形式が不正"):
        service.add_titles_file(target, ["x"], TEMPLATES)  # type: ignore[list-item]
    with pytest.raises(FcpAssistError, match="titles"):
        service.add_titles_file(target, [], TEMPLATES)


def test_all_or_nothing_when_one_title_is_invalid(projects_dir):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    names = sorted(p.name for p in projects_dir.iterdir())
    with pytest.raises(FcpAssistError, match="2 件目"):
        service.add_titles_file(
            target, [{"time": "3", "text": "ok"}, {"time": "99", "text": "ng"}], TEMPLATES
        )
    assert sorted(p.name for p in projects_dir.iterdir()) == names


def test_original_and_template_files_are_never_modified_and_outputs_never_overwritten(projects_dir):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    before = (_sha(projects_dir / target), _sha(projects_dir / "sample_titles.fcpxml"))
    a = service.add_titles_file(target, [{"time": "3", "text": "x"}], TEMPLATES)
    first = _sha(projects_dir / a["output"])
    b = service.add_titles_file(target, [{"time": "5", "text": "y"}], TEMPLATES)
    assert a["output"] != b["output"]
    assert _sha(projects_dir / a["output"]) == first
    assert (_sha(projects_dir / target), _sha(projects_dir / "sample_titles.fcpxml")) == before


def test_template_outside_the_allowed_folder_is_refused(projects_dir, tmp_path):
    outside = tmp_path / "outside.fcpxml"
    outside.write_text((projects_dir / "sample_titles.fcpxml").read_text())
    target = _v15(projects_dir, "sample_30p.fcpxml")
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.add_titles_file(target, [{"time": "3", "text": "x"}], [str(outside)])
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.list_title_templates_file(["../outside.fcpxml"])


# --- MCP ツール --------------------


def test_tools_are_registered_with_safe_annotations():
    import asyncio

    tools = {t.name: t for t in asyncio.run(srv.server.list_tools())}
    assert tools["fcp_list_title_templates"].annotations.read_only_hint is True
    add = tools["fcp_add_titles"]
    assert add.annotations.destructive_hint is False and add.annotations.open_world_hint is False


def test_tools_end_to_end(projects_dir):
    listed = srv.fcp_list_title_templates(TEMPLATES)
    assert listed["count"] == 2
    target = _v15(projects_dir, "sample_30p.fcpxml")
    result = srv.fcp_add_titles(
        target,
        [srv.TitleInput(time="3", text="ナイス！🔥", template=0, duration=None)],
        TEMPLATES,
        None,
    )
    assert result["added"] == 1
    assert str(projects_dir) not in str(result)


# --- レビュー指摘への対応 --------------------


def _first_title_block(text: str) -> str:
    start = text.index('<title ref="r3" lane="1" offset="39000/3000s"')
    return text[start : text.index("</title>", start) + len("</title>")]


def _add_variant(projects_dir: Path, name: str, modify) -> str:
    """1 つ目のタイトルを複製・変更したものを、同じクリップに足したテンプレート元を作る。"""
    text = (projects_dir / "sample_titles.fcpxml").read_text()
    block = _first_title_block(text)
    variant = block.replace('offset="39000/3000s"', 'offset="45000/3000s"')
    for old, new in (("ts1", "ts21"), ("ts2", "ts22")):  # id は付け替わるので、別の id にしておく
        variant = variant.replace(f'"{old}"', f'"{new}"')
    variant = modify(variant)
    assert variant != block.replace('offset="39000/3000s"', 'offset="45000/3000s"'), (
        "変更が適用されていない"
    )
    out = f"{name}.fcpxml"
    (projects_dir / out).write_text(text.replace("</asset-clip>", variant + "\n</asset-clip>", 1))
    return out


@pytest.mark.parametrize(
    ("name", "modify"),
    [
        ("bold", lambda v: v.replace('bold="1"', 'bold="0"')),  # 太字だけ違う (指摘の再現)
        (
            "stroke",
            lambda v: v.replace('bold="1"', 'bold="1" strokeColor="1 1 1 1" strokeWidth="4"'),
        ),
        (
            "keyframe",
            lambda v: v.replace('<keyframe time="1s" value="1"', '<keyframe time="2s" value="1"'),
        ),
        ("position", lambda v: v.replace('value="-100 200"', 'value="-100 201"')),
        (
            "extra_param",
            lambda v: v.replace("<text>", '<param name="Rotation" key="9/9" value="45"/><text>', 1),
        ),
        ("face", lambda v: v.replace('alignment="center"', 'fontFace="Bold" alignment="center"')),
        ("size", lambda v: v.replace('fontSize="120"', 'fontSize="121"')),
        ("one_run", lambda v: v.replace('<text-style ref="ts22">👍</text-style>', "")),
    ],
)
def test_titles_that_differ_in_look_are_kept_as_separate_templates(projects_dir, name, modify):
    source = _add_variant(projects_dir, name, modify)
    assert service.list_title_templates_file([source])["count"] == 3  # 2 つ + この違い


@pytest.mark.parametrize(
    ("name", "modify"),
    [
        ("text", lambda v: v.replace(">Sample<", ">Different words<").replace("👍", "🔥")),
        ("duration", lambda v: v.replace('duration="6000/3000s"', 'duration="3000/3000s"')),
        ("lane", lambda v: v.replace('lane="1"', 'lane="3"', 1)),
        (
            "name",
            lambda v: v.replace('name="Sample - Basic Title"', 'name="Other name - Basic Title"'),
        ),
    ],
)
def test_titles_that_differ_only_in_text_length_or_place_are_one_template(
    projects_dir, name, modify
):
    source = _add_variant(projects_dir, name, modify)
    assert service.list_title_templates_file([source])["count"] == 2


def _with_filter(projects_dir: Path) -> str:
    """1 つ目のタイトルに、別の effect (r99) を参照するフィルターを付けたテンプレート元。"""
    text = (projects_dir / "sample_titles.fcpxml").read_text()
    text = text.replace(
        '<effect id="r4"',
        '<effect id="r99" name="Blur" uid=".../Filters.localized/Blur.moti"/>\n<effect id="r4"',
        1,
    )
    text = text.replace("</title>", '<filter-video ref="r99" name="Blur"/>\n</title>', 1)
    (projects_dir / "with_filter.fcpxml").write_text(text)
    return "with_filter.fcpxml"


def _effects(root: ET.Element) -> dict[str, str]:
    return {e.get("id"): e.get("name") for e in root.find("resources").findall("effect")}  # type: ignore[union-attr]


def test_effect_used_inside_the_title_is_copied_and_the_reference_is_remapped(
    projects_dir, dtd_validator
):
    source = _with_filter(projects_dir)
    target = _v15(projects_dir, "sample_30p.fcpxml")
    result = service.add_titles_file(target, [{"time": "3", "text": "x"}], [source])
    out = projects_dir / result["output"]
    root = _root(out)
    effects = _effects(root)
    refs = [f.get("ref") for f in root.iter("filter-video")]
    assert len(refs) == 1
    assert effects[refs[0]] == "Blur"  # フィルターの参照先が、出力に存在して、Blur である
    dtd_validator(out, "1.15")


def test_remapped_reference_never_points_to_a_clashing_resource(projects_dir, dtd_validator):
    source = _with_filter(projects_dir)
    target = _v15(projects_dir, "sample_30p.fcpxml")
    text = (
        (projects_dir / target)
        .read_text()
        .replace(
            '<asset id="r2"',
            '<effect id="r99" name="Other" uid=".../Other.moti"/>\n<asset id="r2"',
            1,
        )
    )
    (projects_dir / "clash.fcpxml").write_text(text)
    result = service.add_titles_file("clash.fcpxml", [{"time": "3", "text": "x"}], [source])
    root = _root(projects_dir / result["output"])
    effects = _effects(root)
    (ref,) = [f.get("ref") for f in root.iter("filter-video")]
    assert effects[ref] == "Blur"  # 付ける先にあった別のもの (Other) を指していない
    assert effects["r99"] == "Other"  # 付ける先の元のものは、そのまま
    ids = _all_ids(root)
    assert len(ids) == len(set(ids))
    dtd_validator(projects_dir / result["output"], "1.15")


def test_effect_already_in_the_target_is_reused_by_uid_even_with_another_id(projects_dir):
    source = _with_filter(projects_dir)
    target = _v15(projects_dir, "sample_30p.fcpxml")
    text = (
        (projects_dir / target)
        .read_text()
        .replace(
            '<asset id="r2"',
            '<effect id="r7" name="Blur" uid=".../Filters.localized/Blur.moti"/>\n<asset id="r2"',
            1,
        )
    )
    (projects_dir / "has_blur.fcpxml").write_text(text)
    result = service.add_titles_file("has_blur.fcpxml", [{"time": "3", "text": "x"}], [source])
    root = _root(projects_dir / result["output"])
    assert [f.get("ref") for f in root.iter("filter-video")] == ["r7"]
    assert sorted(_effects(root).values()).count("Blur") == 1  # 重複してコピーしない


def test_the_same_template_twice_copies_the_filter_effect_once(projects_dir):
    source = _with_filter(projects_dir)
    target = _v15(projects_dir, "sample_30p.fcpxml")
    result = service.add_titles_file(
        target, [{"time": "1", "text": "a"}, {"time": "6", "text": "b"}], [source]
    )
    root = _root(projects_dir / result["output"])
    assert sorted(_effects(root).values()).count("Blur") == 1
    assert len([f for f in root.iter("filter-video")]) == 2


def test_reference_to_an_asset_or_format_inside_the_title_is_refused(projects_dir):
    text = (projects_dir / "sample_titles.fcpxml").read_text()
    text = text.replace(
        "</title>",
        '<asset-clip ref="r2" lane="1" offset="0s" duration="1s" name="inner"/>\n</title>',
        1,
    )
    (projects_dir / "with_asset.fcpxml").write_text(text)
    target = _v15(projects_dir, "sample_30p.fcpxml")
    names = sorted(p.name for p in projects_dir.iterdir())
    with pytest.raises(FcpAssistError, match="asset"):
        service.add_titles_file(target, [{"time": "3", "text": "x"}], ["with_asset.fcpxml"])
    assert sorted(p.name for p in projects_dir.iterdir()) == names  # 何も書かれていない


def test_template_without_a_duration_needs_one_to_be_given(projects_dir):
    text = (projects_dir / "sample_titles.fcpxml").read_text()
    block = _first_title_block(text)
    (projects_dir / "no_duration.fcpxml").write_text(
        text.replace(block, block.replace(' duration="6000/3000s"', "", 1))
    )
    target = _v15(projects_dir, "sample_30p.fcpxml")
    with pytest.raises(FcpAssistError, match="duration を指定"):
        service.add_titles_file(target, [{"time": "3", "text": "x"}], ["no_duration.fcpxml"])
    result = service.add_titles_file(
        target, [{"time": "3", "text": "x", "duration": "2"}], ["no_duration.fcpxml"]
    )
    assert result["added"] == 1


def test_listing_reports_when_it_is_cut_short(projects_dir, monkeypatch):
    monkeypatch.setattr(service, "MAX_TEMPLATES_LISTED", 1)
    result = service.list_title_templates_file(TEMPLATES)
    assert result["count"] == 2 and len(result["templates"]) == 1 and result["truncated"] is True
    monkeypatch.setattr(service, "MAX_TEMPLATES_LISTED", 100)
    assert service.list_title_templates_file(TEMPLATES)["truncated"] is False
    # 一覧に出ない index も、指定すれば使える
    monkeypatch.setattr(service, "MAX_TEMPLATES_LISTED", 1)
    target = _v15(projects_dir, "sample_30p.fcpxml")
    assert (
        service.add_titles_file(target, [{"time": "3", "text": "x", "template": 1}], TEMPLATES)[
            "added"
        ]
        == 1
    )


def test_clone_name_has_no_dangling_separator_when_the_template_name_has_no_effect_part(
    projects_dir,
):
    text = (projects_dir / "sample_titles.fcpxml").read_text()
    (projects_dir / "plain_name.fcpxml").write_text(text.replace("Sample - Basic Title", "Sample"))
    target = _v15(projects_dir, "sample_30p.fcpxml")
    result = service.add_titles_file(
        target, [{"time": "3", "text": "ナイス"}], ["plain_name.fcpxml"]
    )
    [title] = _titles(projects_dir / result["output"])
    assert title.get("name") == "ナイス"


# --- 再レビューでの指摘への対応 --------------------


def _with_filter_effect(projects_dir: Path, name: str, effect_id: str, uid: str) -> str:
    """1 つ目のタイトルに、effect_id を参照するフィルターを付けたテンプレート元。"""
    text = (projects_dir / "sample_titles.fcpxml").read_text()
    text = text.replace(
        '<effect id="r4"', f'<effect id="{effect_id}" name="F" uid="{uid}"/>\n<effect id="r4"', 1
    )
    text = text.replace("</title>", f'<filter-video ref="{effect_id}" name="x"/>\n</title>', 1)
    (projects_dir / f"{name}.fcpxml").write_text(text)
    return f"{name}.fcpxml"


def test_filters_with_the_same_id_but_different_effects_are_different_templates(projects_dir):
    """別々のファイルで、同じ id (r99) が別の effect を指していても、見た目が違うものは消えない。"""
    a = _with_filter_effect(projects_dir, "fa", "r99", ".../Filters.localized/Blur.moti")
    b = _with_filter_effect(projects_dir, "fb", "r99", ".../Filters.localized/Other.moti")
    # フィルターが Blur / Other / Lower Third / フィルターなし
    assert service.list_title_templates_file([a, b])["count"] == 4


def test_the_same_filter_effect_under_different_ids_is_still_one_template(projects_dir):
    a = _with_filter_effect(projects_dir, "fa", "r99", ".../Filters.localized/Blur.moti")
    c = _with_filter_effect(projects_dir, "fc", "r7", ".../Filters.localized/Blur.moti")
    assert (
        service.list_title_templates_file([a, c])["count"] == 3
    )  # 同じ effect なら、1 つにまとまる


def _connected_variant(projects_dir: Path, name: str, old: str, new: str) -> str:
    text = (
        (projects_dir / "sample_connected.fcpxml")
        .read_text()
        .replace('<fcpxml version="1.13">', '<fcpxml version="1.15">')
    )
    assert old in text
    (projects_dir / f"{name}.fcpxml").write_text(text.replace(old, new, 1))
    return f"{name}.fcpxml"


_OVERLAY = 'lane="1" offset="48/24s" name="overlay" start="0s" duration="48/24s"'


def test_existing_connected_clip_with_an_omitted_duration_still_blocks_its_lane(projects_dir):
    """duration を省略した asset-clip は、素材の長さが既定値 (0 秒ではない)。"""
    target = _connected_variant(
        projects_dir, "omitted", _OVERLAY, 'lane="1" offset="48/24s" name="overlay" start="0s"'
    )
    result = service.add_titles_file(target, [{"time": "3", "text": "x"}], TEMPLATES)
    assert result["titles"][0]["lane"] == 2


def test_connected_item_with_an_unknown_length_is_treated_as_always_busy(projects_dir):
    """長さが分からない接続クリップがあっても、落ちずに、重ならない lane を選ぶ。"""
    target = _connected_variant(
        projects_dir,
        "unknown",
        '<asset-clip ref="r2" lane="1" offset="48/24s" name="overlay" start="0s" duration="48/24s"',
        '<title ref="r3" lane="1" offset="48/24s" name="unknown length"',
    )
    # 閉じタグも合わせる (asset-clip → title)
    text = (projects_dir / target).read_text()
    first = text.index('<title ref="r3" lane="1" offset="48/24s" name="unknown length"')
    close = text.index("</asset-clip>", first)
    (projects_dir / target).write_text(
        text[:close] + "</title>" + text[close + len("</asset-clip>") :]
    )
    result = service.add_titles_file(target, [{"time": "8", "text": "x"}], TEMPLATES)
    assert result["titles"][0]["lane"] >= 2


def test_connected_item_on_a_non_positive_lane_does_not_block_lane_one(projects_dir):
    target = _connected_variant(
        projects_dir, "negative", _OVERLAY, _OVERLAY.replace('lane="1"', 'lane="-1"')
    )
    result = service.add_titles_file(target, [{"time": "3", "text": "x"}], TEMPLATES)
    assert result["titles"][0]["lane"] == 1


# --- lane: 別の親に接続されたクリップも、タイムライン全体の時間で見る --------------------


def _long_overlay(projects_dir: Path, name: str, duration: str) -> str:
    """1 つ目のクリップ (0〜10 秒) に付いた overlay (2 秒から) を、指定の長さにする。"""
    return _connected_variant(
        projects_dir,
        name,
        _OVERLAY,
        f'lane="1" offset="48/24s" name="overlay" start="0s" duration="{duration}"',
    )


def test_connected_clip_of_another_parent_that_runs_into_this_clip_blocks_its_lane(projects_dir):
    """overlay は 1 つ目のクリップに付いているが、2〜17 秒まで伸びて、2 つ目 (10〜20 秒) に入る。"""
    target = _long_overlay(projects_dir, "long", "360/24s")
    result = service.add_titles_file(target, [{"time": "11", "text": "x"}], TEMPLATES)
    assert result["titles"][0]["lane"] == 2


def test_connected_clip_of_another_parent_that_ends_before_does_not_block(projects_dir):
    target = _long_overlay(projects_dir, "short", "192/24s")  # 2〜10 秒 (2 つ目の手前で終わる)
    result = service.add_titles_file(target, [{"time": "11", "text": "x"}], TEMPLATES)
    assert result["titles"][0]["lane"] == 1


def test_connected_clip_starting_before_its_parent_blocks_the_previous_clip(projects_dir):
    """2 つ目のクリップに付いた接続クリップが、親より前 (8〜11 秒) から始まることがある。"""
    text = (
        (projects_dir / "sample_connected.fcpxml")
        .read_text()
        .replace('<fcpxml version="1.13">', '<fcpxml version="1.15">')
    )
    second = 'name="second" start="240/24s" duration="240/24s" format="r1" tcFormat="NDF"/>'
    assert second in text
    text = text.replace(
        second,
        second[:-2] + '>\n<asset-clip ref="r2" lane="1" offset="192/24s" name="early" start="0s" '
        'duration="72/24s" format="r1" tcFormat="NDF"/>\n</asset-clip>',
        1,
    )
    (projects_dir / "early.fcpxml").write_text(text)
    # 親 (second) の start は 10 秒。offset 8 秒 = タイムラインの 8 秒 (10 + (8 - 10))。
    # 9 秒は 1 つ目のクリップの上
    result = service.add_titles_file("early.fcpxml", [{"time": "9", "text": "x"}], TEMPLATES)
    assert result["titles"][0]["lane"] == 2


def test_titles_added_in_the_same_call_across_parents_do_not_overlap_each_other(projects_dir):
    target = _v15(
        projects_dir, "sample_basic.fcpxml"
    )  # 1 つ目は 0〜10.01 秒、2 つ目は 10.01〜30.03 秒
    result = service.add_titles_file(
        target,
        [{"time": "9", "text": "a", "duration": "1.5"}, {"time": "10.5", "text": "b"}],
        TEMPLATES,
    )
    lanes = [t["lane"] for t in result["titles"]]  # a は 1 つ目のクリップの終わりで切られる
    assert lanes == [1, 1]  # 重ならないので、同じ lane でよい


def test_existing_titles_on_a_slowed_parent_are_mapped_to_timeline_time(projects_dir):
    target = _v15(projects_dir, "sample_30p.fcpxml")
    slow = service.apply_slowmo_file(target, [{"start": "3", "end": "5"}])
    first = service.add_titles_file(slow["output"], [{"time": "4", "text": "a"}], TEMPLATES)
    # スローの中 (3〜7 秒) の 4 秒に付けたタイトル (2 秒間) と重なる 5 秒は、別の lane になる
    second = service.add_titles_file(first["output"], [{"time": "5", "text": "b"}], TEMPLATES)
    assert first["titles"][0]["lane"] == 1 and second["titles"][0]["lane"] == 2
    # 離れた時刻 (6.9 秒より後) なら、同じ lane でよい
    third = service.add_titles_file(first["output"], [{"time": "6.5", "text": "c"}], TEMPLATES)
    assert third["titles"][0]["lane"] == 1


def test_unknown_length_item_blocks_only_from_its_start(projects_dir):
    target = _connected_variant(
        projects_dir,
        "unknown2",
        '<asset-clip ref="r2" lane="1" offset="48/24s" name="overlay" start="0s" duration="48/24s"',
        '<title ref="r3" lane="1" offset="48/24s" name="unknown length"',
    )
    text = (projects_dir / target).read_text()
    first = text.index('<title ref="r3" lane="1" offset="48/24s" name="unknown length"')
    close = text.index("</asset-clip>", first)
    tail = text[close + len("</asset-clip>") :]
    (projects_dir / target).write_text(text[:close] + "</title>" + tail)
    before = service.add_titles_file(
        target, [{"time": "0.5", "text": "x", "duration": "1"}], TEMPLATES
    )
    after = service.add_titles_file(target, [{"time": "8", "text": "x"}], TEMPLATES)
    assert before["titles"][0]["lane"] == 1  # 始まる前 (0.5〜1.5 秒) は、塞がっていない
    assert after["titles"][0]["lane"] >= 2
