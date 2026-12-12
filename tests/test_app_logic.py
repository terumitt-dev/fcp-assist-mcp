"""画面アプリの判断 (ドロップの仕分け、作業フォルダ)。Qt は使わない。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from scissaihands import security
from scissaihands.app import logic

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _clean_grants():
    security.revoke_all_grants()
    yield
    security.revoke_all_grants()


@pytest.fixture
def files(tmp_path):
    folder = tmp_path / "user"
    folder.mkdir()
    shutil.copy(FIXTURES / "sample_basic.fcpxml", folder / "past.fcpxml")
    bundle = folder / "p.fcpxmld"
    bundle.mkdir()
    shutil.copy(FIXTURES / "sample_basic.fcpxml", bundle / "Info.fcpxml")
    (folder / "game.mov").write_bytes(b"x")
    (folder / "memo.txt").write_text("x")
    (folder / "dir").mkdir()
    return folder


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("past.fcpxml", logic.KIND_FCPXML),
        ("p.fcpxmld", logic.KIND_FCPXML),
        ("game.mov", logic.KIND_VIDEO),
        ("memo.txt", logic.KIND_UNSUPPORTED),
        ("dir", logic.KIND_UNSUPPORTED),
    ],
)
def test_classify(files, name, kind):
    assert logic.classify(files / name).kind == kind


def test_uppercase_extensions_are_recognised(tmp_path):
    (tmp_path / "A.MOV").write_bytes(b"x")
    (tmp_path / "B.FCPXML").write_text("x")
    assert logic.classify(tmp_path / "A.MOV").kind == logic.KIND_VIDEO
    assert logic.classify(tmp_path / "B.FCPXML").kind == logic.KIND_FCPXML


def test_past_zone_accepts_only_fcpxml_and_grants_them(files, projects_dir):
    items = logic.accept(
        [files / "past.fcpxml", files / "game.mov", files / "memo.txt"], logic.PAST
    )
    assert [i.accepted for i in items] == [True, False, False]
    assert "FCPXML" in items[1].reason
    assert security.resolve_inside(str(files / "past.fcpxml"), projects_dir)
    with pytest.raises(Exception, match="許可フォルダ"):
        security.resolve_inside(
            str(files / "game.mov"), projects_dir
        )  # 受け付けなかったものは開かない


def test_source_zone_accepts_only_video(files, projects_dir):
    items = logic.accept([files / "game.mov", files / "past.fcpxml"], logic.SOURCE)
    assert [i.accepted for i in items] == [True, False]
    got, _ = security.resolve_media_file(str(files / "game.mov"), security.media_roots())
    assert got == (files / "game.mov").resolve()


def test_missing_file_is_refused_with_a_reason(files, projects_dir):
    gone = files / "gone.mov"
    item = logic.accept([gone], logic.SOURCE)[0]
    assert not item.accepted and item.reason


def test_workspace_uses_the_environment_variable(tmp_path, monkeypatch):
    target = tmp_path / "ws"
    monkeypatch.setenv(security.ENV_VAR, str(target))
    assert logic.prepare_workspace() == target.resolve()
    assert target.is_dir() and (target.stat().st_mode & 0o777) == 0o700


def test_workspace_defaults_to_the_home_folder(tmp_path, monkeypatch):
    monkeypatch.delenv(security.ENV_VAR, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    folder = logic.prepare_workspace()
    assert folder == (tmp_path / logic.WORKSPACE_NAME).resolve()
    assert os.environ[security.ENV_VAR] == str(folder)
