"""見せ場の候補の範囲だけを残した、粗編集のプロジェクトを作る (P4)。

元のプロジェクトのタイムラインから、指定した範囲を時間順に切り出して、つなげた新しい
プロジェクトにする。

    元:   [ クリップA          ][ クリップB              ]
             ^^^^^         ^^^^^^^^^^        ^^^^       (残す範囲)
    後:   [A の一部][A の一部][B の一部][B の一部]

- クリップの中身 (素材、音声、エフェクト) はそのまま複製し、使う範囲 (start と duration) と
  置く位置 (offset) だけを変える。音声と映像は同じクリップの中にあるので、ずれない。
- クリップの中の時刻 (マーカー、キーフレームなど) は素材の時間で書かれているので、変えずに済む。
  範囲の外になるマーカーは外す。
- 時間はすべて分数 (Fraction) で計算し、境界はフレームに揃える。
- 対応していない構造 (速度変更したクリップ、オーディション) にかかる範囲は、理由つきで拒否する。
  トランジションと、範囲からはみ出す接続クリップ (字幕、BGM など) は外し、結果に一覧で返す。
"""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET  # noqa: S405
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from ..errors import FcpAssistError
from .timecode import format_time, format_time_on_grid, parse_time, snap_to_frame
from .timeline import (
    MARKER_TAGS,
    SequenceInfo,
    has_time_remap,
    is_connected,
    item_duration,
    media_time_origin,
    pick_sequence,
)

MAX_RANGES_PER_CALL = 500
MAX_PAD = Fraction(60)  # 前後の余白の上限 (秒)
# 範囲を持つ (start と duration で区間を表す) マーカー類。範囲に合わせて切り詰める。
_RANGED_MARKER_TAGS = frozenset({"keyword", "rating", "analysis-marker"})
# クリップの子要素で、接続されたもの (lane 属性と offset で位置を持つ)。範囲に収まるものだけ残す。
# lane の無い子要素は、接続クリップではなく、そのクリップ自身の中身 (複合クリップや clip の
# 映像・音声、ストーリーライン) なので、そのまま残す (外すと、クリップが空になる)。
_CONNECTED_TAGS = frozenset(
    {
        "asset-clip",
        "clip",
        "video",
        "audio",
        "title",
        "ref-clip",
        "mc-clip",
        "sync-clip",
        "gap",
        "caption",
        "audition",
        "live-drawing",
    }
)


@dataclass(frozen=True)
class CutRange:
    """残したい範囲。start / end は、タイムライン先頭からの時間か、素材の時間。"""

    start: Fraction
    end: Fraction


