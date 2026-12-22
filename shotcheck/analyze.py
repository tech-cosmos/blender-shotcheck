# SPDX-License-Identifier: GPL-3.0-or-later
"""Turn a probe track into a list of shot problems, with timecodes, and contact sheets from the film.

  python -m shotcheck.analyze track.jsonl --out report_dir [--video film.mp4]

The shotcheck command runs the probe and then this.

Rules (all in screen space, from the scene data, no rendering):
  cut            scene change, camera switch, or one camera jumping (an isolated jump in position/angle/lens)
  camera-jerk    the camera jumps away and comes back within 3 frames
  flash-shot     shot shorter than half a second
  camera-kink    camera velocity changes abruptly inside a shot (no easing, joined paths)
  whip           camera turns faster than the eye can follow at 24 fps
  size-pop       subject's apparent size jumps between neighbouring frames
  teleport       subject's screen position jumps between neighbouring frames
  strobe         subject crosses the frame too fast for 24 fps
  pop-in/out     subject is shown or hidden mid-shot
  lost-subject   the shot's main subject is mostly out of frame mid-shot
  empty-end      the main subject has left the frame for the last half second or more of a shot (info)
  no-subject     no subject on screen for a while
  blocked        main subject mostly hidden behind other objects
  jump-cut       cut to nearly the same framing of the same subject
  direction-flip subject moves one way before the cut and the other way after
  eye-jump       main subject jumps across the frame at the cut
  off-beat-cut   cut lands away from the music's beats and onsets
  missed-hit     a strong musical hit with no cut or big change in picture near it
"""
import argparse
import json
import math
import os
import subprocess
import tempfile
from collections import defaultdict

import numpy as np

ap = argparse.ArgumentParser()
ap.add_argument("track")
ap.add_argument("--video")
ap.add_argument("--audio", help="defaults to the video's audio")
ap.add_argument("--out", required=True)
ap.add_argument("--no-sheets", action="store_true")
ap.add_argument("--bpm", type=float, help="known tempo, skips tempo detection")
args = ap.parse_args()
os.makedirs(args.out, exist_ok=True)

meta, recs = None, []
for line in open(args.track):
    r = json.loads(line)
    if "meta" in r:
        meta = r["meta"]
    else:
        recs.append(r)
fps = meta["fps"]
START = meta.get("start", meta["f0"])   # the film's first frame, which --frames does not change
step = int(meta.get("every") or 1)      # --every N: the track holds every Nth frame
rate = fps / step                       # samples a second: speeds and durations below count samples
HALF = max(2, round(rate * 0.5))        # half a second, in samples
few = lambda n: max(2, math.ceil(n / step))   # n frames, in samples
F = np.array([r["f"] for r in recs])
N = len(recs)
if not any("cam" in r for r in recs):
    whys = sorted({r.get("why", "?") for r in recs})
    raise SystemExit(f"shotcheck: no frame has a camera to check ({', '.join(whys)})")
if not any(r.get("heroes") for r in recs):
    print("[analyze] WARNING no subjects in any frame: only camera rules run. Rig characters with an armature "
          "or name subjects with --hero REGEX.")


def nfr(samples):
    n = samples * step
    return f"{n} frame" + ("" if n == 1 else "s")


def tc(f):
    s = (f - START) / fps
    return f"{int(s // 60)}:{s % 60:05.2f}"


flags = []


def groups_of(idx, gap=1):
    out = []
    for i in idx:
        if out and i - out[-1][-1] <= gap:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def flag(kind, f0, f1, msg, sev="warn", **kw):
    flags.append(dict(kind=kind, f0=int(f0), f1=int(f1), tc=tc(f0), msg=msg, sev=sev, **kw))


# ---------------------------------------------------------------- camera and cuts
loc = np.array([r["cam"]["loc"] if "cam" in r else [np.nan] * 3 for r in recs])
fwd = np.array([r["cam"]["fwd"] if "cam" in r else [np.nan] * 3 for r in recs])
fwd = fwd / np.linalg.norm(fwd, axis=1, keepdims=True)   # scaled camera rigs give longer vectors
lens = np.array([r["cam"]["lens"] if "cam" in r else np.nan for r in recs])
scene = [r.get("scene") for r in recs]
camname = [r["cam"]["name"] if "cam" in r else None for r in recs]

d = np.r_[0, np.linalg.norm(np.diff(loc, axis=0), axis=1)]
dots = np.clip(np.sum(fwd[1:] * fwd[:-1], axis=1), -1, 1)
a = np.r_[0, np.degrees(np.arccos(dots))]


