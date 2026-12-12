"""コマンドの入口 (scissaihands <サブコマンド>)。"""

from __future__ import annotations

import json

import pytest
from audio_helpers import synth, write_wav
from video_helpers import frames, write_video

from scissaihands import cli, server
from scissaihands.analysis import speech
from scissaihands.analysis.ffmpeg import find_ffmpeg
from scissaihands.errors import FcpAssistError


@pytest.fixture
def clip(projects_dir):
    try:
        ffmpeg = find_ffmpeg()
    except FcpAssistError:
        pytest.skip("ffmpeg がありません")
    wav = write_wav(projects_dir / "a.wav", synth(seconds=12, impacts=((5.0, 0.8),), cheer=None))
    video = write_video(ffmpeg, projects_dir / "game.mp4", frames(seconds=12, cut_at=None), wav=wav)
    wav.unlink()
    return video


def test_no_subcommand_shows_help_and_fails(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == cli.EXIT_USAGE
    assert "understand" in capsys.readouterr().err


def test_mcp_arguments_are_passed_to_the_server_untouched(monkeypatch):
    seen = []
    monkeypatch.setattr(server, "main", lambda argv: seen.append(argv))
    cli.main(["mcp", "--http", "--port", "9100", "--enable-push"])
    assert seen == [["--http", "--port", "9100", "--enable-push"]]
    cli.main(["mcp"])
    assert seen[-1] == []


def test_mcp_help_is_the_servers_help(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["mcp", "--help"])
    assert exc.value.code == 0
    assert "scissaihands mcp" in capsys.readouterr().out


def test_understand_prints_json_and_saves_notes(clip, projects_dir, monkeypatch, capsys):
    monkeypatch.delenv(speech.ENV_VAR, raising=False)
    cli.main(["understand", "game.mp4"])
    result = json.loads(capsys.readouterr().out)
    assert result["saved_to"] == "game.notes.json"
    assert (projects_dir / "game.notes.json").exists()
    assert result["speech"]["status"] == "unavailable"  # 補助コマンドが無くても、続けられる
    assert str(projects_dir) not in json.dumps(result)


def test_understand_options_are_passed(clip, projects_dir, monkeypatch, capsys):
    monkeypatch.delenv(speech.ENV_VAR, raising=False)
    cli.main(
        ["understand", "game.mp4", "--no-speech", "--no-save", "--start", "2", "--duration", "6"]
    )
    result = json.loads(capsys.readouterr().out)
    assert result["speech"]["status"] == "skipped"
    assert "saved_to" not in result
    assert result["analyzed"]["start"] == "2.000"
    assert not list(projects_dir.glob("*.notes.json"))


def test_understand_error_goes_to_stderr_with_exit_1(projects_dir, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["understand", "/etc/hosts"])
    assert exc.value.code == cli.EXIT_ERROR
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "対処" in captured.err


@pytest.mark.parametrize("bad", ["-1", "abc", "nan", "inf", "100000", "0"])
def test_duration_must_be_a_sane_positive_number(bad, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["understand", "game.mp4", "--duration", bad])
    assert exc.value.code == cli.EXIT_USAGE


@pytest.mark.parametrize("bad", ["-1", "nan", "100000"])
def test_start_must_be_sane(bad, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["understand", "game.mp4", "--start", bad])
    assert exc.value.code == cli.EXIT_USAGE


def test_start_zero_is_allowed(clip, capsys):
    cli.main(["understand", "game.mp4", "--start", "0", "--no-speech", "--no-save"])
    assert json.loads(capsys.readouterr().out)["analyzed"]["start"] == "0.000"


def test_app_without_pyside_explains_how_to_install(monkeypatch, capsys):
    import builtins

    real_import = builtins.__import__

    def fake(name, *args, **kwargs):
        if name.startswith("PySide6") or name.endswith("app.window"):  # 相対 import の名前も含む
            raise ImportError("no PySide6")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(SystemExit) as exc:
        cli.main(["app"])
    assert exc.value.code == cli.EXIT_ERROR
    assert "uv sync --extra gui" in capsys.readouterr().err


def test_build_command_applies_the_plan_and_prints_json(projects_dir, capsys):
    import json as _json

    (projects_dir / "p.json").write_text(
        _json.dumps({"schema_version": 1, "cuts": [{"start": 10, "end": 20}]})
    )
    cli.main(["build", "sample_raw.fcpxml", "p.json"])
    result = _json.loads(capsys.readouterr().out)
    assert result["output"].endswith(".draft.fcpxml") and (projects_dir / result["output"]).exists()
    cli.main(["build", "sample_raw.fcpxml", "p.json", "--dry-run"])
    assert "output" not in _json.loads(capsys.readouterr().out)


def test_build_command_reports_plan_errors_on_stderr(projects_dir, capsys):
    (projects_dir / "bad.json").write_text('{"schema_version": 9}')
    with pytest.raises(SystemExit) as exc:
        cli.main(["build", "sample_raw.fcpxml", "bad.json"])
    assert exc.value.code == cli.EXIT_ERROR and "対処" in capsys.readouterr().err