def build_rough_cut(
    root: ET.Element,
    ranges: list[CutRange],
    project_name: str | None = None,
    *,
    pad_before: Fraction = Fraction(1),
    pad_after: Fraction = Fraction(1),
    time_basis: str = "timeline",
    clip_index: int | None = None,
    new_name: str | None = None,
) -> dict[str, Any]:
    """root (FCPXML) の対象プロジェクトを、範囲だけをつないだ新しいプロジェクトに置き換える。

    root は呼び出し側が読み込んだ複製。1 件でも失敗したら例外にし、呼び出し側は保存しない。
    出力のファイルには、新しいプロジェクトだけを残す (取り込んだときに元のプロジェクトが
    二重にならないように)。
    """
    if not ranges:
        raise FcpAssistError("残す範囲がありません。", hint="ranges を 1 件以上指定してください。")
    if len(ranges) > MAX_RANGES_PER_CALL:
        raise FcpAssistError(
            f"範囲が多すぎます ({len(ranges)} 件)。",
            hint=f"1 回あたり {MAX_RANGES_PER_CALL} 件までです。",
        )
    if not (0 <= pad_before <= MAX_PAD and 0 <= pad_after <= MAX_PAD):
        raise FcpAssistError(
            "前後の余白が範囲外です。", hint=f"0〜{MAX_PAD} 秒で指定してください。"
        )
    if time_basis not in ("timeline", "media"):
        raise FcpAssistError(
            f"time_basis が不正です: {time_basis!r}",
            hint='"timeline" か "media" を指定してください。',
        )

    seq = pick_sequence(root, project_name)
    windows = plan_windows(root, seq, ranges, pad_before, pad_after, time_basis, clip_index)

    new_spine = ET.Element("spine")
    pieces_info: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    cursor = Fraction(0)  # 新しいタイムラインでの位置 (先頭からの時間)
    items = [c for c in seq.spine if c.tag != "transition"]
    taken_ids = {e.get("id") for e in root.iter() if e.get("id")}  # 文書で使われている ID
    placed_ids: set[str] = set()  # 新しい spine に置いた ID
    for number, (t0, t1) in enumerate(windows, start=1):
        a, b = seq.tc_start + t0, seq.tc_start + t1
        new_start = cursor
        for item in items:
            offset = parse_time(item.get("offset", "0s"))
            if offset >= b:  # 映像はこの範囲より後ろ (J カットの音声だけが入ることはある)
                _refuse_audio_only(root, item, offset, a, b, t0, t1)
                continue
            duration = item_duration(root, item)
            lo, hi = max(a, offset), min(b, offset + duration)
            if lo >= hi:
                _refuse_audio_only(root, item, offset, a, b, t0, t1)
                continue
            if lo == offset and hi == offset + duration and has_time_remap(item):
                # 速度を変えたクリップも、丸ごと使うなら置く位置を変えるだけで済む
                # (中の時間を換算しないので、ずれない)
                piece = copy.deepcopy(item)
                piece.set("offset", format_time_on_grid(seq.tc_start + cursor, seq.timebase))
                # 音声のはみ出しは、残す範囲の中までにする (_trim と同じ)
                start = parse_time(item.get("start", "0s"))
                allowed = (start - (lo - a), start + duration + (b - hi))
                _fit_audio(piece, start, duration, allowed[0], allowed[1], seq.timebase)
                # 接続クリップのはみ出しも、_trim と同じに外して報告する。
                # マーカーは外さない (クリップを丸ごと使うので、元のまま残す)
                kept_part = (start, start + duration)
                _prune_children(
                    root, piece, item, kept_part, allowed, seq.timebase, dropped, keep_markers=True
                )
            else:
                _check_supported(item, t0, t1)
                piece = _trim(
                    root,
                    item,
                    offset,
                    duration,
                    (lo, hi),
                    (a, b),
                    seq.tc_start + cursor,
                    seq,
                    dropped,
                )
            _make_style_ids_unique(piece, taken_ids, placed_ids)
            new_spine.append(piece)
            cursor += hi - lo
        if cursor == new_start:  # 範囲がタイムラインの外 (クリップが無い)
            raise FcpAssistError(
                f"{format_time(t0)}〜{format_time(t1)} の範囲にクリップがありません。",
                hint=f"範囲は 0 〜 {format_time(seq.duration)} です (fcp_read_timeline で確認)。",
            )
        pieces_info.append(
            {
                "number": number,
                "source_start": round(float(t0), 3),
                "source_end": round(float(t1), 3),
                "new_start": round(float(new_start), 3),
                "new_end": round(float(cursor), 3),
            }
        )

    transitions = sum(1 for c in seq.spine if c.tag == "transition")
    name = new_name or f"{seq.project_name} 粗編集"
    _replace_project(root, seq, new_spine, cursor, name)
    return {
        "project": name,
        "ranges": pieces_info,
        "duration_seconds": round(float(cursor), 3),
        "source_duration_seconds": round(float(seq.duration), 3),
        "removed_transitions": transitions,
        "removed_connected": dropped,
    }


