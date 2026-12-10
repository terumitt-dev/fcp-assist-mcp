"""ピーク検出の本体 (ffmpeg なしで動く)。"""

import numpy as np
import pytest
from audio_helpers import synth

from fcp_assist_mcp.analysis import peaks
from fcp_assist_mcp.errors import FcpAssistError


def _envelope(samples, chunk=None):
    builder = peaks.EnvelopeBuilder()
    data = samples.tobytes()
    if chunk is None:
        builder.feed(data)
    else:
        for i in range(0, len(data), chunk):
            builder.feed(data[i : i + chunk])
    return builder.finish()


def _detect(samples, **overrides):
    params = peaks.get_params("softball", **overrides)
    return peaks.detect_peaks(_envelope(samples), params)


def test_finds_impacts_and_cheer_at_the_right_times():
    found = _detect(synth())
    times = [c["peak_s"] for c in found]
    assert len(found) == 3
    assert any(abs(t - 12.0) < 0.05 for t in times)
    assert any(abs(t - 40.0) < 0.05 for t in times)
    assert any(50.0 <= t <= 56.0 for t in times)  # 歓声


def test_stronger_sound_gets_higher_score():
    found = {round(c["peak_s"]): c["score_db"] for c in _detect(synth())}
    assert found[12] > found[40]


def test_background_noise_alone_gives_no_candidates():
    assert _detect(synth(impacts=(), cheer=None)) == []


def test_silence_does_not_break_or_give_candidates():
    assert _detect(np.zeros(16000 * 30, dtype="<i2")) == []


def test_very_short_audio_is_handled():
    assert _detect(np.zeros(10, dtype="<i2")) == []
    assert _detect(np.zeros(0, dtype="<i2")) == []


def test_threshold_controls_how_many_are_found():
    # 合成音声のスコアは、打球音 12 秒が約 32.5dB、40 秒が約 25.8dB、歓声が約 24.3dB
    assert len(_detect(synth(), threshold_db=30)) == 1  # 一番強い打球音だけ
    assert len(_detect(synth(), threshold_db=5)) >= 3


def test_nearby_peaks_keep_only_the_stronger_one():
    samples = synth(impacts=((12.0, 0.8), (13.0, 0.3)), cheer=None)
    found = _detect(samples, min_separation_s=4.0)
    assert len(found) == 1
    assert abs(found[0]["peak_s"] - 12.0) < 0.05
    assert len(_detect(samples, min_separation_s=0.5)) == 2


def test_max_candidates_keeps_the_strongest():
    found = _detect(synth(), max_candidates=1)
    assert len(found) == 1
    assert abs(found[0]["peak_s"] - 12.0) < 0.05


def test_section_contains_the_peak_and_respects_extent_limits():
    for c in _detect(synth()):
        assert c["start_s"] <= c["peak_s"] < c["end_s"]
        assert c["peak_s"] - c["start_s"] <= 3.0 + 0.011
        assert c["end_s"] - c["peak_s"] <= 6.0 + 0.011


def test_envelope_is_the_same_whatever_the_chunk_size():
    samples = synth(seconds=20, impacts=((5.0, 0.8),), cheer=None)
    whole = _envelope(samples)
    for chunk in (1, 3, 1001, 4096, 33333):  # 奇数バイトの切れ目や、10ms に満たない切れ目も
        np.testing.assert_allclose(_envelope(samples, chunk), whole, atol=1e-4)


def test_unknown_genre_is_refused_with_options():
    with pytest.raises(FcpAssistError, match="softball"):
        peaks.get_params("curling")


def test_overrides_with_none_keep_the_preset():
    assert peaks.get_params("softball", threshold_db=None) == peaks.PRESETS["softball"]


def test_baseline_window_is_about_five_seconds_each_side():
    """「いつもの音量」は、前後 5 秒ずつ (合計 10 秒) の中央値。説明と実装を一致させておく。"""
    hop = peaks.HOP_S
    env = np.zeros(int(60 / hop), dtype=np.float32)
    env[int(30 / hop) :] = 40.0  # 30 秒で音量が 0dB から 40dB へ段差
    base = peaks.baseline_db(env, 10.0)
    assert base[int(24 / hop)] == pytest.approx(0.0)  # 6 秒手前 (窓の外) は影響されない
    assert base[int(36 / hop)] == pytest.approx(40.0)
