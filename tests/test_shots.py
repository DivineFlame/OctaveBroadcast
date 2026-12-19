import numpy as np

from worker import landmarks as L
from worker.pipeline import Analysis, choose_shots, find_shots, longest_run

FPS = 25


def _analysis(segments):
    """segments: list of (seconds, eye_px, skin_L, open_range). Each segment is one clip, joined with a cut."""
    pts, opens, skins, change = [], [], [], []
    for k, (secs, eye, skin_l, (o_lo, o_hi)) in enumerate(segments):
        n = int(secs * FPS)
        for i in range(n):
            p = np.zeros((L.NUM_POINTS, 2), dtype=np.float32) + [300.0, 300.0]
            p[L.EYE_L_OUT] = [300 - eye / 2, 300]
            p[L.EYE_R_OUT] = [300 + eye / 2, 300]
            p[L.LIP_UP_OUT] = [300, 300 + 1.0 * eye]
            p[L.LIP_LO_OUT] = [300, 300 + 1.2 * eye]
            pts.append(p)
            opens.append(o_lo + (o_hi - o_lo) * (0.5 + 0.5 * np.sin(i / 3.0)))
            skins.append([skin_l, 140.0, 150.0])
            change.append(0.15 if (i == 0 and k > 0) else 0.01)
    n = len(pts)
    return Analysis(
        fps=FPS, width=720, height=1280, pts=np.array(pts), faces=np.ones(n, dtype=np.int32),
        valid=np.ones(n, dtype=bool), open=np.array(opens), width_m=np.full(n, 0.5), yaw=np.zeros(n),
        roll=np.zeros(n), sharp=np.full(n, 50.0), motion=np.full(n, 0.002), change=np.array(change),
        skin=np.array(skins),
    )


def test_single_take_uses_everything():
    an = _analysis([(20, 150, 150, (0.0, 0.3))])
    shots = find_shots(an)
    assert shots == [(0, an.n)]
    choice = choose_shots(an, shots)
    assert choice.use.all() and choice.shots == 1


def test_joined_clips_use_the_best_and_matching_only():
    an = _analysis([
        (4, 150, 150, (0.0, 0.3)),   # close-up: the best clip
        (4, 80, 150, (0.0, 0.3)),    # wide shot: small face, left out
        (4, 152, 150, (0.0, 0.3)),   # close-up, same lighting: matches, used
        (4, 150, 175, (0.0, 0.3)),   # close-up in other lighting (cheeks much brighter): left out
    ])
    shots = find_shots(an)
    assert [s for s, _ in shots] == [0, 100, 200, 300]
    choice = choose_shots(an, shots)
    assert choice.shots == 4 and choice.used == 2
    assert choice.use[:100].all() and not choice.use[100:200].any()
    assert choice.use[200:300].all() and not choice.use[300:].any()
    assert longest_run(choice.use) == 100
