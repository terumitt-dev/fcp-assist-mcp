"""MCP ツールの中身。パス制限・読み込み・書き出しをここで束ねる (MCP に依存しない)。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .analysis import peaks
from .analysis.ffmpeg import SAMPLE_RATE, stream_pcm
from .errors import FcpAssistError
from .fcpxml import document, markers, reader, slowmo
from .fcpxml.timecode import parse_user_time
from .security import (
    allowed_root,
    media_roots,
    rel_to_root,
    resolve_fcpxml_file,
    resolve_media_file,
    unique_output_path,
    write_new_file,
)


def read_timeline_file(path: str) -> dict[str, Any]:
    """FCPXML を読んで構造を返す。ファイルは変更しない。"""
    root_dir = allowed_root()
    file_path, _ = resolve_fcpxml_file(path, root_dir)
    doc = document.load(file_path)
    result = reader.read_timeline(doc.root, doc.version)
    result["file"] = rel_to_root(file_path, root_dir)
    return result


def add_markers_file(
    path: str, marker_inputs: list[dict[str, Any]], project: str | None = None
) -> dict[str, Any]:
    """FCPXML にマーカーを追加し、新しいファイルとして保存する。元のファイルは変更しない。"""
    root_dir = allowed_root()
    file_path, source = resolve_fcpxml_file(path, root_dir)

    specs: list[markers.MarkerSpec] = []
    for number, item in enumerate(marker_inputs, start=1):
        if not isinstance(item, dict):
            raise FcpAssistError(
                f"{number} 件目: マーカーの形式が不正です。",
                hint='各マーカーは {"time": ..., "label": ...} の形で指定してください。',
            )
        try:
            time = parse_user_time(item["time"])
            label = item["label"]
            duration_text = item.get("duration")
        except KeyError as exc:
            raise FcpAssistError(
                f"{number} 件目: {exc.args[0]} が指定されていません。",
                hint='各マーカーは {"time": ..., "label": ...} の形で指定してください。',
            ) from None
        duration = parse_user_time(duration_text) if duration_text is not None else None
        specs.append(markers.MarkerSpec(time=time, label=label, duration=duration))

    doc = document.load(file_path)
    placed = markers.add_markers(doc.root, specs, project)
    data = document.dump(doc)

    # 出力の権限は元ファイルに合わせる (実行権限は付けない)
    mode = file_path.stat().st_mode & 0o666
    saved: Path | None = None
    for candidate in unique_output_path(source, "markers"):
        try:
            write_new_file(candidate, data, mode)
        except FileExistsError:
            continue
        except OSError:
            raise FcpAssistError(
                "出力ファイルを保存できませんでした。",
                hint="保存先のフォルダの書き込み権限と空き容量を確認してください。",
            ) from None
        saved = candidate
        break
    if saved is None:
        raise FcpAssistError(
            "出力ファイル名の空きが見つかりません。",
            hint="フォルダ内の古い出力ファイル (*.markers*.fcpxml) を整理してください。",
        )
    return {
        "output": rel_to_root(saved, root_dir),
        "added": len(placed),
        "markers": placed,
        "note": (
            "元のファイルは変更していません。"
            "FCP で取り込む前に、プロジェクトのバックアップを取ってください。"
        ),
    }


def analyze_audio_peaks_file(
    path: str,
    *,
    genre: str = "softball",
    threshold_db: float | None = None,
    min_separation_s: float | None = None,
    max_candidates: int | None = None,
    start_s: float | None = None,
    duration_s: float | None = None,
) -> dict[str, Any]:
    """動画の音のピーク (打球音や歓声) を見つけて、候補区間を返す。動画は変更しない。

    返す時刻は動画の先頭からの秒 (タイムライン上の時刻ではない)。
    """
    if start_s is not None and start_s < 0:
        raise FcpAssistError("start_s が負です。", hint="0 以上の秒数を指定してください。")
    if duration_s is not None and duration_s <= 0:
        raise FcpAssistError("duration_s が 0 以下です。", hint="1 以上の秒数を指定してください。")

    params = peaks.get_params(
        genre,
        threshold_db=threshold_db,
        min_separation_s=min_separation_s,
        max_candidates=max_candidates,
    )
    media, display = resolve_media_file(path, media_roots())

    builder = peaks.EnvelopeBuilder()
    for chunk in stream_pcm(media, start=start_s, duration=duration_s):
        builder.feed(chunk)
    if builder.samples == 0:
        raise FcpAssistError(
            "音声を読み取れませんでした (指定した区間に音声がありません)。",
            hint="start_s と duration_s が動画の長さの範囲内か確認してください。",
        )
    analyzed_s = builder.samples / SAMPLE_RATE
    offset = start_s or 0.0
    found = peaks.detect_peaks(builder.finish(), params)

    ranked = sorted(range(len(found)), key=lambda i: -found[i]["score_db"])
    rank_of = {i: r for r, i in enumerate(ranked, start=1)}
    candidates = [
        {
            "rank": rank_of[i],
            "peak": f"{offset + c['peak_s']:.3f}",
            "start": f"{offset + c['start_s']:.3f}",
            "end": f"{offset + c['end_s']:.3f}",
            "score_db": round(c["score_db"], 1),
        }
        for i, c in enumerate(found)
    ]
    return {
        "media": display,
        "genre": genre,
        "analyzed": {"start": f"{offset:.3f}", "seconds": round(analyzed_s, 3)},
        "params": {
            "threshold_db": params.threshold_db,
            "min_separation_s": params.min_separation_s,
            "max_candidates": params.max_candidates,
        },
        "count": len(candidates),
        "candidates": candidates,
        "note": (
            "時刻は動画の先頭からの秒 (タイムライン上の時刻ではありません)。"
            "score_db は、周囲の音量よりどれだけ大きいか。rank は 1 が最も大きい。"
        ),
    }


def apply_slowmo_file(
    path: str,
    range_inputs: list[dict[str, Any]],
    project: str | None = None,
    *,
    default_speed_percent: float = 50,
    time_basis: str = "timeline",
    clip_index: int | None = None,
    frame_sampling: str = slowmo.DEFAULT_FRAME_SAMPLING,
) -> dict[str, Any]:
    """指定した範囲にスロー再生を付けて、新しい FCPXML として保存する。元のファイルは変更しない。"""
    root_dir = allowed_root()
    file_path, source = resolve_fcpxml_file(path, root_dir)

    specs: list[slowmo.SlowSpec] = []
    for number, item in enumerate(range_inputs, start=1):
        if not isinstance(item, dict):
            raise FcpAssistError(
                f"{number} 件目: 範囲の形式が不正です。",
                hint='各範囲は {"start": ..., "end": ...} の形で指定してください。',
            )
        try:
            start = parse_user_time(item["start"])
            end = parse_user_time(item["end"])
        except KeyError as exc:
            raise FcpAssistError(
                f"{number} 件目: {exc.args[0]} が指定されていません。",
                hint='各範囲は {"start": ..., "end": ...} の形で指定してください。',
            ) from None
        percent = item.get("speed_percent")
        speed = slowmo.speed_from_percent(default_speed_percent if percent is None else percent)
        specs.append(slowmo.SlowSpec(start=start, end=end, speed=speed))

    doc = document.load(file_path)
    before = reader.read_timeline(doc.root, doc.version)["projects"]
    placed = slowmo.apply_slowmo(
        doc.root,
        specs,
        project,
        time_basis=time_basis,
        clip_index=clip_index,
        frame_sampling=frame_sampling,
    )
    after = reader.read_timeline(doc.root, doc.version)["projects"]
    data = document.dump(doc)

    mode = file_path.stat().st_mode & 0o666
    saved: Path | None = None
    for candidate in unique_output_path(source, "slowmo"):
        try:
            write_new_file(candidate, data, mode)
        except FileExistsError:
            continue
        except OSError:
            raise FcpAssistError(
                "出力ファイルを保存できませんでした。",
                hint="保存先のフォルダの書き込み権限と空き容量を確認してください。",
            ) from None
        saved = candidate
        break
    if saved is None:
        raise FcpAssistError(
            "出力ファイル名の空きが見つかりません。",
            hint="フォルダ内の古い出力ファイル (*.slowmo*.fcpxml) を整理してください。",
        )
    seconds_before = _project_seconds(before, project)
    seconds_after = _project_seconds(after, project)
    return {
        "output": rel_to_root(saved, root_dir),
        "ranges": placed,
        "duration_before_seconds": seconds_before,
        "duration_after_seconds": seconds_after,
        "note": (
            "元のファイルは変更していません。FCP で取り込む前に、バックアップを取ってください。"
            "スローの範囲は、速度に合わせてフレーム単位に調整しています "
            "(source_range が実際の範囲)。"
        ),
    }


def _project_seconds(projects: list[dict[str, Any]], name: str | None) -> float | None:
    for entry in projects:
        if name is None or entry["name"] == name:
            return entry["duration"]["seconds"] if entry.get("duration") else None
    return None
