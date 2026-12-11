"""動きの分析 (analyze_motion) と画像の取り出し (extract_frames)。ffmpeg が無い環境ではスキップ。"""

from __future__ import annotations

import asyncio
import os
import subprocess  # noqa: S404

import numpy as np
import pytest
from audio_helpers import synth, write_wav
from mcp.types import ImageContent, TextContent
from video_helpers import frames, mean_brightness, write_video

from fcp_assist_mcp import server as srv
from fcp_assist_mcp import service
from fcp_assist_mcp.analysis import motion
from fcp_assist_mcp.analysis.ffmpeg import find_ffmpeg
from fcp_assist_mcp.errors import FcpAssistError


@pytest.fixture
def ffmpeg_bin():
    try:
        return find_ffmpeg()
    except FcpAssistError:
        pytest.skip("ffmpeg がありません")


@pytest.fixture
def game(projects_dir, ffmpeg_bin):
    """30 秒の映像。10〜20 秒だけ四角が動き、25 秒で場面が切り替わる。"""
    return write_video(ffmpeg_bin, projects_dir / "game.mp4", frames())


def _segment(result, start):
    return next(s for s in result["segments"] if float(s["start"]) == start)


# --- 動きの分析 ---------------------------------------------------------------------------


def test_motion_is_high_only_while_something_moves(game):
    result = service.analyze_motion_file("game.mp4")
    assert result["analyzed"]["seconds"] == pytest.approx(30.0, abs=0.2)
    assert result["segment_count"] == 15  # 2 秒ずつ
    for start in (12.0, 14.0, 16.0, 18.0):
        assert _segment(result, start)["motion"] > 3.0
    for start in (0.0, 4.0, 8.0, 22.0, 28.0):
        assert _segment(result, start)["motion"] < 0.5
    tops = {float(t["start"]) for t in result["top"][:4]}
    assert tops <= {10.0, 12.0, 14.0, 16.0, 18.0}
    assert [t["rank"] for t in result["top"]] == list(range(1, len(result["top"]) + 1))


def test_scene_change_is_reported_and_not_counted_as_motion(game):
    result = service.analyze_motion_file("game.mp4")
    assert len(result["scene_changes"]) == 1
    assert float(result["scene_changes"][0]) == pytest.approx(25.0, abs=0.2)
    segment = _segment(result, 24.0)
    assert segment["scene_change"] is True
    assert segment["motion"] < 0.5  # 画面全体の入れ替わりは、動きに数えない
    assert sum(s["scene_change"] for s in result["segments"]) == 1


def test_motion_range_reports_times_from_the_start_of_the_file(game):
    result = service.analyze_motion_file("game.mp4", start_s=8, duration_s=6, segment_s=2)
    starts = [float(s["start"]) for s in result["segments"]]
    assert starts == [8.0, 10.0, 12.0]
    assert _segment(result, 8.0)["motion"] < 0.5
    assert _segment(result, 12.0)["motion"] > 3.0
    assert result["analyzed"]["start"] == "8.000"


def test_motion_beyond_the_end_is_an_actionable_error(game):
    with pytest.raises(FcpAssistError, match="範囲内"):
        service.analyze_motion_file("game.mp4", start_s=500)


def test_motion_on_audio_only_file_is_refused_clearly(projects_dir, ffmpeg_bin):
    write_wav(projects_dir / "a.wav", synth(seconds=5, impacts=(), cheer=None))
    with pytest.raises(FcpAssistError, match="映像がありません"):
        service.analyze_motion_file("a.wav")


def test_motion_does_not_modify_or_create_files(game, projects_dir):
    before = game.read_bytes()
    names = sorted(p.name for p in projects_dir.iterdir())
    service.analyze_motion_file("game.mp4")
    assert game.read_bytes() == before
    assert sorted(p.name for p in projects_dir.iterdir()) == names


def test_motion_segments_are_omitted_when_too_many(game, monkeypatch):
    monkeypatch.setattr(service, "MAX_SEGMENTS", 5)
    result = service.analyze_motion_file("game.mp4")
    assert "segments" not in result
    assert "segment_s" in result["segments_omitted"]
    assert result["top"]  # 上位と切り替わりは返す
    assert result["scene_changes"]


