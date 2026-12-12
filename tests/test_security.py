import os

import pytest

from scissaihands.errors import FcpAssistError
from scissaihands.security import (
    allowed_root,
    resolve_fcpxml_file,
    resolve_inside,
    unique_output_path,
    write_new_file,
)


def test_env_not_set_is_refused(monkeypatch):
    monkeypatch.delenv("FCP_PROJECTS_DIR", raising=False)
    with pytest.raises(FcpAssistError, match="FCP_PROJECTS_DIR"):
        allowed_root()


def test_env_pointing_to_missing_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("FCP_PROJECTS_DIR", str(tmp_path / "nope"))
    with pytest.raises(FcpAssistError):
        allowed_root()


def test_relative_and_absolute_inside_are_ok(projects_dir):
    root = allowed_root()
    assert resolve_inside("sample_basic.fcpxml", root) == projects_dir / "sample_basic.fcpxml"
    assert resolve_inside(str(projects_dir / "sample_basic.fcpxml"), root).exists()


def test_parent_traversal_is_refused(projects_dir):
    outside = projects_dir.parent / "secret.txt"
    outside.write_text("x")
    with pytest.raises(FcpAssistError):
        resolve_inside("../secret.txt", allowed_root())


def test_absolute_outside_is_refused(projects_dir, tmp_path):
    outside = tmp_path / "secret.fcpxml"
    outside.write_text("x")
    with pytest.raises(FcpAssistError):
        resolve_inside(str(outside), allowed_root())


def test_outside_and_missing_give_same_error_message(projects_dir, tmp_path):
    """外側のファイルの存在を、エラーの違いから推測できないようにする。"""
    existing_outside = tmp_path / "exists.fcpxml"
    existing_outside.write_text("x")
    with pytest.raises(FcpAssistError) as a:
        resolve_inside(str(existing_outside), allowed_root())
    with pytest.raises(FcpAssistError) as b:
        resolve_inside(str(tmp_path / "missing.fcpxml"), allowed_root())
    assert str(a.value) == str(b.value)


def test_symlink_escaping_root_is_refused(projects_dir, tmp_path):
    target = tmp_path / "outside.fcpxml"
    target.write_text("x")
    (projects_dir / "link.fcpxml").symlink_to(target)
    with pytest.raises(FcpAssistError):
        resolve_inside("link.fcpxml", allowed_root())


def test_symlinked_dir_escaping_root_is_refused(projects_dir, tmp_path):
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "a.fcpxml").write_text("x")
    (projects_dir / "dirlink").symlink_to(outside_dir)
    with pytest.raises(FcpAssistError):
        resolve_inside("dirlink/a.fcpxml", allowed_root())


@pytest.mark.parametrize("bad", ["", "   ", "a\x00b.fcpxml"])
def test_empty_and_null_byte_paths(projects_dir, bad):
    with pytest.raises(FcpAssistError):
        resolve_inside(bad, allowed_root())


def test_bundle_inner_symlink_escape_is_refused(projects_dir, tmp_path):
    outside = tmp_path / "evil.fcpxml"
    outside.write_text("x")
    bundle = projects_dir / "Evil.fcpxmld"
    bundle.mkdir()
    (bundle / "Info.fcpxml").symlink_to(outside)
    with pytest.raises(FcpAssistError):
        resolve_fcpxml_file("Evil.fcpxmld", allowed_root())


def test_plain_directory_is_not_accepted(projects_dir):
    (projects_dir / "somedir").mkdir()
    with pytest.raises(FcpAssistError):
        resolve_fcpxml_file("somedir", allowed_root())


def test_oversized_file_is_refused(projects_dir, monkeypatch):
    monkeypatch.setattr("scissaihands.security.MAX_XML_BYTES", 10)
    with pytest.raises(FcpAssistError, match="大きすぎ"):
        resolve_fcpxml_file("sample_basic.fcpxml", allowed_root())


def test_write_new_file_never_overwrites(tmp_path):
    dest = tmp_path / "out.fcpxml"
    write_new_file(dest, b"first")
    with pytest.raises(FileExistsError):
        write_new_file(dest, b"second")
    assert dest.read_bytes() == b"first"
    assert [p.name for p in tmp_path.iterdir()] == ["out.fcpxml"]  # 一時ファイルが残らない


def test_write_new_file_refuses_existing_symlink(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    dest = tmp_path / "out.fcpxml"
    os.symlink(victim, dest)
    with pytest.raises(FileExistsError):
        write_new_file(dest, b"overwrite")
    assert victim.read_text() == "keep"


def test_unique_output_names(projects_dir):
    names = [p.name for p in unique_output_path(projects_dir / "Game.fcpxml", "markers")[:3]]
    assert names == ["Game.markers.fcpxml", "Game.markers-2.fcpxml", "Game.markers-3.fcpxml"]
    bundle = [p.name for p in unique_output_path(projects_dir / "Game.fcpxmld", "markers")[:1]]
    assert bundle == ["Game.markers.fcpxml"]


# --- ハードリンクが使えない場所 (exFAT の外付けドライブなど) -----------------------


def _no_hardlinks(monkeypatch):
    import errno

    def refuse(*_args, **_kwargs):
        raise OSError(errno.EPERM, "hard links are not supported")

    monkeypatch.setattr("scissaihands.security.os.link", refuse)


def test_fallback_writes_file_when_hardlinks_are_unsupported(tmp_path, monkeypatch):
    _no_hardlinks(monkeypatch)
    dest = tmp_path / "out.fcpxml"
    write_new_file(dest, b"data", 0o644)
    assert dest.read_bytes() == b"data"
    assert (dest.stat().st_mode & 0o777) == 0o644
    assert [p.name for p in tmp_path.iterdir()] == ["out.fcpxml"]  # 一時ファイルが残らない


def test_fallback_still_never_overwrites(tmp_path, monkeypatch):
    _no_hardlinks(monkeypatch)
    dest = tmp_path / "out.fcpxml"
    dest.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        write_new_file(dest, b"new")
    assert dest.read_bytes() == b"original"


def test_fallback_does_not_follow_symlink_at_destination(tmp_path, monkeypatch):
    _no_hardlinks(monkeypatch)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    dest = tmp_path / "out.fcpxml"
    os.symlink(victim, dest)
    with pytest.raises(FileExistsError):
        write_new_file(dest, b"overwrite")
    assert victim.read_text() == "keep"


def test_fallback_removes_partial_file_when_writing_fails(tmp_path, monkeypatch):
    _no_hardlinks(monkeypatch)
    calls = {"n": 0}
    real_fsync = os.fsync

    def failing_fsync(fd):
        calls["n"] += 1
        if calls["n"] == 2:  # 1 回目は一時ファイル、2 回目がフォールバック側
            raise OSError("disk full")
        real_fsync(fd)

    monkeypatch.setattr("scissaihands.security.os.fsync", failing_fsync)
    dest = tmp_path / "out.fcpxml"
    with pytest.raises(OSError, match="disk full"):
        write_new_file(dest, b"data")
    assert list(tmp_path.iterdir()) == []  # 書きかけのファイルが残らない
