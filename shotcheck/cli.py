# SPDX-License-Identifier: GPL-3.0-or-later
"""The shotcheck command: run the probe inside Blender, then the analysis."""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys

from shotcheck import __version__

HERE = os.path.dirname(os.path.abspath(__file__))
EPILOG = """environment:
  BLENDER             path to Blender, if it is not on your PATH or in the usual place
  SHOTCHECK_ADDONS=1  keep your add-ons on (they are off by default; some films need them)

exit status: 0 done, 1 done and --strict found warnings, 2 could not check the film"""


def die(msg):
    print(f"shotcheck: {msg}", file=sys.stderr)
    sys.exit(2)


def version_key(path):
    return [int(n) for n in re.findall(r"\d+", path)]


def find_blender():
    env = os.environ.get("BLENDER")
    if env:
        found = shutil.which(env)
        return found or die(f"BLENDER is set to {env}, which is not a program")
    found = shutil.which("blender")
    if found:
        return found
    usual = ["/Applications/Blender.app/Contents/MacOS/Blender",
             os.path.expanduser("~/Applications/Blender.app/Contents/MacOS/Blender"),
             *sorted(glob.glob(r"C:\Program Files\Blender Foundation\Blender *\blender.exe"), key=version_key, reverse=True),
             "/snap/bin/blender"]
    for p in usual:
        if os.path.exists(p):
            return p
    die("Blender not found; put it on your PATH or set BLENDER=/path/to/blender")


def frame_range(text):
    m = re.fullmatch(r"(\d+)-(\d+)", text)
    if not m or int(m[1]) > int(m[2]):
        raise argparse.ArgumentTypeError(f"{text!r} is not a range like 100-250")
    return text


def at_least(low):
    def check(text):
        try:
            if int(text) >= low:
                return int(text)
        except ValueError:
            pass
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of {low} or more")
    return check


def regex(text):
    try:
        re.compile(text)
    except re.error as e:
        raise argparse.ArgumentTypeError(f"{text!r} is not a valid regular expression: {e}")
    return text


def parser():
    ap = argparse.ArgumentParser(prog="shotcheck", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=EPILOG,
                                 description="Find shot problems in an animated Blender film, without rendering it.")
    ap.add_argument("film", help="the .blend file")
    ap.add_argument("out", nargs="?", help="folder for the results (default: FILM-shotcheck next to the film)")
    ap.add_argument("--hero", metavar="REGEX", action="append", default=[], type=regex,
                    help="also treat objects whose names match as subjects (repeatable); characters rigged with an "
                         "armature are found on their own")
    ap.add_argument("--ignore", metavar="REGEX", action="append", default=[], type=regex,
                    help="objects that never count as blocking the view, like foliage (repeatable)")
    ap.add_argument("--frames", metavar="A-B", type=frame_range, help="check only these frames")
    ap.add_argument("--every", metavar="N", type=at_least(1), default=1, help="check every Nth frame (faster, coarser)")
    ap.add_argument("--rays", metavar="N", type=at_least(0), default=24,
                    help="rays per subject per frame for the blocked rule (default 24, 0 = off)")
    ap.add_argument("--video", metavar="MP4", help="a render of the whole film: adds a picture strip per flag and the music rules")
    ap.add_argument("--annotate", action="store_true", help="with --video, also write annotated.mp4 with the boxes and flags")
    ap.add_argument("--audio", metavar="FILE", help="the film's music, if it is not in the video")
    ap.add_argument("--bpm", metavar="N", type=float, help="the music's tempo, if you know it")
    ap.add_argument("--no-sheets", action="store_true", help="skip the picture strips")
    ap.add_argument("--strict", action="store_true", help="exit with status 1 if there are warnings")
    ap.add_argument("--version", action="version", version=f"shotcheck {__version__}")
    return ap


