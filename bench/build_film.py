"""Build shotcheck test films headless, with a ground-truth JSON next to each.

  blender -b --python build_film.py -- --variant clean|mistakes|persp|ortho|nocam|noarm|seq --out film.blend

Variants
  clean     25 s multi-shot film: rigged capsule 'Walker' (armature 'WalkerRig'), props 'Lamp' and 'Crate',
            cameras switched by timeline markers bound to cameras (wide, dolly, pan, push-in close, wide).
  mistakes  clean plus 8 planted mistakes (see TRUTH below).
  persp     10 s single shot, perspective camera that pans (Track To), one planted teleport at f120.
  ortho     same with a static orthographic camera.
  nocam     clean scene with every camera and marker removed.
  noarm     no armature: props only, static camera (run without --hero).
  seq       master scene whose sequencer holds two scene strips (scene A 1-120, scene B 1-96).
"""
import argparse
import json
import math
import sys

import bmesh
import bpy
from mathutils import Matrix, Vector

argv = sys.argv[sys.argv.index("--") + 1:]
ap = argparse.ArgumentParser()
ap.add_argument("--variant", required=True)
ap.add_argument("--out", required=True)
args = ap.parse_args(argv)
V = args.variant

bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
sc.name = "Film"
FPS = 24
N = 240 if V in ("persp", "ortho") else 600
sc.render.fps = FPS
sc.frame_start, sc.frame_end = 1, N
sc.render.resolution_x, sc.render.resolution_y = 1280, 720
truth = {"variant": V, "fps": FPS, "frames": [1, N], "cuts": [], "mistakes": []}


def link(ob, scene=None):
    (scene or sc).collection.objects.link(ob)
    return ob


def xw(f):
    """Walker x position: constant walk along +X."""
    if N == 600:
        return -10 + 20 * (f - 1) / (N - 1)
    return -3 + 6 * (f - 1) / (N - 1)


def mesh_from_bm(name, bm):
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    return bpy.data.objects.new(name, me)


def make_walker(scene=None, name="Walker"):
    R, rings, H = 16, 19, 1.8
    verts, faces = [], []
    for i in range(rings):
        z = i * H / (rings - 1)
        t = z / H
        r = 0.3 * math.sqrt(max(0.05, 1 - (2 * t - 1) ** 8))
        for j in range(R):
            a = 2 * math.pi * j / R
            verts.append((r * math.cos(a), r * math.sin(a), z))
    for i in range(rings - 1):
        for j in range(R):
            faces.append((i * R + j, i * R + (j + 1) % R, (i + 1) * R + (j + 1) % R, (i + 1) * R + j))
    verts += [(0, 0, 0), (0, 0, H)]
    bot, top = len(verts) - 2, len(verts) - 1
    for j in range(R):
        faces.append((bot, (j + 1) % R, j))
        faces.append((top, (rings - 1) * R + j, (rings - 1) * R + (j + 1) % R))
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    body = link(bpy.data.objects.new(name, me), scene)
    arm = bpy.data.armatures.new(name + "Rig")
    rig = link(bpy.data.objects.new(name + "Rig", arm), scene)
    bpy.context.window_manager  # noqa
    vl = (scene or sc).view_layers[0]
    vl.objects.active = rig
    with bpy.context.temp_override(scene=scene or sc, view_layer=vl, active_object=rig, object=rig):
        bpy.ops.object.mode_set(mode="EDIT")
        prev = None
        for bn, z0, z1 in (("Root", 0, 0.6), ("Mid", 0.6, 1.2), ("Top", 1.2, 1.8)):
            eb = arm.edit_bones.new(bn)
            eb.head, eb.tail = (0, 0, z0), (0, 0, z1)
            if prev:
                eb.parent, eb.use_connect = prev, True
            prev = eb
        bpy.ops.object.mode_set(mode="OBJECT")
    groups = {bn: body.vertex_groups.new(name=bn) for bn in ("Root", "Mid", "Top")}
    for v in me.vertices:
        z = v.co.z
        for bn, c in (("Root", 0.3), ("Mid", 0.9), ("Top", 1.5)):
            w = max(0.0, 1 - abs(z - c) / 0.6)
            if w > 0:
                groups[bn].add([v.index], w, "REPLACE")
    mod = body.modifiers.new("Armature", "ARMATURE")
    mod.object = rig
    body.parent = rig
    for pb in rig.pose.bones:
        pb.rotation_mode = "XYZ"
    return body, rig


def animate_walker(rig, f_range, x_of):
    for f in f_range:
        rig.location = (x_of(f), 0, 0.02 + 0.05 * abs(math.sin(math.pi * f / 12)))
        rig.keyframe_insert("location", frame=f)
        if f % 3 == 1:
            for bn, amp in (("Mid", 8), ("Top", 12)):
                pb = rig.pose.bones[bn]
                pb.rotation_euler = (0, math.radians(amp * math.sin(2 * math.pi * f / 24)), 0)
                pb.keyframe_insert("rotation_euler", frame=f)