def local_med(x, i, w=12):
    lo, hi = max(0, i - w), min(len(x), i + w + 1)
    nb = np.r_[x[lo:i], x[i + 1:hi]]
    return float(np.median(nb)) if len(nb) else 0.0


with np.errstate(divide="ignore", invalid="ignore"):
    dl = np.r_[0, np.abs(np.diff(np.log(lens)))]   # a zoom is a smooth run of small lens steps, a cut one jump
dl = np.nan_to_num(dl)
cut = np.zeros(N, bool)
cut_why = {}
for i in range(1, N):
    if scene[i] != scene[i - 1]:
        cut[i], cut_why[i] = True, "scene"
        continue
    if camname[i] != camname[i - 1]:
        cut[i], cut_why[i] = True, "camera switch"
        continue
    # A cut is an isolated jump: much bigger than the usual motion AND than both neighbouring steps.
    # Several big steps in a row are a fast move (whip), which the whip rule handles.
    md, ma = local_med(d, i), local_med(a, i)
    dn = max(d[i - 1], d[i + 1] if i + 1 < N else 0)
    an = max(a[i - 1], a[i + 1] if i + 1 < N else 0)
    if (d[i] > 6 * max(md, dn) and d[i] > 1e-3) or \
       (a[i] > 6 * max(ma, an) and a[i] > 3.0) or \
       (dl[i] > 0.05 and dl[i] > 6 * max(local_med(dl, i), dl[i - 1], dl[i + 1] if i + 1 < N else 0)):
        cut[i], cut_why[i] = True, "camera jump"

# A jump that comes back to the camera's own path within 3 frames is a jerk inside the shot, not a cut.
for i in range(2, N):
    if cut_why.get(i) != "camera jump" or dl[i] > 0.05:
        continue
    v_prev = loc[i - 1] - loc[i - 2]
    off = np.linalg.norm(loc[i] - (loc[i - 1] + v_prev))
    for j in range(i + 1, min(N, i + 4)):
        if scene[j] != scene[i] or camname[j] != camname[i]:
            break
        back = np.linalg.norm(loc[j] - (loc[i - 1] + (j - i + 1) * v_prev))
        turn_back = np.degrees(np.arccos(np.clip(np.dot(fwd[j], fwd[i - 1]), -1, 1)))
        if back < 0.25 * off + 1e-6 and turn_back < 0.25 * a[i] + 1.0:
            for x in range(i, j + 1):
                if cut_why.get(x) == "camera jump":
                    cut[x] = False
                    cut_why.pop(x)
            flag("camera-jerk", F[i], F[j - 1], f"camera jumps away and back within {nfr(j - i)} "
                 f"({off:.3g} units, {a[i]:.1f} deg)")
            break

cut_idx = [0] + [i for i in range(1, N) if cut[i]]
shots = [(s, e) for s, e in zip(cut_idx, cut_idx[1:] + [N])]
for s, e in shots:
    if e - s < rate * 0.5:
        flag("flash-shot", F[s], F[e - 1], f"shot lasts {nfr(e - s)} ({(e - s) / rate:.2f} s)")

near_cut = np.zeros(N, bool)
for i in cut_idx[1:]:
    near_cut[max(0, i - 2):i + 2] = True

# camera kinks and whips, per shot
for s, e in shots:
    if e - s < 6:
        continue
    v = np.diff(loc[s:e], axis=0)               # v[j] = loc[s+j+1]-loc[s+j]
    sp = np.linalg.norm(v, axis=1)
    ang = a[s + 1:e]
    ang_typ = np.percentile(ang[ang > 1e-4], 90) if (ang > 1e-4).any() else 0
    run = []
    accp = np.r_[0, np.linalg.norm(np.diff(v, axis=0), axis=1), 0]   # accp[j] = |v[j]-v[j-1]|
    accr = np.r_[0, np.abs(np.diff(ang)), 0] if len(ang) else np.zeros(len(v) + 1)
    noise_p, noise_r = float(np.median(accp)), float(np.median(accr))   # handheld shake sets the floor
    for j in range(1, len(v)):
        i = s + j + 1
        if near_cut[i - 1] or near_cut[i]:
            continue
        ref = max(sp[j], sp[j - 1])
        # typical speed of the move around here (a second either side, moving frames only): a shot that
        # holds still for most of its length, or has a faster move elsewhere, still has this move to judge
        near = sp[max(0, j - int(rate)):j + int(rate)]
        typical = np.percentile(near[near > 1e-6], 90) if (near > 1e-6).any() else 0
        # A kink is a one-frame spike in acceleration: a velocity step with no easing either side.
        # Strong but smooth pushes and shakes last several frames and are not kinks.
        lin = typical > 1e-4 and ref > 0.25 * typical and accp[j] > 0.1 * ref and accp[j] > 6 * noise_p and \
            accp[j] > 4 * max(accp[j - 1], accp[j + 1] if j + 1 < len(accp) else 0)
        rot = j < len(ang) and accr[j] > 0.3 and accr[j] > 0.3 * max(ang[j], ang[j - 1]) and accr[j] > 6 * noise_r and \
            accr[j] > 4 * max(accr[j - 1], accr[j + 1] if j + 1 < len(accr) else 0)
        if lin or rot:
            run.append(i)
    groups = []
    for i in run:
        if groups and i - groups[-1][-1] <= 3:
            groups[-1].append(i)
        else:
            groups.append([i])
    for g in groups:
        i = g[0]
        flag("camera-kink", F[i - 1], F[g[-1]],
             f"camera velocity changes abruptly ({'position' if d[i] > 0 else 'rotation'}; speed {d[i - 1]:.3g}->{d[i]:.3g}/frame, turn {a[i - 1]:.2f}->{a[i]:.2f} deg/frame)")
    whip = np.flatnonzero(ang * rate > 90)
    if len(whip):
        for g in np.split(whip, np.flatnonzero(np.diff(whip) > 2) + 1):
            if len(g) >= few(3):
                flag("whip", F[s + 1 + g[0]], F[s + 1 + g[-1]], f"camera turns {ang[g].max() * rate:.0f} deg/s (judder risk above ~90)")

