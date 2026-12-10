"""音のピーク検出を、ffmpeg を通して動画・音声ファイルで確認する。ffmpeg が無い環境ではスキップ。"""

from __future__ import annotations

import subprocess  # noqa: S404
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from audio_helpers import synth, write_wav

from fcp_assist_mcp import server as srv
from fcp_assist_mcp import service
from fcp_assist_mcp.analysis.ffmpeg import find_ffmpeg
from fcp_assist_mcp.errors import FcpAssistError


def _ffmpeg() -> str:
    try:
        return find_ffmpeg()
    except FcpAssistError:
        pytest.skip("ffmpeg がありません")


@pytest.fixture
def ffmpeg_bin():
    return _ffmpeg()


def _make_mp4(ffmpeg: str, dest: Path, wav: Path | None) -> Path:
    cmd = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=64x64:r=5:d=60",
    ]
    if wav is not None:
        cmd += ["-i", str(wav), "-c:a", "aac", "-shortest"]
    else:
        cmd += ["-an"]
    cmd += ["-pix_fmt", "yuv420p", str(dest)]
    subprocess.run(cmd, check=True, capture_output=True)  # noqa: S603
    return dest


def _peaks(result):
    return [float(c["peak"]) for c in result["candidates"]]


def test_wav_file_peaks_are_found_at_the_right_times(projects_dir, ffmpeg_bin):
    write_wav(projects_dir / "game.wav", synth())
    result = service.analyze_audio_peaks_file("game.wav")
    times = _peaks(result)
    assert result["count"] == 3
    assert any(abs(t - 12.0) < 0.1 for t in times)
    assert any(abs(t - 40.0) < 0.1 for t in times)
    assert any(50.0 <= t <= 56.0 for t in times)
    assert result["analyzed"]["seconds"] == pytest.approx(60.0, abs=0.1)
    assert str(projects_dir) not in str(result)  # 絶対パスは返さない
    assert sorted(c["rank"] for c in result["candidates"]) == [1, 2, 3]


def test_video_file_with_audio_works(projects_dir, ffmpeg_bin):
    wav = write_wav(projects_dir / "a.wav", synth())
    _make_mp4(ffmpeg_bin, projects_dir / "game.mp4", wav)
    times = _peaks(service.analyze_audio_peaks_file("game.mp4"))
    assert any(abs(t - 12.0) < 0.15 for t in times)  # aac を通すので少し余裕を持たせる


def test_range_analysis_reports_times_from_the_start_of_the_file(projects_dir, ffmpeg_bin):
    write_wav(projects_dir / "game.wav", synth())
    result = service.analyze_audio_peaks_file("game.wav", start_s=30, duration_s=20)
    times = _peaks(result)
    assert len(times) == 1
    assert abs(times[0] - 40.0) < 0.1  # 区間内の 10 秒ではなく、ファイル先頭からの 40 秒
    assert result["analyzed"] == {"start": "30.000", "seconds": pytest.approx(20.0, abs=0.1)}


def test_range_beyond_the_end_is_an_actionable_error(projects_dir, ffmpeg_bin):
    write_wav(projects_dir / "game.wav", synth(seconds=10, impacts=(), cheer=None))
    with pytest.raises(FcpAssistError, match="範囲内"):
        service.analyze_audio_peaks_file("game.wav", start_s=500)


def test_video_without_audio_is_refused_clearly(projects_dir, ffmpeg_bin):
    _make_mp4(ffmpeg_bin, projects_dir / "silent.mp4", None)
    with pytest.raises(FcpAssistError, match="音声がありません"):
        service.analyze_audio_peaks_file("silent.mp4")


def test_corrupt_file_is_refused_without_leaking_details(projects_dir, ffmpeg_bin):
    (projects_dir / "broken.mp4").write_bytes(b"this is not a video" * 100)
    with pytest.raises(FcpAssistError) as exc:
        service.analyze_audio_peaks_file("broken.mp4")
    assert str(projects_dir) not in str(exc.value)