def plan_windows(
    root: ET.Element,
    seq: SequenceInfo,
    ranges: list[CutRange],
    pad_before: Fraction,
    pad_after: Fraction,
    time_basis: str,
    clip_index: int | None,
) -> list[tuple[Fraction, Fraction]]:
    """範囲を、タイムライン先頭からのフレーム境界の (開始, 終わり) にし、重なりをまとめる。"""
    fd = seq.frame_duration
    shift = Fraction(0)
    lower, upper = Fraction(0), seq.duration
    if time_basis == "media":
        children = list(seq.spine)
        if clip_index is None:
            raise FcpAssistError(
                "time_basis が media のときは、clip_index が必要です。",
                hint="fcp_read_timeline の index (spine 直下の位置) を指定してください。",
            )
        if not 0 <= clip_index < len(children) or children[clip_index].tag == "transition":
            raise FcpAssistError(f"clip_index {clip_index} にクリップがありません。")
        clip = children[clip_index]
        if has_time_remap(clip):
            raise FcpAssistError(
                "速度変更されたクリップは、素材の時間からの換算ができません。",
                hint='time_basis を "timeline" にして、タイムラインの時刻で指定してください。',
            )
        # 動画ファイルの先頭からの秒 s は、素材の時間では origin + s (素材の開始タイムコード)。
        # それがタイムラインでは (offset - tcStart) + (origin + s - start)
        origin = media_time_origin(root, clip)
        shift = parse_time(clip.get("offset", "0s")) - seq.tc_start
        shift += origin - parse_time(clip.get("start", "0s"))
        # このクリップで使われている部分の外は、タイムラインでは別のクリップの上になる。
        # 別の素材を切り出さないよう、範囲 (余白を含む) をこのクリップの中に収める。
        lower = parse_time(clip.get("offset", "0s")) - seq.tc_start
        upper = lower + item_duration(root, clip)

    windows: list[tuple[Fraction, Fraction]] = []
    for number, item in enumerate(ranges, start=1):
        if item.end <= item.start:
            raise FcpAssistError(
                f"{number} 件目: 終わりが開始より後ではありません。",
                hint="end を start より大きくしてください。",
            )
        start = max(lower, item.start + shift - pad_before)
        end = min(upper, item.end + shift + pad_after)
        if end <= start:
            if time_basis == "media":
                used0, used1 = lower - shift, upper - shift
                raise FcpAssistError(
                    f"{number} 件目: 指定した素材の範囲は、このクリップで使われている範囲"
                    f" ({float(used0):g}〜{float(used1):g} 秒) の外です。",
                    hint="clip_index が、分析した動画のクリップを指しているか確認してください。",
                )
            raise FcpAssistError(
                f"{number} 件目: 範囲がタイムラインの外です。",
                hint=f"範囲は 0 〜 {float(seq.duration):g} 秒です (fcp_read_timeline で確認)。",
            )
        t0 = snap_to_frame(start, fd)
        t1 = -snap_to_frame(-end, fd)  # 切り上げ (範囲を削らない)
        windows.append((max(t0, snap_to_frame(lower, fd)), min(t1, upper)))

    windows.sort()
    merged: list[tuple[Fraction, Fraction]] = []
    for t0, t1 in windows:
        if merged and t0 <= merged[-1][1]:  # 重なる・接する範囲は 1 つにする
            merged[-1] = (merged[-1][0], max(merged[-1][1], t1))
        else:
            merged.append((t0, t1))
    return merged


def _refuse_audio_only(
    root: ET.Element,
    item: ET.Element,
    offset: Fraction,
    a: Fraction,
    b: Fraction,
    t0: Fraction,
    t1: Fraction,
) -> None:
    """映像は範囲の外でも、J/L カットの音声だけが範囲に入るクリップを断る。

    映像の無い部分だけを残すことはできず、外すとその範囲で聞こえていた音声が消える。
    黙って消さないよう、未対応としてエラーにする。
    """
    a_start_text = item.get("audioStart")
    a_dur_text = item.get("audioDuration")
    if a_start_text is None and a_dur_text is None:
        return
    start = parse_time(item.get("start", "0s"))
    a0 = parse_time(a_start_text) if a_start_text is not None else start
    a1 = a0 + (parse_time(a_dur_text) if a_dur_text is not None else item_duration(root, item))
    # 音声の範囲を、タイムラインの時刻に直す
    audio_lo, audio_hi = offset + (a0 - start), offset + (a1 - start)
    if audio_lo < b and a < audio_hi:
        raise FcpAssistError(
            f"{float(t0):g}〜{float(t1):g} 秒の範囲に、映像は範囲の外で、音声だけが入るクリップ"
            f"「{item.get('name', '')}」があります (J/L カット。未対応)。",
            hint=(
                "そのまま切り出すと、その音声が消えます。範囲を広げてクリップの映像を含めるか、"
                "FCP で音声のずらしを戻してから書き出してください。"
            ),
        )


def _check_supported(item: ET.Element, t0: Fraction, t1: Fraction) -> None:
    where = f"{float(t0):g}〜{float(t1):g} 秒の範囲"
    name = item.get("name", "")
    if has_time_remap(item):
        raise FcpAssistError(
            f"{where}に、速度を変えたクリップ「{name}」があります (未対応)。",
            hint="速度変更のないクリップの範囲か、クリップ全体を含む範囲を指定してください。",
        )
    if item.tag == "audition":
        raise FcpAssistError(
            f"{where}に、オーディション「{name}」があります (未対応)。",
            hint="FCP でオーディションを確定してから書き出してください。",
        )


