"""understand_video (動画の理解メモ) と、音声認識の取り込み。ffmpeg が無い環境ではスキップ。"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import time
from pathlib import Path

import pytest
from audio_helpers import synth, write_wav
from video_helpers import frames, write_video

from scissaihands import server as srv
from scissaihands import service
from scissaihands.analysis import speech
from scissaihands.analysis.ffmpeg import find_ffmpeg
from scissaihands.errors import FcpAssistError


@pytest.fixture
def ffmpeg_bin():
    try:
        return find_ffmpeg()
    except FcpAssistError:
        pytest.skip("ffmpeg がありません")


@pytest.fixture
def clip(projects_dir, ffmpeg_bin):
    """30 秒の映像 + 音 (12 秒に鋭い音)。"""
    wav = write_wav(projects_dir / "a.wav", synth(seconds=30, impacts=((12.0, 0.8),), cheer=None))
    video = write_video(ffmpeg_bin, projects_dir / "game.mp4", frames(), wav=wav)
    wav.unlink()
    return video


def _fake_stt(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "fake-stt"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


@pytest.fixture
def stt(tmp_path, monkeypatch):
    body = (
        'printf \'{"start":1.5,"end":2.5,"text":"ナイスー"}\\n'
        '{"start":-1,"end":2,"text":"捨てる"}\\nこわれた行\\n\''
    )
    script = _fake_stt(tmp_path, body)
    monkeypatch.setenv(speech.ENV_VAR, str(script))
    return script


def test_notes_have_all_parts_and_are_saved_as_new_file(clip, stt, projects_dir):
    notes = service.understand_video_file("game.mp4")
    assert notes["audio_peaks"] and abs(float(notes["audio_peaks"][0]["peak"]) - 12.0) < 0.5
    assert notes["motion_top"]
    assert any(abs(float(t) - 25.0) < 0.5 for t in notes["scene_changes"])
    assert notes["speech"]["status"] == "ok"
    assert notes["speech"]["segments"] == [{"start": "1.500", "end": "2.500", "text": "ナイスー"}]
    saved = projects_dir / notes["saved_to"]
    assert saved.name == "game.notes.json"
    assert json.loads(saved.read_text("utf-8"))["media"] == notes["media"]


def test_never_overwrites_previous_notes(clip, stt, projects_dir):
    first = service.understand_video_file("game.mp4")
    before = (projects_dir / first["saved_to"]).read_bytes()
    second = service.understand_video_file("game.mp4")
    assert second["saved_to"] != first["saved_to"]
    assert (projects_dir / first["saved_to"]).read_bytes() == before


def test_save_false_writes_nothing(clip, stt, projects_dir):
    notes = service.understand_video_file("game.mp4", save=False)
    assert "saved_to" not in notes
    assert not list(projects_dir.glob("*.json"))


def test_speech_unavailable_does_not_stop_other_analysis(clip, monkeypatch):
    monkeypatch.delenv(speech.ENV_VAR, raising=False)
    notes = service.understand_video_file("game.mp4", save=False)
    assert notes["speech"]["status"] == "unavailable"
    assert "FCP_SPEECH_BIN" in notes["speech"]["reason"]
    assert notes["audio_peaks"]


def test_use_speech_false_skips_it(clip, stt):
    assert service.understand_video_file("game.mp4", use_speech=False, save=False)["speech"] == {
        "status": "skipped",
        "segments": [],
    }


def test_failing_stt_is_reported_not_raised(clip, tmp_path, monkeypatch):
    monkeypatch.setenv(speech.ENV_VAR, str(_fake_stt(tmp_path, "exit 1")))
    notes = service.understand_video_file("game.mp4", save=False)
    assert notes["speech"]["status"] == "unavailable"
    assert notes["audio_peaks"]


def test_temp_folder_is_removed_even_on_failure(clip, tmp_path, monkeypatch):
    monkeypatch.setenv(speech.ENV_VAR, str(_fake_stt(tmp_path, "exit 1")))
    before = set(Path(tempfile.gettempdir()).glob("scissaihands-stt-*"))
    service.understand_video_file("game.mp4", save=False)
    assert set(Path(tempfile.gettempdir()).glob("scissaihands-stt-*")) == before


def test_stt_receives_a_wav_and_a_minimal_environment(clip, tmp_path, monkeypatch):
    log = tmp_path / "log"
    body = f'echo "$1" > {log}; env >> {log}; head -c 4 "$1" >> {log}'
    monkeypatch.setenv(speech.ENV_VAR, str(_fake_stt(tmp_path, body)))
    monkeypatch.setenv("FCP_HTTP_TOKEN", "x" * 32)
    service.understand_video_file("game.mp4", save=False)
    text = log.read_text("utf-8", errors="replace")
    assert "audio.wav" in text and "RIFF" in text
    assert "FCP_HTTP_TOKEN" not in text and "FCP_PROJECTS_DIR" not in text


def test_range_offsets_speech_times(clip, stt):
    notes = service.understand_video_file("game.mp4", start_s=10, duration_s=10, save=False)
    assert notes["speech"]["segments"][0]["start"] == "11.500"


def test_relative_range_is_validated(clip, stt):
    with pytest.raises(FcpAssistError):
        service.understand_video_file("game.mp4", start_s=-1)


def test_outside_path_is_refused(projects_dir, stt):
    with pytest.raises(FcpAssistError):
        service.understand_video_file("/etc/hosts")


def test_tool_returns_no_absolute_paths(clip, stt, projects_dir):
    result = srv.understand_video("game.mp4")
    assert str(projects_dir) not in json.dumps(result, ensure_ascii=False)


def test_tool_error_for_missing_file(projects_dir):
    with pytest.raises(Exception) as exc:
        srv.understand_video("none.mp4")
    assert "対処" in str(exc.value)


# --- 取り込み (parse_lines) --------------------------------------------------------------


def test_parse_lines_drops_invalid_rows():
    raw = "\n".join(
        [
            '{"start":1,"end":2,"text":"ok"}',
            '{"start":3,"end":2,"text":"終了が先"}',
            '{"start":1,"end":2,"text":"  "}',
            '{"start":NaN,"end":2,"text":"nan"}',
            '{"start":1,"text":"終了なし"}',
            "[]",
            "null",
        ]
    )
    assert speech.parse_lines(raw, 10.0) == [{"start": "11.000", "end": "12.000", "text": "ok"}]


def test_parse_lines_caps_text_and_count():
    long = json.dumps({"start": 0, "end": 1, "text": "あ" * 1000})
    assert len(speech.parse_lines(long, 0)[0]["text"]) == speech.MAX_TEXT_CHARS
    many = "\n".join(['{"start":0,"end":1,"text":"a"}'] * (speech.MAX_SEGMENTS + 5))
    assert len(speech.parse_lines(many, 0)) == speech.MAX_SEGMENTS


def test_stt_path_must_be_absolute_executable_file(monkeypatch, tmp_path):
    monkeypatch.setenv(speech.ENV_VAR, "fcp-stt")
    with pytest.raises(FcpAssistError):
        speech.find_stt()
    plain = tmp_path / "plain"
    plain.write_text("x")
    plain.chmod(0o644)
    monkeypatch.setenv(speech.ENV_VAR, str(plain))
    with pytest.raises(FcpAssistError):
        speech.find_stt()
    assert os.access(plain, os.X_OK) is False


# --- 実行中の見張り ----------------------------------------------------------------------


@pytest.mark.parametrize("stream", ["1", "2"])
def test_runaway_output_is_stopped_while_running(clip, tmp_path, monkeypatch, stream):
    monkeypatch.setenv(speech.ENV_VAR, str(_fake_stt(tmp_path, f"yes x >&{stream}")))
    monkeypatch.setattr(speech, "MAX_OUTPUT_BYTES", 100_000)
    started = time.monotonic()
    notes = service.understand_video_file("game.mp4", save=False)
    assert time.monotonic() - started < 30  # 15 分待たずに止まる
    assert notes["speech"]["status"] == "unavailable"
    assert "大きすぎ" in notes["speech"]["reason"]
    assert notes["audio_peaks"]


def test_hung_stt_is_stopped_at_the_deadline(clip, tmp_path, monkeypatch):
    monkeypatch.setenv(speech.ENV_VAR, str(_fake_stt(tmp_path, "sleep 60")))
    monkeypatch.setattr(speech, "TIMEOUT_S", 1.0)
    notes = service.understand_video_file("game.mp4", save=False)
    assert "時間切れ" in notes["speech"]["reason"]


@pytest.mark.parametrize("stream", ["1", "2"])
def test_output_over_limit_is_refused_even_if_command_already_finished(
    clip, tmp_path, monkeypatch, stream
):
    body = f"head -c 2000000 /dev/zero | tr '\\\\0' 'x' >&{stream}"
    monkeypatch.setenv(speech.ENV_VAR, str(_fake_stt(tmp_path, body)))
    monkeypatch.setattr(speech, "MAX_OUTPUT_BYTES", 100_000)
    monkeypatch.setattr(speech, "POLL_S", 5.0)  # 見張りの間隔より先に終わらせる
    notes = service.understand_video_file("game.mp4", save=False)
    assert notes["speech"]["status"] == "unavailable"
    assert "大きすぎ" in notes["speech"]["reason"]


def test_grandchild_processes_are_stopped_too(clip, tmp_path, monkeypatch):
    pid_file = tmp_path / "pid"
    body = f"sleep 300 &\necho $! > {pid_file}\nwait"
    monkeypatch.setenv(speech.ENV_VAR, str(_fake_stt(tmp_path, body)))
    monkeypatch.setattr(speech, "TIMEOUT_S", 4.0)  # 補助コマンドが pid を書くまでの余裕
    service.understand_video_file("game.mp4", save=False)
    pid = int(pid_file.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    os.kill(pid, 9)
    pytest.fail("孫のプロセスが残っています")
