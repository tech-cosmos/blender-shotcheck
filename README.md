# blender-shotcheck

Finds shot problems in an animated Blender film from the scene data, without rendering it.

[![the paper boat film with a camera jerk, a size pop and a blocked shot being flagged](https://raw.githubusercontent.com/tech-cosmos/blender-shotcheck/main/docs/preview.webp)](https://tech-cosmos.github.io/blender-shotcheck/)

[Watch the 52-second film](https://tech-cosmos.github.io/blender-shotcheck/). The boat, the
moon and the mistakes are all made by [one script in this repo](https://github.com/tech-cosmos/blender-shotcheck/blob/main/examples/paper_boat/build.py), so you can run the
same check yourself.

Coding agents that build films in Blender usually check them by looking at stills, and a still can't show a camera
that jerks or an object that jumps for one frame. shotcheck steps through every frame, records what the camera sees
(each subject's screen box, how much of it is in frame, how much is hidden behind other objects), finds the cuts, and
flags what a viewer would notice: a camera that jerks, a shot that flashes by, a character that teleports or pops in
size, a subject lost off-screen or blocked, a jump cut. A 3½-minute
film (5,040 frames) took about 4 minutes on a laptop.

## Setup

You need Blender 4.5 LTS or newer and [uv](https://docs.astral.sh/uv/) (or pip).

```sh
uvx --from git+https://github.com/tech-cosmos/blender-shotcheck shotcheck my_film.blend
```

Or install it with `uv tool install git+https://github.com/tech-cosmos/blender-shotcheck`, and run `shotcheck my_film.blend`.

It finds Blender on your `PATH` or in the usual place; otherwise set `BLENDER=/path/to/blender`. `--video` and
`--audio` also need ffmpeg.

## Usage

```sh
shotcheck FILM.blend [OUT_DIR] [options]
```

| Option | What it does |
|---|---|
| `--hero REGEX` | Also treat objects whose names match as subjects (repeatable). Characters rigged with an armature are found on their own. |
| `--ignore REGEX` | Objects that never count as blocking the view, e.g. foliage (repeatable). |
| `--frames A-B` | Check only these frames. |
| `--every N` | Check every Nth frame (faster, coarser). |
| `--rays N` | Occlusion rays per subject per frame (default 24, 0 = off). |
| `--video FILM.mp4` | A render of the whole film: adds a picture strip per flag, and the music rules. |
| `--annotate` | With `--video`: also write `annotated.mp4`, the render with boxes and flags drawn on it. |
| `--audio SONG.wav` | Music for the music rules, if not in the video. |
| `--bpm N` | The music's tempo, if you know it. |
| `--no-sheets` | Skip the picture strips. |
| `--strict` | Exit with status 1 if there are warnings, for scripts and CI. |

The music rules need librosa: install
`"blender-shotcheck[music] @ git+https://github.com/tech-cosmos/blender-shotcheck"` instead.

Blender runs with `--factory-startup` and with scripts inside the file turned off, so your add-ons stay off too. If
the film needs your add-ons and settings, set `SHOTCHECK_ADDONS=1`.

### From a coding agent

Put this in the agent's instructions:

> After you change the film, run `shotcheck film.blend out/` and read the warnings. Fix each one, or say why it is
> meant. `out/flags.json` has the frames.

### Output

- `report.md`: the shot count and one line per flag with its timecode and frames.
- `flags.json`: the same as data: `shots` (first and last frame, main subject, why it starts), `flags`
  (`kind`, `sev` = warn or info, `f0`, `f1`, `tc`, `msg`), and `music` when there is audio.
- `track.jsonl`: one line per frame from the probe (camera, and per subject: box, in-frame share,
  distance, occlusion).
- `sheets/`: with `--video`, five frames around each flag.
- `annotated.mp4`: with `--video --annotate`.

## What it flags

| Rule | Level | When |
|---|---|---|
| flash-shot | warn | a shot shorter than half a second |
| camera-jerk | warn | the camera jumps away and comes back within 3 frames |
| camera-kink | warn | the camera's velocity changes with no easing (a dolly that starts or stops dead) |
| whip | warn | the camera turns faster than 90°/s for several frames (judders at 24 fps) |
| teleport | warn | a subject leaves its own path for a frame or two |
| size-pop | warn | a subject's size jumps more than its distance explains, for 1–3 frames |
| pop-in / pop-out | warn | a subject is shown or hidden mid-shot |
| lost-subject | warn | the shot's main subject is mostly out of frame for half a second |
| blocked | warn | the main subject is more than half hidden for half a second |
| jump-cut | warn | a cut to nearly the same framing of the same subject |
| off-beat-cut, missed-hit | info | a cut away from the music's beat; a loud hit with no cut (needs `--video` or `--audio`) |
| scale-ramp, strobe, direction-flip, eye-jump, empty-end, no-subject | info | worth a look, often intended (no subject anywhere in the film is a warning) |

Cuts are scene changes in the sequencer, camera switches (markers bound to cameras), and one camera
jumping in a single frame.

## How well it works

Each test film has mistakes planted on known frames and "controls": moments built to look like a mistake
but fine (an eased whip, a subject walking behind a pillar for a moment). A mistake counts as caught only
when the right rule fires within 3 frames of it (a jerk reported as a kink, or the other way round, counts). Any warning that matches neither counts as false.

The first numbers below are the first run on films the tool had never seen. The second are after fixing
what that run found. The first run is the honest one; the second shows what was fixable.

| Films | Mistakes caught | Controls flagged | Other false warnings | Cuts found exactly |
|---|---|---|---|---|
| 18 films written by another AI agent (GPT-6.3 Astra) | 53/59, then 59/59 | 0/58 after | 0 after | 76/76 |
| 6 more of its films, kept back until the tool was tuned | **30/38**, then 36/38 | **10/44**, then 2/44 | **6**, then 1 | 54/54 |
| 6 more, made after all tuning, in new genres (dialogue, product, car chase, fish school, exploded motor, documentary); not tuned on | **35/36** | **4/48** | **1** | 44/44 |
| the bundled scripted films (`bench/`) | 10/10 | – | 0 | 12/12 |
| the paper boat film (`examples/`) | 6/6, plus a jump cut made by accident | – | 0 | 7/7 |
| a 3:30 music film (5,040 frames), 8 planted mistakes, twice | **4/8 and 7/8**, then 8/8 and 8/8 | – | 0 new | 43/43 |

The second numbers were all measured again on version 0.1.0.

It was also run on 12 public files from Blender's demo files and Blender Studio. None has planted mistakes,
so these runs test false alarms, cut finding and crashes. (They were run
just before 0.1.0 and not again since.) On the first run, one grease-pencil film
(Cowboi) showed 41 cuts that were really a zoom, plus 51 false warnings. The other files added 10 more
false warnings, and Sintel and Charge got boxes on the wrong objects. After the fixes:

| File | Warnings now |
|---|---|
| Sprite Fright 030_0020_A, Ellie, Bike Ride, Charge 050_0160, Tiger (first 961 of 1,960 frames) | none |
| Big Buck Bunny rabbit / squirrel | 1 / 3, all real or arguable (rabbit leaves the frame; a fast whip) |
| Cowboi (scene strips, grease pencil) | 3 camera warnings at a hard stop, all arguable; 8 of 8 cuts found, plus one wrong cut where the lens jumps 33% in one frame mid-move |
| Race Spaceship | 1 arguable (the ship leaves the frame for 0.7 s) |
| Sintel bamboo shot | 1 real (she runs behind bamboo) |
| Text Morph | "no subject anywhere": its geometry nodes build nothing in Blender 5.0 |
| string_to_curves | Blender itself crashes loading it; shotcheck says so |

Tiger takes about 1.2 s a frame (mesh-cache and smoothing modifiers), so about 40 minutes for the whole film;
the run was stopped halfway.

What it still gets wrong in the held-back films: small teleports hidden in handheld shake, a dance or a
butterfly's wingbeat (and once, wings folding read as a teleport); a subject that starts hidden on purpose,
behind a doorway or inside an assembled motor (`blocked`); one deliberate small reframe read as a
jump-cut; and an intended 127°/s whip, which is past the 90°/s judder line it warns at.

Run the bundled films yourself:

```sh
git clone https://github.com/tech-cosmos/blender-shotcheck && cd blender-shotcheck
uv run python bench/run_bench.py --build out
```

And the film from the video, first with its mistakes and then without:

```sh
blender -b --factory-startup --python examples/paper_boat/build.py -- --out boat.blend
blender -b --factory-startup --python examples/paper_boat/build.py -- --out boat-fixed.blend --fixed
uv run shotcheck boat.blend
uv run shotcheck boat-fixed.blend
```

CI runs all of these on Linux with Blender 4.5, 5.2 and 5.3, and on Windows with 5.3. The other test films were run on
a Mac with Blender 5.0.

## Limits

- It sees what the scene says, not the picture: particles, volumes, shader effects and compositing are
  invisible to it, and so is taste.
- See-through surfaces (glass, transparent glows) count as blocking the view. Volume-only objects and
  objects hidden from the camera are skipped.
- Rigs that build their meshes with scripts embedded in the file (some studio rigs) are empty unless you
  allow those scripts, which you should only do for files you trust.
- Heavy production files with many characters are slow (about 15 s a frame with 87 rigs); use
  `--every 2` or `--frames`.
- The music checks assume one tempo; pass `--bpm` for a song you know.
- Every rigged mesh is a subject, so a big rigged prop (a bamboo stalk that sways) can become a shot's main
  subject instead of the character, and the rules about the main subject then judge the stalk.
- Handheld cameras: small teleports and size pops inside the shake can be missed, since the shake sets
  how big a jump has to be before it counts.

## Licence

GPL-3.0-or-later, like Blender add-ons and scripts that use its Python API.