def _trim(
    root: ET.Element,
    item: ET.Element,
    offset: Fraction,
    duration: Fraction,
    kept: tuple[Fraction, Fraction],
    window: tuple[Fraction, Fraction],
    new_offset: Fraction,
    seq: SequenceInfo,
    dropped: list[dict[str, Any]],
) -> ET.Element:
    """item の、タイムラインの [lo, hi) の部分を複製し、new_offset に置く。

    window は、この部分を含む、残す範囲 (タイムラインの時刻)。
    """
    lo, hi = kept
    grid = seq.timebase
    source_start = parse_time(item.get("start", "0s"))
    start = source_start + (lo - offset)  # クリップの中の時間 (素材の時間) での開始
    end = start + (hi - lo)

    piece = copy.deepcopy(item)
    piece.set("offset", format_time_on_grid(new_offset, grid))
    piece.set("start", format_time_on_grid(start, grid))
    piece.set("duration", format_time_on_grid(hi - lo, grid))
    # 残す範囲を、クリップの中の時間に直したもの。音声と接続クリップは、この中でだけ
    # 映像の前後にはみ出してよい
    allowed = (start - (lo - window[0]), end + (window[1] - hi))
    _fit_audio(piece, source_start, duration, allowed[0], allowed[1], grid)
    _prune_children(root, piece, item, (start, end), allowed, grid, dropped)
    return piece


def _prune_children(
    root: ET.Element,
    piece: ET.Element,
    item: ET.Element,
    kept: tuple[Fraction, Fraction],
    allowed: tuple[Fraction, Fraction],
    grid: int,
    dropped: list[dict[str, Any]],
    *,
    keep_markers: bool = False,
) -> None:
    """複製したクリップ (piece) の子を、残す部分に合わせる。

    kept はクリップ自身の残す部分、allowed は残す範囲 (どちらもクリップの中の時間)。
    マーカーは kept の中のものだけを残す。接続クリップ (字幕や BGM) は、allowed の中に
    収まるものだけを残し (親の端をまたいでもよい)、その音声も allowed の中までにする。
    はみ出すものを残すと、除いた区間の映像や音声が、新しいタイムラインで別のカットに重なる。
    接続クリップがさらに接続クリップを持つときは、同じ判定を入れ子の中にも行う。
    keep_markers が真なら、マーカーはすべて残す (クリップを丸ごと使うとき)。
    """
    start, end = kept
    for child in list(piece):
        if child.tag in MARKER_TAGS:
            if not keep_markers:
                _keep_marker(piece, child, start, end, grid)
        elif not is_connected(child):
            continue  # クリップ自身の中身 (接続クリップではない)
        elif child.tag in _CONNECTED_TAGS:
            c_off = parse_time(child.get("offset", "0s"))
            c_dur = item_duration(root, child)
            if not (allowed[0] <= c_off and c_off + c_dur <= allowed[1]):
                piece.remove(child)
                _note_dropped(dropped, child, item, "残す範囲からはみ出すため")
                continue
            # 接続クリップの J/L カットの音声も、残す範囲の中までにする
            # (接続クリップの中の時間 = c_start + (親の中の時間 - c_off))
            c_start = parse_time(child.get("start", "0s"))
            c_allowed = (c_start + (allowed[0] - c_off), c_start + (allowed[1] - c_off))
            _fit_audio(child, c_start, c_dur, c_allowed[0], c_allowed[1], grid)
            # 接続クリップの接続クリップ (入れ子) も、残す範囲で判定する。
            # 接続クリップ自身は丸ごと残すので、そのマーカーは外さない
            _prune_children(
                root,
                child,
                child,
                (c_start, c_start + c_dur),
                c_allowed,
                grid,
                dropped,
                keep_markers=True,
            )
        elif (
            child.tag == "spine"
        ):  # 接続したストーリーライン (lane 付きの、複数のクリップのまとまり)
            piece.remove(child)
            _note_dropped(dropped, child, item, "接続したストーリーラインは未対応のため")
    if len(piece) == 0:  # 見た目の整形: 子要素がすべて外れたら、空の要素にする
        piece.text = None


def _fit_audio(
    piece: ET.Element,
    source_start: Fraction,
    duration: Fraction,
    allowed_start: Fraction,
    allowed_end: Fraction,
    grid: int,
) -> None:
    """J/L カット (音声だけ前後にずらした編集) の音声の範囲を、残す範囲の中に収める。

    audioStart / audioDuration は、映像の start / duration とは別の、音声の使う範囲
    (クリップの中の時間)。音声が、残す範囲 (allowed_start〜allowed_end) の外にはみ出すと、
    除いた区間の音声が、新しいタイムラインで隣の範囲に重なって聞こえる。そこで範囲の端で切る。
    同じ範囲の中で隣り合うクリップどうしの J/L カットは、元のまま残る。
    """
    a_start_text = piece.get("audioStart")
    a_dur_text = piece.get("audioDuration")
    if a_start_text is None and a_dur_text is None:
        return
    a0 = parse_time(a_start_text) if a_start_text is not None else source_start
    a1 = a0 + (parse_time(a_dur_text) if a_dur_text is not None else duration)
    a0, a1 = max(a0, allowed_start), min(a1, allowed_end)
    if a1 <= a0:
        raise FcpAssistError(
            f"クリップ「{piece.get('name', '')}」の残す範囲に、音声がありません"
            " (音声だけ短くした編集のため)。未対応です。",
            hint="音声のある部分を含む範囲を指定するか、FCP で音声の範囲を戻してください。",
        )
    piece.set("audioStart", format_time_on_grid(a0, grid))
    piece.set("audioDuration", format_time_on_grid(a1 - a0, grid))