# small one-frame camera jerks: the camera leaves its own path for a single frame and comes back.
# (Bigger ones read as two cuts and are caught above.) Second difference of position and of direction,
# against the shot's own wobble; position is measured against how far away the subjects are.
_d = [h["dist"] for r in recs for h in r.get("heroes", {}).values() if "dist" in h]
scale = float(np.median(_d)) if _d else 1.0
def path_dev(i, L):
    """How far frames i..i+L-1 sit off the straight line from frame i-1 to frame i+L (position; angle in deg)."""
    p0, p1, f0_, f1_ = loc[i - 1], loc[i + L], fwd[i - 1], fwd[i + L]
    dp = da = 0.0
    for q in range(L):
        t = (q + 1) / (L + 1)
        dp = max(dp, float(np.linalg.norm(loc[i + q] - (p0 + t * (p1 - p0)))))
        m = f0_ + t * (f1_ - f0_)
        da = max(da, float(np.degrees(np.arccos(np.clip(np.dot(fwd[i + q], m / (np.linalg.norm(m) or 1)), -1, 1)))))
    return dp, da


jerk_frames, jerk_info = set(), {}
for s, e in shots:
    for L in (1, 2, 3):
        idx = list(range(s + 1, e - L))
        if len(idx) < 8:
            continue
        dev = np.array([path_dev(i, L) for i in idx])
        pm, rm = np.median(dev[:, 0]), np.median(dev[:, 1])   # the shot's own wobble (handheld, drift)
        for n, i in enumerate(idx):
            if any(near_cut[i - 1:i + L + 1]):
                continue
            dp, da = dev[n]
            # a bump stands alone: the same-size windows just before and after it sit on a smooth path
            # (a fast eased turn or an orbit curves just as much on either side)
            nb = [dev[n + o] for o in (-(L + 1), L + 1) if 0 <= n + o < len(dev)]
            np_ = max((x[0] for x in nb), default=0.0)
            na_ = max((x[1] for x in nb), default=0.0)
            # and it comes back: the camera moves the same way after it as before it. At the corner of a
            # turn that starts or stops dead the speed changes instead (the whip and kink rules cover that)
            b0, a1 = max(i - 2, s), min(i + L + 1, e - 1)
            dv = float(np.linalg.norm((loc[a1] - loc[i + L]) - (loc[i - 1] - loc[b0])))
            dw = abs(float(np.degrees(np.arccos(np.clip(np.dot(fwd[i + L], fwd[a1]), -1, 1))))
                     - float(np.degrees(np.arccos(np.clip(np.dot(fwd[b0], fwd[i - 1]), -1, 1)))))
            if (dp > 6 * pm and dp > 0.002 * scale and dp > 4 * np_ and dv < 0.5 * dp) or \
                    (da > 6 * rm and da > 0.15 and da > 4 * na_ and dw < 0.5 * da):
                jerk_frames.update(range(i, i + L))
                jerk_info.setdefault(i, (dp, da))
