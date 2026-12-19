from __future__ import annotations

import json

import numpy as np
import pytest

from worker import landmarks
from worker.media import probe
from worker.pipeline import Options, PipelineError, build_avatar_pack, ping_pong, similarity_transform


def test_similarity_transform_recovers_rotation_and_scale():
    src = np.array([[0.0, 0.0], [10.0, 0.0], [5.0, 8.0]])
    ang, scale, t = np.radians(12), 1.7, np.array([3.0, -4.0])
    rot = np.array([[np.cos(ang), -np.sin(ang)], [np.sin(ang), np.cos(ang)]])
    dst = (scale * src @ rot.T) + t
    m = similarity_transform(src, dst)
    assert np.allclose(src @ m[:, :2].T + m[:, 2], dst, atol=1e-6)


def test_ping_pong_joins_seamlessly():
    assert ping_pong([1, 2, 3, 4]) == [1, 2, 3, 4, 3, 2]


def test_build_pack_from_synthetic_video(synthetic_video, tmp_path):
    from tests.tools.synthetic import SyntheticDetector

    landmarks.set_detector_factory(SyntheticDetector)
    try:
        messages = []
        result = build_avatar_pack(
            synthetic_video, tmp_path / "pack", tmp_path / "private", Options(max_patches=120),
            lambda p, m: messages.append((p, m)), work_root=tmp_path,
        )
    finally:
        landmarks.set_detector_factory(None)

    pack = tmp_path / "pack"
    manifest = json.loads((pack / "manifest.json").read_text())
    assert manifest["version"] == 1
    assert 20 <= result.patch_count <= 120
    assert len(manifest["items"]) == result.patch_count
    for name in manifest["sheets"]:
        assert (pack / name).exists()
    for loop in ("idle", "listen", "talk"):
        info = manifest["loops"][loop]
        assert len(info["m"]) == info["frames"]
        assert probe(pack / info["src"])["duration"] > 4
    # The calm stretch (40-50 s) should be chosen for the idle loop
    assert 39 <= result.idle_window[0] and result.idle_window[1] <= 51
    # The speaking loop has more head movement than the calm idle loop and lasts about 8 s
    assert result.talk_window != result.idle_window
    assert abs((result.talk_window[1] - result.talk_window[0]) - 8.0) < 0.1
    assert result.voice_sample and (tmp_path / "private" / "voice_sample.wav").exists()
    # Openness statistics are increasing and cover the item values
    oq = manifest["stats"]["open_q"]
    assert oq == sorted(oq)
    opens = [it[3] for it in manifest["items"]]
    assert min(opens) <= oq[5] and max(opens) >= oq[15]
    assert messages and messages[-1][0] >= 90
    # Still posture: a straight, steady, closed-mouth frame (the calm stretch, 40-50 s) and where the face is in it
    still = manifest["still"]
    assert (pack / still["src"]).exists() and len(still["m"]) == 6
    assert 39 <= still["t"] <= 51
    # Jaw glide: every mouth image records its upper lip, lower lip and chin heights, in that order, inside it;
    # opening the mouth lowers the lower lip and the chin
    for it in manifest["items"]:
        assert len(it) == 8 and 0 < it[5] < it[6] < it[7] < manifest["patch"]["h"]
    assert manifest["jaw"]["lower_lip"][0] > 0 and manifest["jaw"]["chin"][0] > 0


def test_rejects_short_video(tmp_path):
    from tests.tools.synthetic import make_video

    short = make_video(tmp_path / "short.mp4", seconds=10)
    with pytest.raises(PipelineError, match="too short"):
        build_avatar_pack(short, tmp_path / "pack", tmp_path / "private", Options(), lambda p, m: None,
                          work_root=tmp_path)


def test_color_match_uses_skin_not_open_mouth():
    import cv2
    import numpy as np

    from worker.pipeline import PatchGeometry, _masked_stats, color_match, skin_ring, soft_mask

    geo = PatchGeometry(x0=0, y0=0, w=120, h=90, mouth_cx=60, mouth_cy=40)
    mask = soft_mask(geo)
    patch = np.full((90, 120, 3), (90, 120, 170), np.uint8)          # skin, a little darker than the idle loop
    cv2.ellipse(patch, (60, 40), (22, 12), 0, 0, 360, (20, 15, 30), -1)  # dark open mouth
    ref_skin = np.full((90, 120, 3), (110, 140, 190), np.uint8)
    ref_mu, _ = _masked_stats(cv2.cvtColor(ref_skin, cv2.COLOR_BGR2LAB).astype(np.float32), skin_ring(mask))

    out = color_match(patch, mask, ref_mu)
    out_mu, _ = _masked_stats(cv2.cvtColor(out, cv2.COLOR_BGR2LAB).astype(np.float32), skin_ring(mask))
    assert np.abs(out_mu - ref_mu).max() < 3          # skin matches the idle loop
    assert out[40, 60].mean() < 70                    # the inside of the mouth stays dark
