"""画面アプリでドロップされたファイルの許可 (読み取りだけ・そのファイルだけ)。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from scissaihands import security, service
from scissaihands.errors import FcpAssistError

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _clean_grants():
    security.revoke_all_grants()
    yield
    security.revoke_all_grants()


@pytest.fixture
def outside(tmp_path):
    """許可フォルダの外にある、利用者のフォルダ。"""
    folder = tmp_path / "user-files"
    folder.mkdir()
    shutil.copy(FIXTURES / "sample_basic.fcpxml", folder / "past.fcpxml")
    shutil.copy(FIXTURES / "sample_basic.fcpxml", folder / "other.fcpxml")
    return folder


def test_without_a_grant_outside_files_are_refused(projects_dir, outside):
    with pytest.raises(FcpAssistError):
        service.read_timeline_file(str(outside / "past.fcpxml"))


def test_granted_file_can_be_read(projects_dir, outside):
    security.grant_file(str(outside / "past.fcpxml"))
    assert service.read_timeline_file(str(outside / "past.fcpxml"))["file"] == "past.fcpxml"


def test_other_files_in_the_same_folder_stay_closed(projects_dir, outside):
    security.grant_file(str(outside / "past.fcpxml"))
    with pytest.raises(FcpAssistError):
        service.read_timeline_file(str(outside / "other.fcpxml"))


def test_folders_cannot_be_granted(projects_dir, outside):
    with pytest.raises(FcpAssistError):
        security.grant_file(str(outside))


def test_missing_or_bad_paths_cannot_be_granted(projects_dir, outside):
    for bad in ("", "  ", str(outside / "none.fcpxml"), "a\x00b"):
        with pytest.raises(FcpAssistError):
            security.grant_file(bad)


def test_grant_is_revoked(projects_dir, outside):
    security.grant_file(str(outside / "past.fcpxml"))
    security.revoke_all_grants()
    with pytest.raises(FcpAssistError):
        service.read_timeline_file(str(outside / "past.fcpxml"))


def test_symlink_grants_only_its_real_target(projects_dir, outside, tmp_path):
    link = tmp_path / "link.fcpxml"
    link.symlink_to(outside / "past.fcpxml")
    security.grant_file(str(link))
    assert service.read_timeline_file(str(outside / "past.fcpxml"))
    with pytest.raises(FcpAssistError):
        service.read_timeline_file(str(outside / "other.fcpxml"))


def test_grant_via_dotdot_does_not_widen(projects_dir, outside):
    security.grant_file(str(outside / "past.fcpxml"))
    sneaky = str(outside / "sub" / ".." / "other.fcpxml")
    with pytest.raises(FcpAssistError):
        service.read_timeline_file(sneaky)


def test_package_grant_allows_only_inside_that_package(projects_dir, outside):
    bundle = outside / "p.fcpxmld"
    bundle.mkdir()
    shutil.copy(FIXTURES / "sample_basic.fcpxml", bundle / "Info.fcpxml")
    security.grant_file(str(bundle))
    assert service.read_timeline_file(str(bundle))
    with pytest.raises(FcpAssistError):
        service.read_timeline_file(str(outside / "other.fcpxml"))


def test_outputs_never_go_next_to_the_granted_file(projects_dir, outside):
    source = outside / "past.fcpxml"
    security.grant_file(str(source))
    result = service.add_markers_file(str(source), [{"time": "3", "label": "a"}])
    assert (projects_dir / result["output"]).exists()
    assert sorted(p.name for p in outside.iterdir()) == ["other.fcpxml", "past.fcpxml"]


def test_outputs_inside_the_allowed_folder_stay_there(projects_dir):
    result = service.add_markers_file("sample_basic.fcpxml", [{"time": "3", "label": "a"}])
    assert Path(result["output"]).parent == Path(".")


def test_granted_media_can_be_read_but_not_its_neighbours(projects_dir, outside):
    (outside / "a.wav").write_bytes(b"x")
    (outside / "b.wav").write_bytes(b"x")
    security.grant_file(str(outside / "a.wav"))
    got, name = security.resolve_media_file(str(outside / "a.wav"), security.media_roots())
    assert got == (outside / "a.wav").resolve() and name == "a.wav"
    with pytest.raises(FcpAssistError):
        security.resolve_media_file(str(outside / "b.wav"), security.media_roots())


def test_granted_media_still_checks_the_file_type(projects_dir, outside):
    (outside / "note.txt").write_text("x")
    security.grant_file(str(outside / "note.txt"))
    with pytest.raises(FcpAssistError):
        security.resolve_media_file(str(outside / "note.txt"), security.media_roots())


def test_granting_and_reading_at_the_same_time_is_safe(projects_dir, outside):
    """画面 (登録) と別スレッドの解析 (参照) が同時に動いても、壊れない。"""
    import threading

    files = []
    for n in range(40):
        f = outside / f"f{n}.wav"
        f.write_bytes(b"x")
        files.append(f)
    errors: list[BaseException] = []
    stop = threading.Event()

    def reader():
        try:
            while not stop.is_set():
                for f in files[:5]:
                    security._granted(f.resolve())
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for t in threads:
        t.start()
    try:
        for _ in range(30):
            for f in files:
                security.grant_file(str(f))
            security.revoke_all_grants()
    finally:
        stop.set()
        for t in threads:
            t.join()
    assert errors == []