for g in groups_of(sorted(jerk_frames), gap=2):
    i = g[0]
    if len(g) > 8:   # longer than a bump (3 frames plus overlapping windows): a move, for the kink and whip rules
        continue
    if any(fl["kind"] in ("camera-jerk", "camera-kink") and fl["f0"] - 2 <= F[i] <= fl["f1"] + 2 for fl in flags):
        continue
    dp, da = max((jerk_info.get(x, (0, 0)) for x in g), key=lambda t: t[0] / max(scale, 1e-9) + t[1] / 10)
    flag("camera-jerk", F[g[0]], F[g[-1]], f"camera leaves its path for {nfr(len(g))} ({dp:.3g} units, {da:.2f} deg)")

# the edge of a jerk is not a second problem: drop kinks that touch one
_jerks = [(fl["f0"] - step, fl["f1"] + step) for fl in flags if fl["kind"] == "camera-jerk"]
flags = [fl for fl in flags if fl["kind"] != "camera-kink" or not any(a0 <= fl["f1"] and fl["f0"] <= a1 for a0, a1 in _jerks)]

# ---------------------------------------------------------------- subjects
heroes = sorted({k for r in recs for k in r.get("heroes", {})})


def series(k, key, default=np.nan):
    out = np.full(N, default, float)
    for i, r in enumerate(recs):
        h = r.get("heroes", {}).get(k)
        if h is None or key not in h:
            continue
        out[i] = h[key]
    return out


H = {}
for k in heroes:
    box = np.full((N, 4), np.nan)
    cen = np.full((N, 2), np.nan)
    present = np.zeros(N, bool)
    hidden = np.zeros(N, bool)
    occluders = [None] * N
    for i, r in enumerate(recs):
        h = r.get("heroes", {}).get(k)
        if h is None:
            continue
        present[i] = True
        hidden[i] = bool(h.get("hidden"))
        if "box" in h:
            box[i] = h["box"]
            cen[i] = h["center"]
        occluders[i] = h.get("occluders")
    inf = series(k, "in_frame", 0.0)
    inf[hidden] = 0
    w = box[:, 2] - box[:, 0]
    hgt = box[:, 3] - box[:, 1]
    clipped = np.clip(box, 0, 1)
    area = (clipped[:, 2] - clipped[:, 0]) * (clipped[:, 3] - clipped[:, 1])
    area = np.where(np.isnan(area) | hidden, 0, area)
    H[k] = dict(box=box, cen=cen, present=present, hidden=hidden, inf=inf, size=np.sqrt(np.abs(w * hgt)),
                dist=series(k, "dist"), occ=series(k, "occluded", 0.0), occluders=occluders, area=area)

shot_main = []
for s, e in shots:
    scores = {k: float(np.median(H[k]["area"][s:e] * H[k]["inf"][s:e])) for k in heroes if H[k]["present"][s:e].any()}
    main = max(scores, key=scores.get) if scores and max(scores.values()) > 0.001 else None   # not a speck
    shot_main.append(main)