def test_original_media_is_never_modified(projects_dir, ffmpeg_bin):
    wav = write_wav(projects_dir / "game.wav", synth())
    before = wav.read_bytes()
    service.analyze_audio_peaks_file("game.wav")
    assert wav.read_bytes() == before
    assert sorted(p.name for p in projects_dir.glob("*.wav")) == [
        "game.wav"
    ]  # 出力ファイルも作らない


def test_tool_is_registered_read_only():
    import asyncio

    tools = {t.name: t for t in asyncio.run(srv.server.list_tools())}
    tool = tools["analyze_audio_peaks"]
    assert tool.annotations.read_only_hint is True
    assert tool.annotations.open_world_hint is False


def test_tool_end_to_end(projects_dir, ffmpeg_bin):
    write_wav(projects_dir / "game.wav", synth())
    result = srv.analyze_audio_peaks(
        "game.wav",
        threshold_db=30,
        start_s=None,
        duration_s=None,
        min_separation_s=None,
        max_candidates=None,
    )
    assert result["count"] == 1


# --- 安全性 ---------------------------------------------------------------------------


def test_media_outside_allowed_folders_is_refused(projects_dir, tmp_path, ffmpeg_bin):
    outside = write_wav(tmp_path / "outside.wav", synth(seconds=5, impacts=(), cheer=None))
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.analyze_audio_peaks_file(str(outside))
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.analyze_audio_peaks_file("../outside.wav")


def test_extra_media_folder_is_readable_when_configured(
    projects_dir, tmp_path, monkeypatch, ffmpeg_bin
):
    media = tmp_path / "movies"
    media.mkdir()
    write_wav(media / "game.wav", synth())
    monkeypatch.setenv("FCP_MEDIA_DIRS", str(media))
    result = service.analyze_audio_peaks_file(str(media / "game.wav"))
    assert result["count"] == 3
    assert result["media"] == "movies/game.wav"
    # 相対パスは、許可フォルダを順に探す
    assert service.analyze_audio_peaks_file("game.wav")["count"] == 3


