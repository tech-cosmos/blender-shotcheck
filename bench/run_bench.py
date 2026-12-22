# SPDX-License-Identifier: GPL-3.0-or-later
"""Run shotcheck on a folder of test films and score each against its ground truth.

  python3 bench/run_bench.py FILMS_DIR OUT_DIR [--hero REGEX]
  python3 bench/run_bench.py --build OUT_DIR      # build the bundled test films first (bench/build_film.py)

A film is FOO.blend with FOO.truth.json next to it. A pair FOO-clean.blend / FOO-mistakes.blend shares
FOO.truth.json; the clean film is scored with no mistakes (its cuts and controls still count).
A truth file may name subjects with "hero": "REGEX". Needs shotcheck installed (or run it with `uv run`).
Exits with status 1 if a bundled film (--build) has a miss, a wrong cut or a false warning.
"""
import json
import os
import subprocess
import sys
import time

from shotcheck.cli import find_blender

HERE = os.path.dirname(os.path.abspath(__file__))
CHECK = [sys.executable, "-m", "shotcheck"]
BUILD = ("clean", "mistakes", "persp", "ortho", "seq")


args = sys.argv[1:]
hero = []
if "--hero" in args:
    i = args.index("--hero")
    hero = ["--hero", args[i + 1]]
    del args[i:i + 2]
build = bool(args) and args[0] == "--build"
if build:
    out = args[1]
    films = os.path.join(out, "films")
    os.makedirs(films, exist_ok=True)
    for v in BUILD:
        subprocess.run([find_blender(), "-b", "--factory-startup", "--python", os.path.join(HERE, "build_film.py"), "--",
                        "--variant", v, "--out", os.path.join(films, f"{v}.blend")], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    hero = hero or ["--hero", "^(Lamp|Crate)$"]
else:
    films, out = args[0], args[1]

rows = []
for name in sorted(f for f in os.listdir(films) if f.endswith(".blend")):
    stem = name[:-6]
    base = stem.rsplit("-", 1)[0] if stem.endswith(("-clean", "-mistakes")) else stem
    tpath = os.path.join(films, base + ".truth.json")
    if not os.path.exists(tpath):
        continue
    truth = json.load(open(tpath))
    if stem.endswith("-clean"):
        truth = dict(truth, mistakes=[], ignore_cuts_in=[m["frames"] for m in truth.get("mistakes", [])])
    tmp = os.path.join(out, stem)
    os.makedirs(tmp, exist_ok=True)
    json.dump(truth, open(os.path.join(tmp, "truth.json"), "w"))
    h = ["--hero", truth["hero"]] if truth.get("hero") else hero
    t0 = time.time()
    r = subprocess.run([*CHECK, os.path.join(films, name), tmp, *h], capture_output=True, text=True)
    dt = time.time() - t0
    if r.returncode:
        rows.append(dict(film=stem, error=(r.stderr or r.stdout).strip().splitlines()[-1:]))
        continue
    s = json.loads(subprocess.run([sys.executable, os.path.join(HERE, "score.py"), os.path.join(tmp, "truth.json"),
                                   os.path.join(tmp, "flags.json"), "--json"], capture_output=True, text=True).stdout)
    rows.append(dict(film=stem, seconds=round(dt, 1), **{k: s[k] for k in s if k != "rows"}, rows=s["rows"]))

tot = dict(mistakes=0, caught=0, cuts=0, cut_errors=0, controls=0, controls_flagged=0, false=0)
print(f"{'film':28s} {'caught':>8s} {'cuts':>9s} {'controls':>9s} {'false':>6s} {'sec':>6s}")
for r in rows:
    if "error" in r:
        print(f"{r['film']:28s} ERROR {r['error']}")
        continue
    ce = len(r["cuts_missed"]) + len(r["cuts_extra"])
    tot["mistakes"] += r["mistakes"]; tot["caught"] += r["caught"]; tot["cuts"] += r["cuts"]; tot["cut_errors"] += ce
    tot["controls"] += r["controls"]; tot["controls_flagged"] += len(r["controls_flagged"]); tot["false"] += len(r["false_flags"])
    print(f"{r['film']:28s} {r['caught']:>3d}/{r['mistakes']:<4d} {r['cuts'] - len(r['cuts_missed']):>3d}/{r['cuts']:<3d}"
          f"{'+' + str(len(r['cuts_extra'])) if r['cuts_extra'] else '':>3s} {len(r['controls_flagged']):>3d}/{r['controls']:<5d}"
          f" {len(r['false_flags']):>6d} {r['seconds']:>6.1f}")
print(f"\ntotal: caught {tot['caught']}/{tot['mistakes']}, cut errors {tot['cut_errors']} of {tot['cuts']} cuts, "
      f"controls flagged {tot['controls_flagged']}/{tot['controls']}, false flags {tot['false']}")
json.dump(dict(total=tot, films=rows), open(os.path.join(out, "bench.json"), "w"), indent=1)
if build and (any("error" in r for r in rows) or len(rows) != len(BUILD) or tot["caught"] < tot["mistakes"]
              or tot["cut_errors"] or tot["false"]):
    sys.exit(1)