for (s, e), main in zip(shots, shot_main):
    on_any = np.zeros(e - s, bool)
    for k in heroes:
        h = H[k]
        if not h["present"][s:e].any():
            continue
        vis = (h["inf"][s:e] > 0.25)
        on_any |= vis
        # pop in / out mid-shot
        hid = h["hidden"][s:e]
        for j in np.flatnonzero(np.diff(hid.astype(int)) != 0) + 1:
            if 2 < j < e - s - 2:
                flag("pop-in" if not hid[j] else "pop-out", F[s + j], F[s + j], f"{k} is {'shown' if not hid[j] else 'hidden'} mid-shot", hero=k)
        # size pop and teleport, only while visible
        size, cen = h["size"][s:e], h["cen"][s:e]
        dist = h["dist"][s:e]
        odd, tele = [], []
        for j in range(2, e - s):
            if not (vis[j] and vis[j - 1]) or near_cut[s + j]:
                continue
            if max(size[j], size[j - 1]) < 0.03:      # a speck: nobody sees it change
                continue
            # a subject passing right by the lens projects to a huge, meaningless box: skip those frames
            bw = h["box"][s + j - 1:s + j + 1, 2] - h["box"][s + j - 1:s + j + 1, 0]
            bh = h["box"][s + j - 1:s + j + 1, 3] - h["box"][s + j - 1:s + j + 1, 1]
            whole = min(h["inf"][s + j], h["inf"][s + j - 1]) > 0.5 and max(bw.max(), bh.max()) < 4
            r1 = size[j] / size[j - 1] if size[j - 1] > 0 else 1
            dr = dist[j - 1] / dist[j] if dist[j] > 0 else 1
            zr = lens[s + j] / lens[s + j - 1] if lens[s + j - 1] > 0 else 1
            dr = dr * (zr if np.isfinite(zr) else 1)    # a zoom changes size as much as a dolly does
            # a scale pop keeps the box's shape; a thin prop turning (a wrench swung edge-on) changes it
            asp = [max(bw[q], 1e-6) / max(bh[q], 1e-6) for q in (0, 1)]
            same_shape = abs(math.log(asp[1] / asp[0])) < math.log(1.3)
            # apparent size changing much faster than distance explains (scale keys, swaps, rig pops)
            if whole and same_shape and abs(math.log(max(r1, 1e-6))) > math.log(1.2) and abs(math.log(max(r1, 1e-6)) - math.log(max(dr, 1e-6))) > math.log(1.15):
                odd.append(j)
            # teleport: the subject leaves its own path for a frame. Second difference of the screen
            # position, against the subject's usual wobble (swimming, deformation) in this stretch.
            # Not while the subject is partly off-screen or the camera is turning fast: then the screen
            # path curves because of the projection, not because the subject moved.
            steady = min(h["inf"][s + j - 1:s + j + 2]) > 0.95 and max(a[s + j - 1:s + j + 2]) * rate < 45
            if j + 1 < e - s and vis[j + 1] and not near_cut[s + j + 1] and steady:
                e2 = np.linalg.norm(cen[j] - (cen[j - 1] + cen[j + 1]) / 2)
                lo, hi = max(1, j - 8), min(e - s - 1, j + 9)
                ref = [np.linalg.norm(cen[q] - (cen[q - 1] + cen[q + 1]) / 2) for q in range(lo, hi) if abs(q - j) > 1]
                ref = np.nanmedian(ref) if ref else 0
                # a glitch jumps away and comes back; a hit reaction or a snap to a new pose stays there
                v0 = cen[j - 1] - cen[j - 2]
                away = np.linalg.norm(cen[j] - (cen[j - 1] + v0))
                back = min(np.linalg.norm(cen[j + q] - (cen[j - 1] + (q + 1) * v0)) for q in range(1, min(3, e - s - j)))
                if away > 0.01 and e2 > 6 * ref and back < 0.5 * away and \
                        not ({s + j - 1, s + j, s + j + 1} & jerk_frames):
                    tele.append(j)
        popped = set()
        for g in groups_of(odd, gap=2):
            a_, b_ = g[0] - 1, g[-1]
            popped.update(range(a_, b_ + 2))
            steps = [size[j] / max(size[j - 1], 1e-9) for j in g]
            peak = max(steps, key=lambda r: abs(math.log(max(r, 1e-6))))
            ratio = size[b_] / max(size[a_], 1e-9) if len(g) > 3 else peak
            if len(g) <= 3:
                flag("size-pop", F[s + a_], F[s + b_], f"{k} apparent size x{ratio:.2f} in {nfr(b_ - a_)} with no matching change in distance", hero=k)
            else:
                flag("scale-ramp", F[s + a_], F[s + b_], f"{k} {'grows' if ratio > 1 else 'shrinks'} x{ratio:.2f} over {nfr(b_ - a_)} in place (scale animation, check it is meant)", hero=k, sev="info")
        tele = [j for j in tele if j not in popped]   # a scale pop also moves the box centre
        for g in groups_of(tele, gap=2):
            a_, b_ = g[0] - 1, g[-1]
            big = max(np.linalg.norm(cen[j] - (cen[j - 1] + cen[j + 1]) / 2) for j in g)
            flag("teleport", F[s + a_], F[s + b_], f"{k} leaves its path by {big:.2f} of the frame for {nfr(g[-1] - g[0] + 1)}", hero=k)
        # strobe: sustained fast screen motion
        sp = np.linalg.norm(np.diff(cen, axis=0), axis=1) * rate  # frame-widths a second
        fast = np.flatnonzero((sp > 1.0) & vis[1:] & (h["area"][s + 1:e] > 0.01))
        if len(fast):
            for g in np.split(fast, np.flatnonzero(np.diff(fast) > 1) + 1):
                if len(g) >= few(6):
                    flag("strobe", F[s + 1 + g[0]], F[s + 1 + g[-1]],
                         f"{k} crosses the frame at {sp[g].max():.1f} frame-widths/s for {nfr(len(g))}", hero=k, sev="info")
    # main subject lost mid-shot
    if main:
        h = H[main]
        tail = 0
        while tail < e - s and h["inf"][e - 1 - tail] < 0.25:
            tail += 1
        if HALF <= tail < e - s - 6:
            flag("empty-end", F[e - tail], F[e - 1], f"{main} has left the frame for the last {tail / rate:.1f} s of the shot", hero=main, sev="info")
        lost = np.flatnonzero(h["inf"][s:e] < 0.25)
        if len(lost):
            for g in np.split(lost, np.flatnonzero(np.diff(lost) > 1) + 1):
                if len(g) >= HALF and g[0] > 6 and g[-1] < e - s - 7:
                    flag("lost-subject", F[s + g[0]], F[s + g[-1]], f"main subject {main} out of frame for {len(g) / rate:.1f} s mid-shot", hero=main)
        occ = np.flatnonzero((h["occ"][s:e] > 0.5) & (h["inf"][s:e] > 0.25))
        if len(occ):
            for g in np.split(occ, np.flatnonzero(np.diff(occ) > 1) + 1):
                if len(g) >= HALF:
                    who = defaultdict(int)
                    for j in g:
                        for n, c in (h["occluders"][s + j] or {}).items():
                            who[n] += c
                    top = ", ".join(n for n, _ in sorted(who.items(), key=lambda x: -x[1])[:3])
                    flag("blocked", F[s + g[0]], F[s + g[-1]], f"main subject {main} >50% hidden for {len(g) / rate:.1f} s, behind {top}", hero=main)
    none = np.flatnonzero(~on_any)
    if len(none):
        for g in np.split(none, np.flatnonzero(np.diff(none) > 1) + 1):
            if len(g) >= rate * 1.5:
                flag("no-subject", F[s + g[0]], F[s + g[-1]], f"no subject on screen for {len(g) / rate:.1f} s", sev="info")