def test_missing_media_folder_in_config_is_reported(projects_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("FCP_MEDIA_DIRS", str(tmp_path / "unplugged-drive"))
    with pytest.raises(FcpAssistError, match="FCP_MEDIA_DIRS"):
        service.analyze_audio_peaks_file("anything.wav")


def test_symlink_pointing_outside_is_refused(projects_dir, tmp_path, ffmpeg_bin):
    target = write_wav(tmp_path / "secret.wav", synth(seconds=5, impacts=(), cheer=None))
    (projects_dir / "link.wav").symlink_to(target)
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.analyze_audio_peaks_file("link.wav")


@pytest.mark.parametrize("name", ["notes.txt", "list.m3u8", "movie.mov.txt", "noext"])
def test_unsupported_extensions_are_refused(projects_dir, name):
    (projects_dir / name).write_text("x")
    with pytest.raises(FcpAssistError, match="対応していない"):
        service.analyze_audio_peaks_file(name)


def test_empty_file_and_directory_are_refused(projects_dir):
    (projects_dir / "empty.wav").write_bytes(b"")
    with pytest.raises(FcpAssistError, match="空"):
        service.analyze_audio_peaks_file("empty.wav")
    (projects_dir / "dir.wav").mkdir()
    with pytest.raises(FcpAssistError, match="通常のファイル"):
        service.analyze_audio_peaks_file("dir.wav")


def test_file_name_starting_with_dash_is_not_taken_as_an_option(projects_dir, ffmpeg_bin):
    write_wav(projects_dir / "-version.wav", synth())
    assert service.analyze_audio_peaks_file("-version.wav")["count"] == 3


class _CountingHandler(BaseHTTPRequestHandler):
    hits = 0

    def do_GET(self):  # noqa: N802
        type(self).hits += 1
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        pass


def test_playlist_cannot_make_ffmpeg_fetch_external_urls(projects_dir, ffmpeg_bin):
    """再生リストの中の URL へ、ffmpeg がアクセスしないこと。

    防御は 3 段ある: (1) .m3u8 など再生リストの拡張子を受け付けない、(2) 入力に使えるプロトコルを
    file だけにする、(3) ffmpeg 自身の既定 (ローカルの再生リストからの http を拒否)。
    """
    from fcp_assist_mcp.analysis.ffmpeg import stream_pcm

    _CountingHandler.hits = 0
    httpd = HTTPServer(("127.0.0.1", 0), _CountingHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        playlist = (
            "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n"
            f"http://127.0.0.1:{port}/seg.ts\n#EXT-X-ENDLIST\n"
        )
        evil_m3u8 = projects_dir / "evil.m3u8"
        evil_m3u8.write_text(playlist)
        (projects_dir / "evil.mp4").write_text(playlist)  # 拡張子を偽装したもの

        # 対照実験: http を許可した ffmpeg は、実際に URL へアクセスする
        # (これで、下の「アクセスされない」確認が空振りでないことを示す)
        subprocess.run(  # noqa: S603
            [
                ffmpeg_bin,
                "-nostdin",
                "-loglevel",
                "quiet",
                "-protocol_whitelist",
                "file,http,tcp,crypto",
                "-i",
                str(evil_m3u8),
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            timeout=30,
            check=False,
        )
        assert _CountingHandler.hits > 0, "対照実験で ffmpeg が URL にアクセスしなかった"

        _CountingHandler.hits = 0
        # (1) 拡張子で拒否される
        with pytest.raises(FcpAssistError, match="対応していない"):
            service.analyze_audio_peaks_file("evil.m3u8")
        # 偽装した拡張子でも、アクセスされずにエラーになる
        with pytest.raises(FcpAssistError):
            service.analyze_audio_peaks_file("evil.mp4")
        # (2) 拡張子の確認を通り抜けても、ffmpeg 側がアクセスしない
        with pytest.raises(FcpAssistError):
            list(stream_pcm(evil_m3u8))
        assert _CountingHandler.hits == 0
    finally:
        httpd.shutdown()
        httpd.server_close()


# --- 時間切れ・ffmpeg の探索 ---------------------------------------------------------------


def _fake_ffmpeg(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "fake-ffmpeg"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)
    return script


@pytest.mark.parametrize(
    "body",
    [
        "exec sleep 20",  # 何も出力せずに止まる
        "printf 'abcd'; exec sleep 20",  # 少し出力してから止まる
    ],
)
def test_timeout_applies_even_when_ffmpeg_hangs(tmp_path, monkeypatch, body):
    import time

    from fcp_assist_mcp.analysis.ffmpeg import stream_pcm

    monkeypatch.setenv("FCP_FFMPEG", str(_fake_ffmpeg(tmp_path, body)))
    started = time.monotonic()
    with pytest.raises(FcpAssistError, match="時間切れ"):
        list(stream_pcm(tmp_path / "x.wav", timeout_s=0.5))
    assert time.monotonic() - started < 5  # 20 秒待たずに終わる


def test_normal_run_is_not_cut_by_the_watchdog(projects_dir, ffmpeg_bin):
    from fcp_assist_mcp.analysis.ffmpeg import stream_pcm

    write_wav(projects_dir / "g.wav", synth(seconds=5, impacts=(), cheer=None))
    total = sum(len(c) for c in stream_pcm(projects_dir / "g.wav", timeout_s=30))
    assert total == pytest.approx(5 * 16000 * 2, abs=4000)


def test_find_ffmpeg_ignores_a_directory_at_a_common_location(tmp_path, monkeypatch):
    from fcp_assist_mcp.analysis import ffmpeg as ff

    monkeypatch.delenv("FCP_FFMPEG", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(ff, "_COMMON_LOCATIONS", (str(tmp_path),))  # ディレクトリ
    with pytest.raises(FcpAssistError, match="見つかりません"):
        ff.find_ffmpeg()


# --- 入力の形式の固定 (ffmpeg に中身から形式を推測させない) -------------------------------------


def test_disguised_concat_file_cannot_read_outside_through_a_symlink(
    projects_dir, tmp_path, ffmpeg_bin
):
    """偽装した concat ファイルが、シンボリックリンク経由でフォルダ外を読めないこと。

    以前は、ffmpeg が中身から concat として扱い、フォルダ外の音声を分析できてしまった。
    """
    outside = tmp_path / "outside"
    outside.mkdir()
    write_wav(outside / "secret.wav", synth())
    (projects_dir / "link").symlink_to(outside)
    (projects_dir / "evil.mp4").write_text("ffconcat version 1.0\nfile 'link/secret.wav'\n")
    with pytest.raises(FcpAssistError):
        service.analyze_audio_peaks_file("evil.mp4")


@pytest.mark.parametrize("name", ["evil.mp4", "evil.wav", "evil.mkv", "evil.mov"])
def test_disguised_playlist_pointing_to_a_local_file_outside_is_refused(
    projects_dir, tmp_path, ffmpeg_bin, name
):
    outside = write_wav(tmp_path / "secret.wav", synth())
    (projects_dir / name).write_text(
        f"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:60\n#EXTINF:60,\n{outside}\n"
        "#EXT-X-ENDLIST\n"
    )
    with pytest.raises(FcpAssistError):
        service.analyze_audio_peaks_file(name)


def test_every_allowed_suffix_has_a_demuxer_that_ffmpeg_knows(ffmpeg_bin):
    from fcp_assist_mcp.security import ALLOWED_MEDIA_SUFFIXES, MEDIA_DEMUXERS

    assert ALLOWED_MEDIA_SUFFIXES == frozenset(MEDIA_DEMUXERS)
    for suffix, demuxer in MEDIA_DEMUXERS.items():
        out = subprocess.run(  # noqa: S603
            [ffmpeg_bin, "-hide_banner", "-h", f"demuxer={demuxer}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert out.startswith("Demuxer"), f"{suffix} の形式 {demuxer} を、この ffmpeg が知らない"


@pytest.mark.parametrize(
    ("suffix", "args"),
    [
        (".mov", ["-c:a", "aac"]),
        (".mp4", ["-c:a", "aac"]),
        (".m4v", ["-c:a", "aac"]),
        (".m4a", ["-c:a", "aac"]),
        (".mkv", ["-c:a", "flac"]),
        (".avi", ["-c:a", "pcm_s16le"]),
        (".mts", ["-c:a", "aac", "-f", "mpegts"]),
        (".wav", ["-c:a", "pcm_s16le"]),
        (".aiff", ["-c:a", "pcm_s16be"]),
        (".mp3", ["-c:a", "libmp3lame"]),
        (".aac", ["-c:a", "aac", "-f", "adts"]),
        (".flac", ["-c:a", "flac"]),
    ],
)
def test_each_supported_format_still_works_with_the_forced_demuxer(
    projects_dir, ffmpeg_bin, suffix, args
):
    wav = write_wav(projects_dir / "src.wav", synth(seconds=30, impacts=((12.0, 0.8),), cheer=None))
    dest = projects_dir / f"clip{suffix}"
    made = subprocess.run(  # noqa: S603
        [ffmpeg_bin, "-y", "-loglevel", "error", "-i", str(wav), *args, str(dest)],
        capture_output=True,
        check=False,
    )
    if made.returncode != 0:
        pytest.skip(f"この ffmpeg では {suffix} を作れない")
    times = _peaks(service.analyze_audio_peaks_file(dest.name))
    assert any(abs(t - 12.0) < 0.2 for t in times), (suffix, times)
