"""画面アプリ (画面を出さずに動かす)。PySide6 や ffmpeg が無い環境ではスキップ。"""

from __future__ import annotations

import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from audio_helpers import synth, write_wav  # noqa: E402
from PySide6.QtCore import QThreadPool  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from video_helpers import frames, write_video  # noqa: E402

from scissaihands import security  # noqa: E402
from scissaihands.analysis import speech  # noqa: E402
from scissaihands.analysis.ffmpeg import find_ffmpeg  # noqa: E402
from scissaihands.app import logic, theme, window  # noqa: E402
from scissaihands.errors import FcpAssistError  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _clean_grants():
    security.revoke_all_grants()
    yield
    security.revoke_all_grants()


@pytest.fixture
def win(qapp, projects_dir):
    w = window.MainWindow(projects_dir)
    yield w
    w.close()


class _Drop:
    """QDropEvent の代わり (パスの一覧だけを持つ)。"""

    def __init__(self, paths):
        from PySide6.QtCore import QUrl

        urls = [QUrl.fromLocalFile(str(p)) for p in paths]
        self._mime = type("M", (), {"urls": lambda s: urls, "hasUrls": lambda s: True})()
        self.accepted = False

    def mimeData(self):  # noqa: N802
        return self._mime

    def acceptProposedAction(self):  # noqa: N802
        self.accepted = True


def test_every_palette_builds_a_stylesheet():
    for dark in (True, False):
        css = theme.stylesheet(theme.palette_for(dark))
        assert "#" in css and "{" in css


def test_drop_on_the_video_zone_enables_the_button(win, tmp_path):
    video = tmp_path / "game.mov"
    video.write_bytes(b"x")
    assert not win.run.isEnabled()
    event = _Drop([video])
    win.video.dropEvent(event)
    assert event.accepted and win.run.isEnabled() and win.source == video
    assert "game.mov" in win.video.files.item(0).text()


def test_wrong_kind_dropped_is_shown_but_not_accepted(win, tmp_path):
    note = tmp_path / "memo.txt"
    note.write_text("x")
    win.video.dropEvent(_Drop([note]))
    assert not win.run.isEnabled()
    assert win.video.files.item(0).text().startswith("×")


def test_drop_of_remote_urls_is_ignored(win):
    from PySide6.QtCore import QUrl

    event = _Drop([])
    event._mime = type("M", (), {"urls": lambda s: [QUrl("https://example.com/a.mov")]})()
    win.video.dropEvent(event)
    assert win.video.files.count() == 0


def test_summarize_is_readable_without_speech():
    text = window.summarize(
        {
            "media": "game.mov",
            "analyzed": {"seconds": 30.0},
            "audio_peaks": [1, 2],
            "scene_changes": [],
            "speech": {"status": "unavailable", "reason": "未設定", "segments": []},
            "saved_to": "game.notes.json",
        }
    )
    assert "音のピーク: 2 件" in text and "記録なし" in text and "game.notes.json" in text


def test_analysis_runs_in_the_background_and_shows_the_result(win, tmp_path, monkeypatch, qapp):
    try:
        ffmpeg = find_ffmpeg()
    except FcpAssistError:
        pytest.skip("ffmpeg がありません")
    monkeypatch.delenv(speech.ENV_VAR, raising=False)
    wav = write_wav(tmp_path / "a.wav", synth(seconds=10, impacts=((4.0, 0.8),), cheer=None))
    video = write_video(ffmpeg, tmp_path / "game.mp4", frames(seconds=10, cut_at=None), wav=wav)
    win.video.dropEvent(_Drop([video]))
    win.run.click()
    assert not win.run.isEnabled()  # 調べている間は押せない
    QThreadPool.globalInstance().waitForDone(60000)
    qapp.processEvents()
    assert win.run.isEnabled()
    assert "音のピーク" in win.result.toPlainText()
    assert (logic.default_workspace() / "game.notes.json").exists()


def test_failure_is_shown_without_crashing(win, qapp, tmp_path):
    gone = tmp_path / "gone.mov"
    gone.write_bytes(b"x")
    win.video.dropEvent(_Drop([gone]))
    gone.unlink()
    win.run.click()
    QThreadPool.globalInstance().waitForDone(60000)
    qapp.processEvents()
    assert "うまくいきませんでした" in win.result.toPlainText()
    assert win.run.isEnabled()
