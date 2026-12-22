# SPDX-License-Identifier: GPL-3.0-or-later
"""Rules and command line, without Blender: tracks are written by hand. The films in bench/ test the probe."""
import json
import subprocess
import sys

import pytest

from shotcheck import cli


def track(path, seconds=6.0, fps=24, every=1, shots=(), box=None, occluded=None, yaw=None):
    """A static camera and one subject, 'Hero'. shots: seconds at which the camera switches."""
    import math
    n = int(seconds * fps)
    lines = [{"meta": {"film": "test.blend", "fps": fps, "f0": 1, "f1": n, "every": every}}]
    for f in range(1, n + 1, every):
        t = (f - 1) / fps
        shot = sum(t >= s for s in shots)
        ang = (yaw(t) if yaw else 0.0) + 40 * shot
        fwd = [math.sin(math.radians(ang)), math.cos(math.radians(ang)), 0]
        x, y, size = box(t) if box else (.5, .5, .3 if shot % 2 == 0 else .6)
        lines.append({"f": f, "scene": "S", "local": f,
                      "cam": {"name": f"Cam{shot}", "loc": [10 * shot, 0, 0], "fwd": fwd, "up": [0, 0, 1], "lens": 50, "sensor": 36},
                      "heroes": {"Hero": {"in_frame": 1.0, "in_front": 1.0, "dist": 5.0, "center": [x, y],
                                          "box": [x - size / 2, y - size / 2, x + size / 2, y + size / 2],
                                          "occluded": occluded(t) if occluded else 0.0, "occluders": {"Wall": 9}}}})
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))


def check(tmp_path, **kw):
    track(tmp_path / "track.jsonl", **kw)
    r = subprocess.run([sys.executable, "-m", "shotcheck.analyze", str(tmp_path / "track.jsonl"), "--out", str(tmp_path)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    rep = json.loads((tmp_path / "flags.json").read_text())
    return [(fl["kind"], fl["f0"], fl["f1"]) for fl in rep["flags"] if fl["sev"] == "warn"], rep


def test_clean(tmp_path):
    assert check(tmp_path, shots=(2, 4))[0] == []


def test_teleport_and_size_pop(tmp_path):
    def box(t):
        f = round(t * 24) + 1
        return .3 + .05 * t, .5 + (.2 if f == 50 else 0), .3 * (1.4 if f == 100 else 1)
    kinds = check(tmp_path, box=box)[0]
    assert [k for k, _, _ in kinds] == ["teleport", "size-pop"]
    assert kinds[0][1] <= 50 <= kinds[0][2] and kinds[1][1] <= 100 <= kinds[1][2]


# "Half a second" and "90 degrees a second" must mean that at any frame rate, and with --every.
@pytest.mark.parametrize("fps,every", [(24, 1), (24, 2), (24, 3), (30, 1), (60, 1), (60, 4)])
def test_times_are_in_seconds(tmp_path, fps, every):
    def flags(**kw):
        return [k for k, _, _ in check(tmp_path, fps=fps, every=every, **kw)[0]]
    assert flags(shots=(2, 2.3, 4)) == ["flash-shot"]
    assert flags(shots=(2, 2.8, 4)) == []
    assert flags(occluded=lambda t: .9 if 2 <= t < 2.8 else 0) == ["blocked"]
    assert flags(occluded=lambda t: .9 if 2 <= t < 2.3 else 0) == []
    assert "whip" not in flags(yaw=lambda t: 60 * t)
    assert flags(yaw=lambda t: 130 * t) == ["whip"]


def test_every_reports_real_frames(tmp_path):
    _, rep = check(tmp_path, every=2, shots=(2, 2.3, 4))
    assert rep["flags"][0]["msg"].startswith("shot lasts 8 frames (0.33 s)")


def test_timecodes_count_from_the_films_first_frame(tmp_path):
    """A film that starts at frame 1001, of which --frames checked only the part from 1049."""
    track(tmp_path / "track.jsonl", shots=(2, 2.3, 4))
    lines = [json.loads(x) for x in (tmp_path / "track.jsonl").read_text().splitlines()]
    lines[0]["meta"].update(f0=1049, f1=1192, start=1001)
    for r in lines[1:]:
        r["f"] += 1048
    (tmp_path / "track.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    subprocess.run([sys.executable, "-m", "shotcheck.analyze", str(tmp_path / "track.jsonl"), "--out", str(tmp_path)], check=True)
    fl = json.loads((tmp_path / "flags.json").read_text())["flags"][0]
    assert (fl["kind"], fl["f0"], fl["tc"]) == ("flash-shot", 1097, "0:04.00")


@pytest.mark.parametrize("argv,says", [
    (["nope.blend"], "no such file"),
    (["{film}", "--frames", "9"], "not a range"),
    (["{film}", "--every", "0"], "1 or more"),
    (["{film}", "--hero", "("], "valid regular expression"),
    (["{film}", "--annotate"], "needs --video"),
])
def test_bad_arguments(tmp_path, capsys, argv, says):
    film = tmp_path / "a.blend"
    film.write_bytes(b"")
    with pytest.raises(SystemExit) as e:
        cli.main([a.format(film=film) for a in argv])
    assert e.value.code == 2
    assert says in capsys.readouterr().err


def test_blender_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BLENDER", str(tmp_path / "missing"))
    with pytest.raises(SystemExit) as e:
        cli.find_blender()
    assert e.value.code == 2 and "not a program" in capsys.readouterr().err
