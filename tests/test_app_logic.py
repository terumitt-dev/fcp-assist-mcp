"""画面アプリの判断 (ドロップの仕分け、作業フォルダ)。Qt は使わない。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from scissaihands import security
from scissaihands.app import logic
from scissaihands.errors import FcpAssistError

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


# --- 保存先 -------------------------------------------------------------------------------


@pytest.fixture
def no_env(monkeypatch):
    monkeypatch.delenv(security.ENV_VAR, raising=False)


def test_apply_workspace_creates_the_chosen_folder_privately(tmp_path, no_env):
    target = tmp_path / "ws" / "inner"
    assert logic.apply_workspace(target) == target.resolve()
    assert (target.stat().st_mode & 0o777) == 0o700
    assert os.environ[security.ENV_VAR] == str(target.resolve())


def test_existing_folder_permissions_are_left_alone(tmp_path, no_env):
    target = tmp_path / "mine"
    target.mkdir(mode=0o755)
    logic.apply_workspace(target)
    assert (target.stat().st_mode & 0o777) == 0o755


@pytest.mark.parametrize("where", ["/", "~"])
def test_root_and_home_cannot_be_the_workspace(where, no_env):
    with pytest.raises(FcpAssistError, match="保存先にできません"):
        logic.apply_workspace(Path(where).expanduser())
    assert security.ENV_VAR not in os.environ


def test_a_file_cannot_be_the_workspace(tmp_path, no_env):
    f = tmp_path / "a.txt"
    f.write_text("x")
    with pytest.raises(FcpAssistError):
        logic.apply_workspace(f)


def test_unwritable_folder_is_refused(tmp_path, no_env):
    target = tmp_path / "ro"
    target.mkdir()
    target.chmod(0o500)
    try:
        if os.access(target, os.W_OK):  # root で実行している場合など
            pytest.skip("書き込めない状態を作れません")
        with pytest.raises(FcpAssistError, match="書き込めません"):
            logic.apply_workspace(target)
    finally:
        target.chmod(0o700)


def test_environment_variable_wins_over_the_saved_folder(tmp_path, monkeypatch):
    env_dir, saved = tmp_path / "env", tmp_path / "saved"
    monkeypatch.setenv(security.ENV_VAR, str(env_dir))
    assert logic.resolve_workspace(str(saved)) == env_dir.resolve()
    assert not saved.exists()


def test_saved_folder_is_used_when_there_is_no_environment_variable(tmp_path, no_env):
    saved = tmp_path / "saved"
    assert logic.resolve_workspace(str(saved)) == saved.resolve()


def test_nothing_is_created_when_nothing_is_chosen(tmp_path, no_env, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert logic.resolve_workspace(None) is None
    assert list(tmp_path.iterdir()) == []  # 黙って既定のフォルダを作らない


def test_unusable_saved_folder_falls_back_to_asking(no_env):
    assert logic.resolve_workspace("/") is None


# --- シンボリックリンク ---------------------------------------------------------------------


def test_symlink_is_judged_by_its_target_not_its_name(tmp_path):
    (tmp_path / "real.txt").write_text("x")
    (tmp_path / "real.mov").write_bytes(b"x")
    fake_video = tmp_path / "fake.mov"
    fake_video.symlink_to(tmp_path / "real.txt")
    real_video = tmp_path / "alias.txt"
    real_video.symlink_to(tmp_path / "real.mov")
    assert logic.classify(fake_video).kind == logic.KIND_UNSUPPORTED  # 名前が .mov でも中身は txt
    assert logic.classify(real_video).kind == logic.KIND_VIDEO
    assert logic.classify(real_video).path == real_video  # 表示は、ドロップされた名前のまま


def test_symlink_named_as_a_package_to_a_plain_folder_is_refused(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    link = tmp_path / "x.fcpxmld"
    link.symlink_to(folder)
    assert logic.classify(link).kind == logic.KIND_UNSUPPORTED


def test_broken_symlink_is_reported(tmp_path):
    link = tmp_path / "gone.mov"
    link.symlink_to(tmp_path / "nowhere.mov")
    item = logic.classify(link)
    assert item.kind == logic.KIND_UNSUPPORTED and item.reason


def test_a_symlink_to_a_package_is_accepted_and_the_target_is_granted(tmp_path, projects_dir):
    bundle = tmp_path / "p.fcpxmld"
    bundle.mkdir()
    shutil.copy(FIXTURES / "sample_basic.fcpxml", bundle / "Info.fcpxml")
    link = tmp_path / "alias"  # 名前は何でも、指している実体で判定する
    link.symlink_to(bundle)
    assert logic.classify(link).kind == logic.KIND_FCPXML
    assert logic.accept([link], logic.PAST)[0].accepted
    assert security.resolve_inside(str(bundle), projects_dir)  # 許可は実体に付く