def test_motion_builder_handles_frames_split_across_chunks():
    """チャンクの切れ目がフレームの途中でも、同じ結果になること。"""
    rng = np.random.default_rng(0)
    data = rng.integers(0, 256, size=(7, motion.FRAME_HEIGHT, motion.FRAME_WIDTH), dtype=np.uint8)
    raw = data.tobytes()
    whole = motion.MotionBuilder()
    whole.feed(raw)
    pieces = motion.MotionBuilder()
    for i in range(0, len(raw), 1001):  # フレームの大きさと関係ない切れ目
        pieces.feed(raw[i : i + 1001])
    assert whole.frames == pieces.frames == 7
    for a, b in zip(whole.finish(), pieces.finish(), strict=True):
        np.testing.assert_allclose(a, b)


def test_summarize_with_no_frames_is_empty():
    empty = np.empty(0, dtype=np.float32)
    assert motion.summarize(empty, empty, motion.MotionParams()) == ([], [])


def test_unknown_motion_genre_is_refused():
    with pytest.raises(FcpAssistError, match="未対応のジャンル"):
        motion.get_params("cricket")


# --- 画像の取り出し -------------------------------------------------------------------------


def test_frames_are_saved_in_a_new_folder_and_show_the_right_moment(game, projects_dir, ffmpeg_bin):
    result = service.extract_frames_file(
        "game.mp4", [{"start": 2, "end": 6}, {"start": 27, "end": 27}], frames_per_range=3
    )
    summary = result.summary
    assert summary["output_dir"] == "game.frames"
    assert summary["count"] == 4  # 3 枚 + 1 枚 (始まりと終わりが同じ範囲)
    assert [f["time"] for f in summary["frames"]] == ["2.000", "4.000", "6.000", "27.000"]
    assert [f["range"] for f in summary["frames"]] == [1, 1, 1, 2]
    for entry in summary["frames"]:
        saved = projects_dir / entry["file"]
        assert saved.is_file()
        assert saved.read_bytes()[:2] == b"\xff\xd8"  # JPEG
    # 25 秒より前は暗い背景、後は明るい背景
    assert mean_brightness(ffmpeg_bin, projects_dir / summary["frames"][0]["file"]) < 100
    assert mean_brightness(ffmpeg_bin, projects_dir / summary["frames"][3]["file"]) > 150
    assert str(projects_dir) not in str(summary)  # 絶対パスは返さない
    assert len(result.images) == 4
    assert all(fmt == "jpeg" for _, fmt in result.images)


def test_frames_never_overwrite_and_use_a_new_folder_each_time(game, projects_dir):
    first = service.extract_frames_file("game.mp4", [{"start": 1, "end": 1}])
    second = service.extract_frames_file("game.mp4", [{"start": 1, "end": 1}])
    assert first.summary["output_dir"] == "game.frames"
    assert second.summary["output_dir"] == "game.frames-2"
    assert len(list((projects_dir / "game.frames").iterdir())) == 1


