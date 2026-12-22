# SPDX-License-Identifier: GPL-3.0-or-later
"""Burn the checker's view into the film: subject boxes, cuts and flags, with the original audio.

  python -m shotcheck.annotate track.jsonl flags.json film.mp4 out.mp4
"""
import json
import subprocess
import sys

import cv2
import numpy as np

track, flags_path, video, out = sys.argv[1:5]
recs = {}
for line in open(track):
    r = json.loads(line)
    if "f" in r:
        recs[r["f"]] = r
rep = json.load(open(flags_path))
flags = rep["flags"]
cuts = {s["f0"] for s in rep["shots"][1:]}
fps = rep["meta"]["fps"]
tempo = rep.get("music", {}).get("tempo")

cap = cv2.VideoCapture(video)
W, H = int(cap.get(3)), int(cap.get(4))
ow, oh = 1280, int(1280 * H / W) // 2 * 2 + 120   # film on top, timeline strip below (even: H.264 needs it)
ff = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{ow}x{oh}",
                       "-r", str(fps), "-i", "-", "-i", video, "-map", "0:v", "-map", "1:a?", "-c:v", "libx264",
                       "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "copy", "-shortest", out], stdin=subprocess.PIPE)
colors = {"warn": (0, 120, 255), "info": (0, 220, 255)}
hero_col = [(255, 200, 80), (80, 160, 255), (120, 255, 120), (255, 120, 255), (200, 200, 200)]
start = rep["meta"].get("start", rep["meta"]["f0"])      # the video's first frame
every = rep["meta"].get("every") or 1
N = max(max(recs) - start, 1)
fh = oh - 120
f = start - 1
while True:
    ok, img = cap.read()
    if not ok:
        break
    f += 1
    frame = cv2.resize(img, (ow, fh))
    r = recs.get(f) or next((recs[q] for q in range(f - 1, f - every, -1) if q in recs), {})   # --every N
    for i, (k, h) in enumerate(sorted(r.get("heroes", {}).items())):
        if "box" not in h or h.get("in_frame", 0) < 0.05:
            continue
        x0, y0, x1, y1 = h["box"]
        c = hero_col[i % len(hero_col)]
        p0 = (int(np.clip(x0, 0, 1) * ow), int((1 - np.clip(y1, 0, 1)) * fh))
        p1 = (int(np.clip(x1, 0, 1) * ow), int((1 - np.clip(y0, 0, 1)) * fh))
        cv2.rectangle(frame, p0, p1, c, 3)
        label = k + (f"  {int(h['occluded'] * 100)}% hidden" if h.get("occluded", 0) > 0.2 else "")
        cv2.putText(frame, label, (p0[0] + 4, max(24, p0[1] - 8)), 0, 0.75, c, 2)
    if f in cuts:
        cv2.rectangle(frame, (0, 0), (ow - 1, fh - 1), (255, 255, 255), 8)
    active = [fl for fl in flags if fl["f0"] - 6 <= f <= fl["f1"] + 18]
    y = 8
    for fl in active[:3]:
        txt = f"{fl['kind']}: {fl['msg']}"
        sc = 0.85                                   # shrink long messages to fit, then cut them
        while sc > 0.6 and cv2.getTextSize(txt, 0, sc, 2)[0][0] > ow - 16:
            sc -= 0.05
        while cv2.getTextSize(txt, 0, sc, 2)[0][0] > ow - 16:
            txt = txt[:-2] + "."
        (tw, th), _ = cv2.getTextSize(txt, 0, sc, 2)
        cv2.rectangle(frame, (0, y), (tw + 16, y + th + 16), (0, 0, 0), -1)
        cv2.putText(frame, txt, (8, y + th + 8), 0, sc, colors.get(fl["sev"], (0, 120, 255)), 2)
        y += th + 20
    # timeline strip: cuts (white ticks), flags (coloured), playhead
    strip = np.full((120, ow, 3), 18, np.uint8)
    x = lambda q: int(min(1, max(0, (q - start) / N)) * (ow - 1))
    for c in cuts:
        cv2.line(strip, (x(c), 10), (x(c), 40), (200, 200, 200), 1)
    for fl in flags:
        cv2.rectangle(strip, (x(fl["f0"]), 50), (max(x(fl["f0"]) + 2, x(fl["f1"])), 80), colors.get(fl["sev"], (0, 120, 255)), -1)
    cv2.line(strip, (x(f), 0), (x(f), 119), (0, 0, 255), 2)
    s = (f - start) / fps
    cv2.putText(strip, f"{int(s // 60)}:{s % 60:05.2f}  frame {f}   cuts (white)  flags: orange = warn, yellow = info"
                + (f"   {tempo:.0f} BPM" if tempo else ""), (8, 110), 0, 0.65, (230, 230, 230), 2)
    ff.stdin.write(np.vstack([frame, strip]).tobytes())
ff.stdin.close()
ff.wait()
print("wrote", out)
