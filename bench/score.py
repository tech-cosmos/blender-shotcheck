# SPDX-License-Identifier: GPL-3.0-or-later
"""Score one shotcheck run against a film's ground truth.

  python3 score.py film.truth.json out_dir/flags.json [--json]

Ground truth: {"cuts": [first frame of every shot after the first],
               "mistakes": [{"id", "kind", "frames": [a, b]}, ...],
               "controls": [{"id", "frames": [a, b]}, ...]}   (controls look odd but are fine)

A mistake is caught when a flag of an accepted kind overlaps its frames (+-3 frames). Warn-level flags
that overlap no mistake are false flags; a false flag on a control is counted separately.
"""
import json
import sys

ACCEPT = {   # planted kind -> flag kinds that count as catching it
    "camera-jerk": {"camera-jerk", "camera-kink"},
    "camera-kink": {"camera-kink", "camera-jerk"},
    "flash-shot": {"flash-shot"},
    "whip": {"whip"},
    "teleport": {"teleport"},
    "size-pop": {"size-pop"},
    "pop-out": {"pop-out", "pop-in"},
    "pop-in": {"pop-in", "pop-out"},
    "lost-subject": {"lost-subject"},
    "blocked": {"blocked"},
    "jump-cut": {"jump-cut"},
    "no-subject": {"no-subject"},
    "off-beat-cut": {"off-beat-cut"},
}
PAD = 3

truth = json.load(open(sys.argv[1]))
rep = json.load(open(sys.argv[2]))
flags = rep["flags"]
got = [s["f0"] for s in rep["shots"]][1:]
real = truth.get("cuts", [])
# cuts inside these windows count neither way (a clean film lacks the cuts its planted mistakes add)
skip = truth.get("ignore_cuts_in", [])
inside = lambda c: any(a - PAD <= c <= b + PAD for a, b in skip)
got, real = [c for c in got if not inside(c)], [c for c in real if not inside(c)]
miss_cut = [c for c in real if c not in got]
extra_cut = [c for c in got if c not in real]

used, rows, caught = set(), [], 0
for m in truth.get("mistakes", []):
    kind = m.get("kind") or m.get("expect")
    a, b = m["frames"]
    over = [i for i, fl in enumerate(flags) if fl["f0"] <= b + PAD and fl["f1"] >= a - PAD]
    ok = [i for i in over if flags[i]["kind"] in ACCEPT.get(kind, {kind})]
    used |= set(over)
    caught += bool(ok)
    rows.append(dict(id=m["id"], kind=kind, frames=[a, b], caught=bool(ok),
                     flags=[f"{flags[i]['kind']} {flags[i]['f0']}-{flags[i]['f1']}" for i in over]))

ctrl_hits = []
for c in truth.get("controls", []):
    a, b = c["frames"]
    hit = [i for i, fl in enumerate(flags) if fl["sev"] == "warn" and fl["f0"] <= b + PAD and fl["f1"] >= a - PAD
           and i not in used]
    used |= set(hit)
    if hit:
        ctrl_hits.append(dict(id=c["id"], flags=[f"{flags[i]['kind']} {flags[i]['f0']}-{flags[i]['f1']}" for i in hit]))
false = [fl for i, fl in enumerate(flags) if i not in used and fl["sev"] == "warn"]

res = dict(mistakes=len(rows), caught=caught, cuts=len(real), cuts_missed=miss_cut, cuts_extra=extra_cut,
           controls=len(truth.get("controls", [])), controls_flagged=ctrl_hits,
           false_flags=[f"{fl['kind']} {fl['f0']}-{fl['f1']}: {fl['msg']}" for fl in false], rows=rows)
if "--json" in sys.argv:
    print(json.dumps(res))
    sys.exit()
print(f"cuts: {len(real) - len(miss_cut)}/{len(real)} found, {len(extra_cut)} extra {extra_cut or ''}")
for r in rows:
    print(f"  {'CAUGHT' if r['caught'] else 'MISSED'} {r['kind']:13s} {r['id']:16s} f{r['frames'][0]}-{r['frames'][1]}: "
          f"{'; '.join(r['flags']) or '-'}")
print(f"caught {caught}/{len(rows)}; controls flagged {len(ctrl_hits)}/{res['controls']}; false flags {len(false)}")
for c in ctrl_hits:
    print(f"  CONTROL FLAGGED {c['id']}: {'; '.join(c['flags'])}")
for f in res["false_flags"]:
    print(f"  FALSE {f}")