def test_frames_folder_symlink_pointing_outside_is_not_written_into(game, projects_dir, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (projects_dir / "game.frames").symlink_to(outside)
    result = service.extract_frames_file("game.mp4", [{"start": 1, "end": 1}])
    assert result.summary["output_dir"] == "game.frames-2"
    assert list(outside.iterdir()) == []


def test_frames_beyond_the_end_are_skipped_and_reported(game):
    result = service.extract_frames_file("game.mp4", [{"start": 28, "end": 60}], frames_per_range=3)
    times = [f["time"] for f in result.summary["frames"]]
    skipped = [s["time"] for s in result.summary["skipped"]]
    assert times == ["28.000"]
    assert skipped == ["44.000", "60.000"]


def test_frames_entirely_beyond_the_end_are_an_error_without_a_folder(game, projects_dir):
    with pytest.raises(FcpAssistError, match="1 枚も"):
        service.extract_frames_file("game.mp4", [{"start": 100, "end": 200}])
    assert not (projects_dir / "game.frames").exists()


def test_frames_width_is_limited_and_never_upscaled(game, projects_dir, ffmpeg_bin):
    result = service.extract_frames_file("game.mp4", [{"start": 1, "end": 1}], width=1280)
    image = projects_dir / result.summary["frames"][0]["file"]
    probe = subprocess.run(  # noqa: S603
        [
            ffmpeg_bin.replace("ffmpeg", "ffprobe"),
            "-v",
            "error",
            "-show_entries",
            "stream=width",
            "-of",
            "csv=p=0",
            str(image),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip("ffprobe がありません")
    assert int(probe.stdout.strip()) == 160  # 元の横幅 160 より大きくしない


def test_frames_without_inline_images(game):
    result = service.extract_frames_file("game.mp4", [{"start": 1, "end": 3}], include_images=False)
    assert result.images == []
    assert all(f["image_included"] is False for f in result.summary["frames"])


def test_inline_images_are_capped(game, monkeypatch):
    monkeypatch.setattr(service, "MAX_INLINE_IMAGES", 2)
    result = service.extract_frames_file("game.mp4", [{"start": 1, "end": 5}], frames_per_range=4)
    assert len(result.images) == 2
    assert [f["image_included"] for f in result.summary["frames"]] == [True, True, False, False]
    assert result.summary["count"] == 4  # 保存はすべて行う


@pytest.mark.parametrize(
    "ranges",
    [
        [{"start": 5, "end": 2}],
        [{"start": -1, "end": 2}],
        [{"start": float("nan"), "end": 2}],
        [{"start": float("inf"), "end": float("inf")}],
        [{"end": 2}],
        [],
    ],
)
def test_bad_ranges_are_refused(game, ranges):
    with pytest.raises(FcpAssistError):
        service.extract_frames_file("game.mp4", ranges)


def test_too_many_frames_are_refused_before_reading(game, projects_dir):
    ranges = [{"start": i, "end": i + 1} for i in range(21)]
    with pytest.raises(FcpAssistError, match="多すぎ"):
        service.extract_frames_file("game.mp4", ranges, frames_per_range=3)  # 63 枚
    assert not (projects_dir / "game.frames").exists()


def test_frames_from_audio_only_file_is_refused_clearly(projects_dir, ffmpeg_bin):
    write_wav(projects_dir / "a.wav", synth(seconds=5, impacts=(), cheer=None))
    with pytest.raises(FcpAssistError, match="映像がありません"):
        service.extract_frames_file("a.wav", [{"start": 1, "end": 1}])
    assert not (projects_dir / "a.frames").exists()


def test_video_in_media_folder_writes_frames_to_the_projects_folder(
    projects_dir, tmp_path, monkeypatch, ffmpeg_bin
):
    media = tmp_path / "media"
    media.mkdir()
    write_video(ffmpeg_bin, media / "clip.mov", frames(seconds=5, moving=None, cut_at=None))
    monkeypatch.setenv("FCP_MEDIA_DIRS", str(media))
    result = service.extract_frames_file("clip.mov", [{"start": 1, "end": 1}])
    assert (projects_dir / result.summary["output_dir"]).is_dir()
    assert sorted(p.name for p in media.iterdir()) == ["clip.mov"]  # 動画のフォルダには書かない


def test_original_video_is_never_modified_by_extract(game):
    before = game.read_bytes()
    service.extract_frames_file("game.mp4", [{"start": 1, "end": 3}])
    assert game.read_bytes() == before


# --- 安全性 (音声の分析と同じ守り) ----------------------------------------------------------


def test_video_outside_allowed_folders_is_refused(projects_dir, tmp_path, ffmpeg_bin):
    outside = write_video(ffmpeg_bin, tmp_path / "o.mp4", frames(seconds=2, cut_at=None))
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.analyze_motion_file(str(outside))
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.extract_frames_file(str(outside), [{"start": 1, "end": 1}])


def test_symlinked_video_pointing_outside_is_refused(projects_dir, tmp_path, ffmpeg_bin):
    outside = write_video(ffmpeg_bin, tmp_path / "o.mp4", frames(seconds=2, cut_at=None))
    (projects_dir / "link.mp4").symlink_to(outside)
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.analyze_motion_file("link.mp4")
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.extract_frames_file("link.mp4", [{"start": 1, "end": 1}])


def test_disguised_concat_cannot_read_a_video_outside(projects_dir, tmp_path, ffmpeg_bin):
    outside = tmp_path / "outside"
    outside.mkdir()
    write_video(ffmpeg_bin, outside / "secret.mp4", frames(seconds=5, cut_at=None))
    (projects_dir / "link").symlink_to(outside)
    (projects_dir / "evil.mp4").write_text("ffconcat version 1.0\nfile 'link/secret.mp4'\n")
    with pytest.raises(FcpAssistError):
        service.analyze_motion_file("evil.mp4")
    with pytest.raises(FcpAssistError):
        service.extract_frames_file("evil.mp4", [{"start": 1, "end": 1}])
    assert not (projects_dir / "evil.frames").exists()


def test_corrupt_video_is_refused_without_leaking_details(projects_dir, ffmpeg_bin):
    (projects_dir / "broken.mp4").write_bytes(b"this is not a video" * 100)
    for call in (
        lambda: service.analyze_motion_file("broken.mp4"),
        lambda: service.extract_frames_file("broken.mp4", [{"start": 1, "end": 1}]),
    ):
        with pytest.raises(FcpAssistError) as exc:
            call()
        assert str(projects_dir) not in str(exc.value)


def test_frames_folder_permissions_are_not_world_writable(game, projects_dir):
    result = service.extract_frames_file("game.mp4", [{"start": 1, "end": 1}])
    folder = projects_dir / result.summary["output_dir"]
    assert folder.stat().st_mode & 0o002 == 0
    image = projects_dir / result.summary["frames"][0]["file"]
    assert image.stat().st_mode & 0o777 == 0o644
    assert not any(p.name.startswith(".tmp-") for p in folder.iterdir())
    assert os.access(image, os.R_OK)


# --- MCP のツールとして -----------------------------------------------------------------------


def test_new_tools_are_registered_with_safe_annotations():
    tools = {t.name: t for t in asyncio.run(srv.server.list_tools())}
    assert tools["analyze_motion"].annotations.read_only_hint is True
    assert tools["analyze_motion"].annotations.open_world_hint is False
    frames_tool = tools["extract_frames"].annotations
    assert frames_tool.read_only_hint is False
    assert frames_tool.destructive_hint is False
    assert frames_tool.open_world_hint is False


def test_motion_tool_end_to_end(game):
    result = srv.analyze_motion("game.mp4", segment_s=5, start_s=None, duration_s=None, top=2)
    assert len(result["top"]) == 2
    assert result["segment_count"] == 6


def test_extract_frames_tool_returns_images_through_mcp(game):
    """MCP の呼び出しとして、要約 (テキスト) と画像が返ること。"""
    result = asyncio.run(
        srv.server.call_tool(
            "extract_frames",
            {"path": "game.mp4", "ranges": [{"start": "12.000", "end": "14.000"}]},
        )
    )
    content = result.content if hasattr(result, "content") else result
    texts = [c for c in content if isinstance(c, TextContent)]
    images = [c for c in content if isinstance(c, ImageContent)]
    assert len(texts) == 1
    assert '"output_dir": "game.frames"' in texts[0].text
    assert len(images) == 3
    assert all(i.mime_type == "image/jpeg" for i in images)


def test_extract_frames_tool_error_has_cause_and_hint(projects_dir):
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError) as exc:
        srv.extract_frames("../x.mp4", [srv.FrameRangeInput(start=1, end=1)])
    assert "対処" in str(exc.value)


# --- 途中で失敗したときの後始末 -----------------------------------------------------------


def _frames_dirs(projects_dir):
    return sorted(p.name for p in projects_dir.iterdir() if p.name.startswith("game.frames"))


def test_frames_are_saved_one_by_one_not_all_held_in_memory(game, projects_dir, monkeypatch):
    real = service.grab_frame
    seen = []

    def grab(media, at, *, width):
        # 2 枚目を取り出す時点で、1 枚目はもう保存されている
        seen.append(
            len(list((projects_dir / "game.frames").glob("*.jpg")))
            if (projects_dir / "game.frames").exists()
            else 0
        )
        return real(media, at, width=width)

    monkeypatch.setattr(service, "grab_frame", grab)
    result = service.extract_frames_file("game.mp4", [{"start": 12, "end": 16}])
    assert result.summary["count"] == 3
    assert seen == [0, 1, 2]


def test_save_failure_midway_leaves_no_partial_folder(game, projects_dir, monkeypatch):
    real = service.write_new_file
    calls = []

    def write(dest, data, mode):
        calls.append(dest)
        if len(calls) == 2:
            raise OSError(28, "No space left on device")
        return real(dest, data, mode)

    monkeypatch.setattr(service, "write_new_file", write)
    with pytest.raises(FcpAssistError, match="保存できませんでした"):
        service.extract_frames_file("game.mp4", [{"start": 12, "end": 16}])
    assert len(calls) == 2
    assert _frames_dirs(projects_dir) == []  # 1 枚目のファイルもフォルダも残らない


def test_grab_failure_midway_leaves_no_partial_folder(game, projects_dir, monkeypatch):
    real = service.grab_frame
    calls = []

    def grab(media, at, *, width):
        calls.append(at)
        if len(calls) == 3:
            raise FcpAssistError("画像の取り出しが時間切れになりました。")
        return real(media, at, width=width)

    monkeypatch.setattr(service, "grab_frame", grab)
    with pytest.raises(FcpAssistError, match="時間切れ"):
        service.extract_frames_file("game.mp4", [{"start": 12, "end": 16}])
    assert _frames_dirs(projects_dir) == []


def test_cleanup_never_removes_files_it_did_not_write(game, projects_dir, monkeypatch):
    real = service.grab_frame
    calls = []

    def grab(media, at, *, width):
        calls.append(at)
        if len(calls) == 2:  # 誰かが途中で同じフォルダにファイルを置いた
            (projects_dir / "game.frames" / "mine.txt").write_text("keep")
        if len(calls) == 3:
            raise FcpAssistError("画像の取り出しが時間切れになりました。")
        return real(media, at, width=width)

    monkeypatch.setattr(service, "grab_frame", grab)
    with pytest.raises(FcpAssistError):
        service.extract_frames_file("game.mp4", [{"start": 12, "end": 16}])
    left = sorted(p.name for p in (projects_dir / "game.frames").iterdir())
    assert left == ["mine.txt"]  # 自分が書いた画像だけ消し、置かれたファイルとフォルダは残す


# --- 途中で止めたとき、ffmpeg がすぐ終わる -------------------------------------------------


def _fake_ffmpeg(tmp_path, pid_file, output_bytes):
    script = tmp_path / "fake-ffmpeg"
    script.write_text(
        f"#!/bin/sh\necho $$ > {pid_file}\nhead -c {output_bytes} /dev/zero\nexec sleep 30\n"
    )
    script.chmod(0o755)
    return script


def _is_running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_oversized_frame_stops_ffmpeg_right_away(tmp_path, monkeypatch):
    import time

    from fcp_assist_mcp.analysis import ffmpeg as ff

    pid_file = tmp_path / "pid"
    monkeypatch.setenv("FCP_FFMPEG", str(_fake_ffmpeg(tmp_path, pid_file, 4 << 20)))
    monkeypatch.setattr(ff, "MAX_FRAME_BYTES", 1000)
    started = time.monotonic()
    with pytest.raises(FcpAssistError, match="大きすぎ"):
        ff.grab_frame(tmp_path / "x.mp4", 1.0, width=640, timeout_s=20)
    assert time.monotonic() - started < 5  # 見張り役の期限 (20 秒) を待たない
    assert not _is_running(int(pid_file.read_text()))


@pytest.mark.parametrize("kind", ["motion", "audio"])
def test_error_while_analyzing_stops_ffmpeg_right_away(projects_dir, tmp_path, monkeypatch, kind):
    import time

    from fcp_assist_mcp.analysis import peaks

    name = "x.mp4" if kind == "motion" else "x.wav"
    (projects_dir / name).write_bytes(b"\0" * 16)
    pid_file = tmp_path / "pid"
    monkeypatch.setenv("FCP_FFMPEG", str(_fake_ffmpeg(tmp_path, pid_file, 4 << 20)))

    def boom(self, chunk):
        raise RuntimeError("途中で失敗")

    builder = motion.MotionBuilder if kind == "motion" else peaks.EnvelopeBuilder
    monkeypatch.setattr(builder, "feed", boom)
    analyze = service.analyze_motion_file if kind == "motion" else service.analyze_audio_peaks_file
    started = time.monotonic()
    with pytest.raises(RuntimeError) as excinfo:
        analyze(name)
    # 例外 (と、その中の呼び出し履歴) が残っている間でも、ffmpeg はもう終わっている
    assert excinfo.value is not None
    assert time.monotonic() - started < 5
    assert not _is_running(int(pid_file.read_text()))