if heroes and not any((H[k]["inf"] > 0.25).any() for k in heroes):
    flag("no-subject", F[0], F[-1], "no subject is on screen anywhere in the film (wrong --hero, or geometry that "
         "does not evaluate here)")

# across cuts
for n in range(1, len(shots)):
    (s0, e0), (s1, e1) = shots[n - 1], shots[n]
    main = shot_main[n - 1]
    if not main or main not in H:
        continue
    h = H[main]
    a_end = slice(max(s0, e0 - 8), e0)
    b_beg = slice(s1, min(e1, s1 + 8))
    if not (h["inf"][e0 - 1] > 0.25 and h["inf"][s1] > 0.25):
        continue
    ca, cb = h["cen"][e0 - 1], h["cen"][s1]
    sa, sb = h["size"][e0 - 1], h["size"][s1]
    turn = math.degrees(math.acos(np.clip(np.dot(fwd[e0 - 1], fwd[s1]), -1, 1)))
    if scene[e0 - 1] == scene[s1] and turn < 30 and 0.75 < sb / max(sa, 1e-9) < 1.33:
        flag("jump-cut", F[s1], F[s1], f"cut to nearly the same framing of {main} (camera turns {turn:.0f} deg, size x{sb / sa:.2f})", hero=main)
    va = np.nanmean(np.diff(h["cen"][a_end, 0])) * rate
    vb = np.nanmean(np.diff(h["cen"][b_beg, 0])) * rate
    if abs(va) > 0.08 and abs(vb) > 0.08 and np.sign(va) != np.sign(vb):
        flag("direction-flip", F[s1], F[s1], f"{main} moves {'right' if va > 0 else 'left'} before the cut and {'right' if vb > 0 else 'left'} after", hero=main, sev="info")
    jump = float(np.linalg.norm(cb - ca))
    if jump > 0.45:
        flag("eye-jump", F[s1], F[s1], f"{main} jumps {jump:.2f} of the frame across the cut", hero=main, sev="info")

# ---------------------------------------------------------------- music
music = {}
src = args.audio or args.video
if src:
    has_audio = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                                "-of", "csv=p=0", src], capture_output=True, text=True).stdout.strip()
    if not has_audio:
        print(f"[analyze] {src} has no audio stream: music rules skipped")
        src = None
if src:
    try:
        import librosa
    except ImportError:
        print('[analyze] music rules skipped: they need librosa (pip install "blender-shotcheck[music]")')
        src = None