def _make_style_ids_unique(piece: ET.Element, taken: set[str | None], placed: set[str]) -> None:
    """タイトルの文字スタイルの ID (text-style-def/@id) を、出力の中で一意にする。

    同じタイトルを複数に分けると、複製した定義の ID が重なる (DTD では ID は文書内で一意)。
    2 つめ以降の複製は新しい ID に付け直し、同じ複製の中の参照 (text-style/@ref) も直す。
    """
    renamed: dict[str, str] = {}
    for definition in piece.iter("text-style-def"):
        old_id = definition.get("id")
        if not old_id:
            continue
        if old_id in placed:
            n = 2
            while f"{old_id}-{n}" in taken or f"{old_id}-{n}" in placed:
                n += 1
            new_id = f"{old_id}-{n}"
            definition.set("id", new_id)
            renamed[old_id] = new_id
            placed.add(new_id)
        else:
            placed.add(old_id)
    if renamed:
        for style in piece.iter("text-style"):
            ref = style.get("ref")
            if ref in renamed:
                style.set("ref", renamed[ref])


def _keep_marker(
    parent: ET.Element, marker: ET.Element, start: Fraction, end: Fraction, grid: int
) -> None:
    m_text = marker.get("start")
    if m_text is None:
        return
    m_start = parse_time(m_text)
    if marker.tag in _RANGED_MARKER_TAGS and marker.get("duration") is not None:
        m_end = m_start + parse_time(marker.get("duration", "0s"))
        lo, hi = max(m_start, start), min(m_end, end)
        if lo >= hi:
            parent.remove(marker)
            return
        marker.set("start", format_time_on_grid(lo, grid))
        marker.set("duration", format_time_on_grid(hi - lo, grid))
        return
    if not start <= m_start < end:
        parent.remove(marker)


def _note_dropped(
    dropped: list[dict[str, Any]], child: ET.Element, item: ET.Element, reason: str
) -> None:
    entry = {
        "kind": child.tag,
        "name": child.get("name", ""),
        "parent": item.get("name", ""),
        "reason": reason,
    }
    if entry not in dropped:
        dropped.append(entry)


def _replace_project(
    root: ET.Element, seq: SequenceInfo, spine: ET.Element, duration: Fraction, name: str
) -> None:
    """対象のプロジェクトを新しいものに置き換え、ほかのプロジェクトは出力から外す。"""
    old_spine = seq.spine
    spine.text = old_spine.text
    spine.tail = old_spine.tail
    children = list(spine)
    if children:  # 見た目の整形 (意味は変わらない): 元の字下げにそろえる
        inner = old_spine[0].tail if len(old_spine) else old_spine.text
        for child in children:
            child.tail = inner
        children[-1].tail = old_spine[-1].tail if len(old_spine) else old_spine.text
    index = list(seq.element).index(old_spine)
    seq.element.remove(old_spine)
    seq.element.insert(index, spine)
    seq.element.set("duration", format_time_on_grid(duration, seq.timebase))

    target = None
    # 先に一覧にしてから外す (たどっている途中で木を変えない)
    found = [
        (parent, child) for parent in root.iter() for child in parent if child.tag == "project"
    ]
    for parent, child in found:
        if child.find("sequence") is seq.element:
            target = child
        else:
            parent.remove(child)
    # 元のプロジェクトだけが入っていたイベントは、空になるので外す
    # (取り込みで空のイベントを作らない)
    for parent, child in found:
        if (
            child is target
            or parent.tag != "event"
            or len(parent)
            or parent is _parent_of(root, target)
        ):
            continue
        owner = _parent_of(root, parent)
        if owner is not None:
            owner.remove(parent)
    if target is None:  # pragma: no cover (pick_sequence が見つけたプロジェクトは必ずある)
        raise FcpAssistError("プロジェクトが見つかりません。")
    target.set("name", name)
    # 元のプロジェクトと同じものだと FCP に思われないよう、識別子は外す
    for key in ("uid", "id"):
        target.attrib.pop(key, None)


def _parent_of(root: ET.Element, element: ET.Element | None) -> ET.Element | None:
    if element is None:
        return None
    return next((p for p in root.iter() if any(c is element for c in p)), None)