def probe(blender, args, track, log):
    """Run probe.py inside Blender. Returns the number of frames it recorded."""
    cmd = [blender, "-b"]
    if os.environ.get("SHOTCHECK_ADDONS") != "1":
        cmd += ["--factory-startup", "--disable-autoexec"]
    cmd += [args.film, "--python-exit-code", "1", "--python", os.path.join(HERE, "probe.py"),
            "--", "--out", track, "--every", str(args.every), "--rays", str(args.rays)]
    for name in ("hero", "ignore"):
        for rx in getattr(args, name):
            cmd.append(f"--{name}={rx}")
    if args.frames:
        cmd.append(f"--frames={args.frames}")
    with open(log, "w", encoding="utf-8", errors="replace") as fh:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             encoding="utf-8", errors="replace")
        for line in p.stdout:
            fh.write(line)
            if line.startswith("[probe]"):
                print(line.rstrip()[:300], flush=True)
        rc = p.wait()
    frames = 0
    if os.path.exists(track):
        with open(track, encoding="utf-8") as fh:
            frames = sum(1 for line in fh if '"f":' in line and line.endswith("\n"))
    if rc:
        text = open(log, encoding="utf-8").read()
        if rc < 0 or rc >= 128 or "Segmentation fault" in text or "EXCEPTION_ACCESS_VIOLATION" in text:
            print(f"shotcheck: Blender crashed (exit {rc}) after {frames} frames; see {log}", file=sys.stderr)
        else:
            tail = [ln for ln in text.splitlines() if not ln.startswith("[probe]")][-15:]
            print(f"shotcheck: the probe failed (exit {rc}) after {frames} frames; last lines of {log}:", *tail,
                  sep="\n", file=sys.stderr)
        if frames < 2:
            sys.exit(2)
        print(f"shotcheck: analysing the {frames} frames that were recorded", file=sys.stderr)
        drop_torn_line(track)
    if not frames:
        die(f"the probe recorded no frames; see {log}")
    return frames


def drop_torn_line(track):
    """A killed Blender can leave half a line at the end of the track."""
    with open(track, encoding="utf-8") as fh:
        lines = [line for line in fh if line.endswith("\n")]
    with open(track, "w", encoding="utf-8") as fh:
        fh.writelines(lines)


def main(argv=None):
    ap = parser()
    args = ap.parse_args(argv)
    if not os.path.isfile(args.film):
        die(f"no such file: {args.film}")
    if not args.film.endswith(".blend"):
        die(f"not a .blend file: {args.film}")
    for f in (args.video, args.audio):
        if f and not os.path.isfile(f):
            die(f"no such file: {f}")
    if args.annotate and not args.video:
        ap.error("--annotate needs --video")
    if (args.video or args.audio) and not shutil.which("ffmpeg"):
        die("--video and --audio need ffmpeg")
    blender = find_blender()
    out = args.out or args.film[:-len(".blend")] + "-shotcheck"
    os.makedirs(out, exist_ok=True)
    track = os.path.join(out, "track.jsonl")
    for name in ("track.jsonl", "report.md", "flags.json", "annotated.mp4"):    # never report an older film's results
        if os.path.exists(os.path.join(out, name)):
            os.remove(os.path.join(out, name))
    probe(blender, args, track, os.path.join(out, "probe.log"))

    cmd = [sys.executable, "-m", "shotcheck.analyze", track, "--out", out]
    for name in ("video", "audio", "bpm"):
        if getattr(args, name):
            cmd += [f"--{name}", str(getattr(args, name))]
    if args.no_sheets:
        cmd.append("--no-sheets")
    if subprocess.run(cmd).returncode:
        sys.exit(2)
    if args.annotate:
        if subprocess.run([sys.executable, "-m", "shotcheck.annotate", track, os.path.join(out, "flags.json"),
                           args.video, os.path.join(out, "annotated.mp4")]).returncode:
            sys.exit(2)
    print(f"\nfull report: {os.path.join(out, 'report.md')}")
    if args.strict:
        with open(os.path.join(out, "flags.json"), encoding="utf-8") as fh:
            if any(fl["sev"] == "warn" for fl in json.load(fh)["flags"]):
                sys.exit(1)