if src:
    with tempfile.TemporaryDirectory() as td:
        wav = os.path.join(td, "a.wav")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vn", "-ac", "1", "-ar", "22050", wav], check=True)
        y, sr = librosa.load(wav, sr=22050)
    hop = 512
    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    onset_f = librosa.onset.onset_detect(onset_envelope=env, sr=sr, hop_length=hop, units="time") * fps + START
    t_est = float(np.atleast_1d(librosa.feature.tempo(onset_envelope=env, sr=sr, hop_length=hop))[0])
    # Beat trackers often lock onto 2/3, 1/2 or 2x the real tempo. Fit a constant beat grid for each
    # candidate and keep the one whose grid lands on the strongest onsets.
    cands = [args.bpm] if args.bpm else [t_est * m for m in (0.5, 2 / 3, 0.75, 1, 4 / 3, 1.5, 2)]
    best = (-1, None, None)
    for c in cands:
        if not 55 <= c <= 200:
            continue
        for bpm in np.arange(c * 0.96, c * 1.04, c * 0.0005) if not args.bpm else [c]:
            P = 60 / bpm * sr / hop
            n = np.arange(0, (len(env) - 1) / P)
            for ph in np.arange(0, P, 0.5):
                idx = np.round(ph + n * P).astype(int)
                idx = idx[idx < len(env)]
                sc = float(env[idx].mean())
                if sc > best[0]:
                    best = (sc, bpm, ph)
    _, tempo, ph = best
    P = 60 / tempo * sr / hop
    grid = (ph + np.arange(0, (len(env) - 1) / P) * P) * hop / sr
    beat_f = grid * fps + START
    music["tempo"] = float(tempo)
    music["tempo_librosa"] = t_est
    cut_frames = [F[i] for i in cut_idx[1:]]
    # Accept cuts on the half beat too: trackers split 75/150 BPM either way, and editors cut on eighths.
    while 60 / tempo * fps > 18:   # only very slow grids get half-beats
        tempo *= 2
        beat_f = np.sort(np.r_[beat_f, beat_f + 60 / tempo * fps])
    music["tempo"] = float(tempo)
    beat_period = 60 / tempo * fps
    offs = []
    for cf in cut_frames:
        db = float(np.min(np.abs(beat_f - cf)))
        offs.append((cf, db))
        if db > 2.5:
            flag("off-beat-cut", cf, cf, f"cut is {db:.1f} frames off the beat (beat = {beat_period:.1f} frames)", sev="info")
    music["cuts_on_beat"] = sum(1 for _, db in offs if db <= 2)
    music["cuts"] = len(offs)
    music["chance_on_beat"] = min(1.0, 5 / beat_period)
    # does the picture follow the music at all? onset strength at cuts vs everywhere
    env_t = librosa.frames_to_time(np.arange(len(env)), sr=sr, hop_length=hop)
    at = lambda fr_: float(np.interp((fr_ - START) / fps, env_t, env))
    music["onset_at_cuts_vs_mean"] = float(np.mean([at(cf) for cf in cut_frames]) / env.mean()) if cut_frames else None
    # strong hits: biggest rises in loudness over half a second
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    db_ = librosa.amplitude_to_db(rms + 1e-6)
    t = librosa.frames_to_time(np.arange(len(db_)), sr=sr, hop_length=hop)
    win = int(0.5 * sr / hop)
    rise = np.r_[np.zeros(win), db_[win:] - db_[:-win]]
    hits = []
    order = np.argsort(-rise)
    for j in order:
        if rise[j] < 6:
            break
        tj = t[j] - 0.25
        if tj > 1.0 and all(abs(tj - h0) > 4 for h0 in hits):
            hits.append(tj)
        if len(hits) >= 10:
            break
    # big picture change: cut, or main subject size change > 30% within 6 frames
    music["hits"] = []
    for th in sorted(hits):
        hf = th * fps + START
        # snap to the nearest onset
        if len(onset_f):
            hf = onset_f[np.argmin(np.abs(onset_f - hf))]
        if not F[0] <= hf <= F[-1]:     # --frames: the music goes on outside the part that was checked
            continue
        nearest_cut = min((abs(cf - hf) for cf in cut_frames), default=999)
        i = int(np.clip(np.searchsorted(F, hf), 0, N - 1))
        change = 0.0
        for k in heroes:
            sz = H[k]["size"]
            lo, hi = max(0, i - 6), min(N - 1, i + 6)
            if H[k]["inf"][lo] > 0.25 or H[k]["inf"][hi] > 0.25:
                a0, a1 = sz[lo], sz[hi]
                if a0 > 0 and a1 > 0 and not np.isnan(a0 + a1):
                    change = max(change, abs(math.log(a1 / a0)))
                vis_change = abs(H[k]["inf"][hi] - H[k]["inf"][lo])
                change = max(change, vis_change)
        music["hits"].append(dict(f=int(round(hf)), tc=tc(hf), cut_within=float(nearest_cut), picture_change=round(change, 2)))
        if nearest_cut > 6 and change < 0.3:
            flag("missed-hit", hf, hf, f"loud musical hit (+{rise[np.argmin(np.abs(t - th - 0.25))]:.0f} dB) with no cut or big picture change within 6 frames", sev="info")

# ---------------------------------------------------------------- report
flags.sort(key=lambda x: x["f0"])
json.dump(dict(meta=meta, shots=[dict(f0=int(F[s]), f1=int(F[e - 1]), tc=tc(F[s]), frames=e - s, scene=scene[s],
                                      main=m, why=cut_why.get(s, "start")) for (s, e), m in zip(shots, shot_main)],
               flags=flags, music=music), open(os.path.join(args.out, "flags.json"), "w"), indent=1)