def make_props(scene=None):
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=12, radius1=0.05, radius2=0.05, depth=1.4,
                          matrix=Matrix.Translation((0, 0, 0.7)))
    bmesh.ops.create_cone(bm, cap_ends=True, segments=16, radius1=0.35, radius2=0.1, depth=0.35,
                          matrix=Matrix.Translation((0, 0, 1.5)))
    lamp = link(mesh_from_bm("Lamp", bm), scene)
    lamp.location = (3, 2, 0)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=0.8, matrix=Matrix.Translation((0, 0, 0.4)))
    crate = link(mesh_from_bm("Crate", bm), scene)
    crate.location = (-4, 1.5, 0)
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=30)
    link(mesh_from_bm("Ground", bm), scene)
    return lamp, crate


def look(cam, target):
    d = Vector(target) - cam.location
    cam.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()


def camera(name, loc, target=None, lens=35.0, scene=None):
    c = link(bpy.data.objects.new(name, bpy.data.cameras.new(name)), scene)
    c.data.lens = lens
    c.location = loc
    if target is not None:
        look(c, target)
    return c


def bind(frame, cam, scene=None):
    m = (scene or sc).timeline_markers.new(f"F_{frame:03d}", frame=frame)
    m.camera = cam


def smooth(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def add_light(scene=None):
    l = link(bpy.data.objects.new("Sun", bpy.data.lights.new("Sun", "SUN")), scene)
    l.rotation_euler = (0.6, 0.2, 0.5)


# ---------------------------------------------------------------------------------------------- films
if V in ("clean", "mistakes", "nocam"):
    body, rig = make_walker()
    animate_walker(rig, range(1, N + 1), xw)
    lamp, crate = make_props()
    add_light()
    wide = camera("CamWide", (0, -22, 4), (0, 0, 1), 35)
    dolly = camera("CamDolly", (xw(1), -7, 1.6), (xw(1), 0, 1), 35)
    for f in range(1, N + 1):
        dolly.location = (xw(f), -7, 1.6)
        dolly.keyframe_insert("location", frame=f)
    pan = camera("CamPan", (2, -9, 1.7), None, 35)
    tgt = link(bpy.data.objects.new("PanTarget", None))
    for f in range(1, N + 1):
        tgt.location = (xw(f), 0, 1.0)
        tgt.keyframe_insert("location", frame=f)
    con = pan.constraints.new("TRACK_TO")
    con.target, con.track_axis, con.up_axis = tgt, "TRACK_NEGATIVE_Z", "UP_Y"
    close = camera("CamClose", (xw(1), -4.5, 1.2), (xw(1), 0, 1.0), 50)
    for f in range(1, N + 1):
        dist = 4.5 - 1.7 * smooth((f - 409) / 119)
        close.location = (xw(f), -dist, 1.2)
        look(close, (xw(f), 0, 1.0))
        close.keyframe_insert("location", frame=f)
        close.keyframe_insert("rotation_euler", frame=f)
    sc.camera = wide
    plan = [(1, wide), (121, dolly), (265, pan), (409, close), (529, wide)]
    if V == "mistakes":
        wide2 = camera("CamWide2", (0.4, -21.6, 4), (1.5, 0, 1), 35)
        plan += [(60, wide2), (380, close), (388, pan)]
        plan.sort(key=lambda p: p[0])
        M = truth["mistakes"]
        M.append(dict(id="jump-cut", frames=[60, 60], kind="jump-cut",
                      note="CamWide -> CamWide2 (0.4 m, ~4 deg), same walker framing"))
        # vanish: walker body hidden from render for one frame
        for f, hide in ((149, False), (150, True), (151, False)):
            body.hide_render = hide
            body.keyframe_insert("hide_render", frame=f)
        M.append(dict(id="vanish", frames=[150, 150], kind="pop-out", note="Walker hide_render on f150"))
        # camera jerk: the dolly bumps 0.15 m sideways + 0.1 m up for frames 185-186
        for f in (185, 186):
            dolly.location = (xw(f) + 0.15, -7, 1.7)
            dolly.keyframe_insert("location", frame=f)
        M.append(dict(id="camera-jerk", frames=[185, 187], kind="camera-jerk", note="dolly offset (+0.15, 0, +0.1) on f185-186"))
        # size pop: walker scaled 1.3x for frames 220-221
        for f, s in ((219, 1.0), (220, 1.3), (221, 1.3), (222, 1.0)):
            rig.scale = (s, s, s)
            rig.keyframe_insert("scale", frame=f)
        M.append(dict(id="size-pop", frames=[220, 222], kind="size-pop", note="WalkerRig scale 1.3 on f220-221"))
        # teleport: walker jumps 0.8 m up for f320
        rig.location = (xw(320), 0, 0.8)
        rig.keyframe_insert("location", frame=320)
        M.append(dict(id="teleport", frames=[320, 321], kind="teleport", note="WalkerRig z +0.8 on f320 (CamPan shot)"))
        M.append(dict(id="flash-shot", frames=[380, 387], kind="flash-shot", note="CamClose for 8 frames (0.33 s) inside the pan shot"))
        # camera turns away: the push-in yaws +75 deg (6-frame ease) for ~1 s, then back
        for f in range(440, 485):
            yaw = 75 * (smooth((f - 444) / 6) - smooth((f - 472) / 6))
            dist = 4.5 - 1.7 * smooth((f - 409) / 119)
            close.location = (xw(f), -dist, 1.2)
            look(close, (xw(f), 0, 1.0))
            close.rotation_euler.z += math.radians(yaw)
            close.keyframe_insert("rotation_euler", frame=f)
        M.append(dict(id="turn-away", frames=[447, 475], kind="lost-subject", note="CamClose yaws 75 deg 444-450, holds, back 472-478"))
        # wall: walker passes behind it in the last wide shot around f560
        P = Vector((xw(560), 0, 0.9))
        C = wide.location
        W = C + 0.55 * (P - C)
        bm = bmesh.new()
        bmesh.ops.create_cube(bm, size=1.0)
        wall = link(mesh_from_bm("Wall", bm))
        wall.location = (W.x, W.y, 2.0)
        wall.scale = (0.45, 0.1, 4.0)
        M.append(dict(id="wall", frames=[548, 572], kind="blocked", note="static 0.45 m wall at 55% of the way from CamWide to the walker at f560"))
    for f, cam in plan:
        bind(f, cam)
    truth["cuts"] = sorted(f for f, _ in plan if f > 1)
    if V == "nocam":
        for m in list(sc.timeline_markers):
            sc.timeline_markers.remove(m)
        for ob in [o for o in sc.objects if o.type == "CAMERA"]:
            bpy.data.objects.remove(ob)
        sc.camera = None
        truth["cuts"] = []

elif V in ("persp", "ortho"):
    body, rig = make_walker()
    animate_walker(rig, range(1, N + 1), xw)
    lamp, crate = make_props()
    add_light()
    if V == "persp":
        cam = camera("Cam", (0, -8, 1.5), None, 35)
        tgt = link(bpy.data.objects.new("Target", None))
        for f in range(1, N + 1):
            tgt.location = (0.6 * xw(f), 0, 1.0)
            tgt.keyframe_insert("location", frame=f)
        con = cam.constraints.new("TRACK_TO")
        con.target, con.track_axis, con.up_axis = tgt, "TRACK_NEGATIVE_Z", "UP_Y"
    else:
        cam = camera("Cam", (0, -10, 1.2), (0, 0, 1.2), 35)
        cam.data.type = "ORTHO"
        cam.data.ortho_scale = 10.0
    sc.camera = cam
    rig.location = (xw(120), 0, 0.6)
    rig.keyframe_insert("location", frame=120)
    truth["mistakes"].append(dict(id="teleport", frames=[120, 121], kind="teleport", note="WalkerRig z 0.6 on f120"))

elif V == "noarm":
    lamp, crate = make_props()
    add_light()
    for f in range(1, N + 1):
        crate.location = (-4 + 8 * (f - 1) / (N - 1), 1.5, 0)
        crate.keyframe_insert("location", frame=f)
    sc.camera = camera("Cam", (0, -14, 3), (0, 0, 0.8), 35)

elif V == "seq":
    a = bpy.data.scenes.new("ShotA")
    b = bpy.data.scenes.new("ShotB")
    for s, n in ((a, 120), (b, 96)):
        s.render.fps = FPS
        s.frame_start, s.frame_end = 1, n
        s.render.resolution_x, s.render.resolution_y = 1280, 720
        body, rig = make_walker(s)
        animate_walker(rig, range(1, n + 1), lambda f: -3 + 6 * (f - 1) / 119)
        s.camera = camera("Cam" + s.name, (0, -9 if s is a else -5, 1.5), (0, 0, 1), 35, s)
    sc.frame_end = 216
    se = sc.sequence_editor_create()
    coll = se.strips if hasattr(se, "strips") else se.sequences
    coll.new_scene("A", a, channel=1, frame_start=1)
    coll.new_scene("B", b, channel=1, frame_start=121)
    truth["cuts"] = [121]

bpy.ops.wm.save_as_mainfile(filepath=args.out)
json.dump(truth, open(args.out.replace(".blend", ".truth.json"), "w"), indent=1)
print("[build] wrote", args.out, "cuts", truth["cuts"], "mistakes", [m["id"] for m in truth["mistakes"]])
