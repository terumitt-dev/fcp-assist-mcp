"""FCPXML を読んで、構造 (クリップ、長さ、マーカー) の一覧にする。"""

from __future__ import annotations

import xml.etree.ElementTree as ET  # noqa: S405
from fractions import Fraction
from typing import Any

from ..errors import FcpAssistError
from .timecode import format_time, parse_time, to_seconds
from .timeline import MARKABLE_TAGS, SequenceInfo, has_time_remap, is_connected, list_sequences

_MARKER_KINDS = ("marker", "chapter-marker")


def _time_or_none(text: str | None) -> Fraction | None:
    if text is None:
        return None
    try:
        return parse_time(text)
    except FcpAssistError:
        return None


def _describe_time(value: Fraction | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {"time": format_time(value), "seconds": to_seconds(value)}


def _marker_summary(
    marker: ET.Element, item_offset: Fraction | None, item_start: Fraction, tc_start: Fraction
) -> dict[str, Any]:
    start = _time_or_none(marker.get("start"))
    summary: dict[str, Any] = {
        "kind": marker.tag,
        "label": marker.get("value", ""),
        "start": marker.get("start"),
    }
    if marker.get("duration") is not None:
        summary["duration"] = marker.get("duration")
    if marker.get("note"):
        summary["note"] = marker.get("note")
    if marker.get("completed") is not None:
        summary["completed"] = marker.get("completed")
    if start is not None and item_offset is not None:
        timeline = item_offset + (start - item_start) - tc_start
        summary["timeline_time"] = _describe_time(timeline)
    return summary


_CHILD_CLIP_TAGS = MARKABLE_TAGS | {"audition"}
_MAX_CONNECTED_DEPTH = 3


def _item_summary(
    item: ET.Element,
    seq: SequenceInfo,
    abs_offset: Fraction | None,
    depth: int = 0,
) -> dict[str, Any]:
    """クリップ 1 つの要約。abs_offset は、このクリップの開始位置 (開始タイムコードを含む)。"""
    duration = _time_or_none(item.get("duration"))
    start = _time_or_none(item.get("start")) or Fraction(0)
    summary: dict[str, Any] = {
        "kind": item.tag,
        "name": item.get("name", ""),
        "timeline_start": _describe_time(
            abs_offset - seq.tc_start if abs_offset is not None else None
        ),
        "duration": _describe_time(duration),
        "source_start": item.get("start"),
        "markers": [
            _marker_summary(m, abs_offset, start, seq.tc_start)
            for m in item
            if m.tag in _MARKER_KINDS
        ],
    }
    if item.get("ref"):
        summary["ref"] = item.get("ref")
    if has_time_remap(item):
        summary["has_time_remap"] = True

    # 接続クリップ (クリップの上下に重ねたクリップ)。位置は親クリップの時間で書かれている。
    # lane の無い (または lane="0" の) 子要素は接続クリップではなく、
    # そのクリップ自身の中身 (clip の映像・音声など)。
    connected: list[dict[str, Any]] = []
    contents: list[dict[str, Any]] = []
    omitted: list[str] = []
    for child in item:
        if child.tag == "spine":
            omitted.append("nested spine (入れ子のストーリーライン)")
        elif child.tag in _CHILD_CLIP_TAGS:
            if depth >= _MAX_CONNECTED_DEPTH:
                omitted.append(f"{child.tag} (入れ子が深すぎるため)")
                continue
            child_offset = _time_or_none(child.get("offset"))
            child_abs = (
                abs_offset + (child_offset - start)
                if abs_offset is not None and child_offset is not None
                else None
            )
            entry = _item_summary(child, seq, child_abs, depth + 1)
            if not is_connected(child):
                contents.append(entry)
            else:
                entry["lane"] = child.get("lane")
                connected.append(entry)
    if connected:
        summary["connected_clips"] = connected
    if contents:
        summary["contents"] = contents
    if omitted:
        summary["omitted"] = omitted
    return summary


def read_timeline(root: ET.Element, version: str) -> dict[str, Any]:
    """FCPXML 全体の構造を、JSON にできる辞書で返す。"""
    resources = root.find("resources")
    formats: dict[str, Any] = {}
    assets: list[dict[str, Any]] = []
    if resources is not None:
        for fmt in resources.findall("format"):
            formats[fmt.get("id", "")] = {
                "name": fmt.get("name"),
                "frame_duration": fmt.get("frameDuration"),
                "width": fmt.get("width"),
                "height": fmt.get("height"),
            }
        for asset in resources.findall("asset"):
            assets.append(
                {
                    "id": asset.get("id"),
                    "name": asset.get("name"),
                    "duration": asset.get("duration"),
                    "has_video": asset.get("hasVideo") == "1",
                    "has_audio": asset.get("hasAudio") == "1",
                }
            )

    projects: list[dict[str, Any]] = []
    for seq in list_sequences(root):
        # index は spine 直下での位置 (transition も数える)。fcp_add_markers の clip_index と同じ。
        items = []
        for index, child in enumerate(seq.spine):
            if child.tag == "transition":
                continue
            entry = _item_summary(child, seq, _time_or_none(child.get("offset")))
            items.append({"index": index, **entry})
        projects.append(
            {
                "name": seq.project_name,
                "frame_duration": format_time(seq.frame_duration),
                "timecode_start": format_time(seq.tc_start),
                "duration": _describe_time(seq.duration),
                "items": items,
            }
        )
    return {
        "fcpxml_version": version,
        "projects": projects,
        "formats": formats,
        "assets": assets,
    }