lines = [f"# Shot check: {meta.get('film') or os.path.basename(args.track)}", "",
         f"{N} frames checked{f' (every {step})' if step > 1 else ''}, {len(shots)} shot{'' if len(shots) == 1 else 's'} ({sum(1 for i in cut_idx[1:] if cut_why[i] == 'scene')} scene changes, {sum(1 for i in cut_idx[1:] if cut_why[i] == 'camera switch')} camera switches, "
         f"{sum(1 for i in cut_idx[1:] if cut_why[i] == 'camera jump')} jumps of one camera), {len(flags)} flags.", ""]
if music:
    lines += [f"Music: {music['tempo']:.1f} BPM (librosa said {music['tempo_librosa']:.1f}); {music['cuts_on_beat']}/{music['cuts']} cuts within 2 frames of a beat (chance {music['chance_on_beat']:.0%}); onset strength at cuts {music['onset_at_cuts_vs_mean']:.2f}x the track average.", ""]
    lines += ["Loudest hits: " + ", ".join(f"{h['tc']} (cut {h['cut_within']:.0f} fr away, picture change {h['picture_change']})" for h in music["hits"]), ""]
count = defaultdict(int)
for fl in flags:
    count[fl["kind"]] += 1
lines += ["| rule | count |", "|---|---|"] + [f"| {k} | {v} |" for k, v in sorted(count.items(), key=lambda x: -x[1])] + [""]
lines += ["| # | time | frames | rule | what |", "|---|---|---|---|---|"]
for n, fl in enumerate(flags):
    lines.append(f"| {n} | {fl['tc']} | {fl['f0']}-{fl['f1']} | {fl['kind']} | {fl['msg']} |")
open(os.path.join(args.out, "report.md"), "w").write("\n".join(lines) + "\n")
warns = [fl for fl in flags if fl["sev"] == "warn"]
infos = [fl for fl in flags if fl["sev"] != "warn"]
print(lines[2].rsplit(", ", 1)[0] + ".")
for title, fls in ((f"warning{'' if len(warns) == 1 else 's'}", warns), ("worth a look", infos)):
    print(f"\n{len(fls)} {title}" + (":" if fls else ""))
    for fl in fls:
        print(f"  {fl['tc']}  f{fl['f0']}-{fl['f1']}  {fl['kind']}: {fl['msg']}")

# ---------------------------------------------------------------- contact sheets
if args.video and not args.no_sheets:
    import cv2
    # Decode in order and keep only the frames we need: seeking with CAP_PROP_POS_FRAMES lands a few
    # frames off on long-GOP H.264.
    want = set()
    for fl in flags:
        want |= {fl["f0"] - 2, fl["f0"], (fl["f0"] + fl["f1"]) // 2, fl["f1"], fl["f1"] + 2}
    want = {f - START for f in want if f >= START}
    got, cap, n_ = {}, cv2.VideoCapture(args.video), 0
    while want and n_ <= max(want):
        ok, img = cap.read()
        if not ok:
            break
        if n_ in want:
            got[n_] = cv2.resize(img, (480, int(480 * img.shape[0] / img.shape[1])))
        n_ += 1
    sd = os.path.join(args.out, "sheets")
    os.makedirs(sd, exist_ok=True)
    for n, fl in enumerate(flags):
        a0, a1 = fl["f0"], fl["f1"]
        picks = sorted({a0 - 2, a0, (a0 + a1) // 2, a1, a1 + 2})
        tiles = []
        for f in picks:
            img = got.get(f - START)
            if img is None:
                continue
            img = img.copy()
            i = int(np.searchsorted(F, f))
            if 0 <= i < N and fl.get("hero") in H:
                b = H[fl["hero"]]["box"][i]
                if not np.isnan(b).any():
                    hh, ww = img.shape[:2]
                    cv2.rectangle(img, (int(b[0] * ww), int((1 - b[3]) * hh)), (int(b[2] * ww), int((1 - b[1]) * hh)), (0, 255, 255), 2)
            cv2.putText(img, f"f{f} {tc(f)}", (8, 22), 0, 0.6, (255, 255, 255), 2)
            tiles.append(img)
        if tiles:
            sheet = np.hstack(tiles)
            cv2.putText(sheet, f"#{n} {fl['kind']}: {fl['msg']}"[:150], (8, sheet.shape[0] - 10), 0, 0.5, (0, 255, 255), 1)
            cv2.imwrite(os.path.join(sd, f"{n:03d}-{fl['kind']}.jpg"), sheet)
