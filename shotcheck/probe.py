# SPDX-License-Identifier: GPL-3.0-or-later
"""Record what the camera sees on every frame of a Blender film, without rendering.

Run headless:
  blender -b film.blend --python probe.py -- --out track.jsonl [--hero REGEX ...] [--every 1] [--rays 24]

It follows the master scene's sequencer (scene strips) if there is one, otherwise the active scene.
For every frame it writes one JSON line: the shot (scene + local frame), the camera, and for each hero
object its projected screen box, how much of it is inside the frame, its distance and how much of it
is hidden behind other objects (by ray casts to sample vertices).

Subjects are characters (all the meshes one armature deforms, grouped) plus any object whose name matches --hero.
"""
import argparse
import json
import re
import sys
import time

import bpy
import numpy as np
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
ap = argparse.ArgumentParser()
ap.add_argument("--out", required=True)
ap.add_argument("--hero", action="append", default=[])
ap.add_argument("--ignore", action="append", default=[], help="occluders to ignore (regex)")
ap.add_argument("--every", type=int, default=1)
ap.add_argument("--rays", type=int, default=24, help="occlusion rays per hero per frame (0 = off)")
ap.add_argument("--max-verts", type=int, default=3000)
ap.add_argument("--frames", default="", help="master frame range a-b")
args = ap.parse_args(argv)

hero_res = [re.compile(h) for h in args.hero]
ignore_res = [re.compile(h) for h in args.ignore]


def canon(name):
    """Same character in different scenes: 'Solar.005' -> 'Solar', 'Solar spine.002' -> 'Solar spine'."""
    return re.sub(r"\.\d{3}$", "", name)


GEOM = {"MESH", "GREASEPENCIL", "GPENCIL"}


def rig_of(ob, depth=0):
    """The armature that deforms or carries a mesh, if any: an armature modifier, an armature parent, or
    (eyes, props) a parent mesh that has one."""
    if ob.type not in GEOM or depth > 8:
        return None
    for m in ob.modifiers:
        if m.type in ("ARMATURE", "GREASE_PENCIL_ARMATURE") and getattr(m, "object", None):
            return m.object
    if ob.parent:
        if ob.parent.type == "ARMATURE":
            return ob.parent
        return rig_of(ob.parent, depth + 1)
    return None


def rigs_of(ob):
    """Every armature that moves a mesh: a body often has a face rig and a body rig (two armature modifiers)."""
    rigs = [m.object for m in getattr(ob, "modifiers", [])
            if m.type in ("ARMATURE", "GREASE_PENCIL_ARMATURE") and getattr(m, "object", None)]
    first = rig_of(ob)
    return rigs + ([first] if first is not None and first not in rigs else [])


def rendered_collections(sc):
    """Collections the render shows: in the view layer, and neither they nor a parent are render-hidden."""
    keep = set()

    def walk(lc):
        if lc.exclude or lc.collection.hide_render:
            return
        keep.add(lc.collection.as_pointer())
        for ch in lc.children:
            walk(ch)
    walk(sc.view_layers[0].layer_collection)
    return keep


def root_of(ob):
    while ob.parent:
        ob = ob.parent
    return ob


def hero_root(ob):
    """A --hero object is grouped with the topmost ancestor that also matches --hero (a hull and its parts)."""
    top, p = ob, ob.parent
    while p:
        if any(r.search(p.name) for r in hero_res):
            top = p
        p = p.parent
    return top


def subjects_in(sc, dg):
    """A subject is one character (all meshes one armature deforms) or one object named by --hero.
    Names lose Blender's .001 suffix when that stays unique in the scene, so the same character keeps its
    name across scenes ('Solar.005' -> 'Solar') while a crowd of 'RIG-Sprite.024', '.025' stays apart.
    Returns {name: members} and {name: the collection-instance empty that places each member, or None}."""
    # Only objects the render shows: proxies and deform cages often sit in render-hidden collections.
    shows = rendered_collections(sc)
    cands = [(ob, None) for ob in sc.objects if any(c.as_pointer() in shows for c in ob.users_collection)]
    # Characters inside a collection instance (an empty that instances a linked character's collection)
    # are not in sc.objects; the depsgraph lists them with the empty that places them.
    seen = set()
    for inst in dg.object_instances:
        host = inst.parent.original if inst.is_instance and inst.parent else None
        if host is None or host.instance_type != "COLLECTION":
            continue
        ob = inst.object.original
        if ob.type in GEOM and not ob.hide_render and (host.name_full, ob.name_full) not in seen:
            seen.add((host.name_full, ob.name_full))
            cands.append((ob, host))
    # Join rigs that move the same mesh (a face rig and a body rig), so one character is one subject.
    up = {}

    def find(r):
        while up.get(r, r) != r:
            r = up[r]
        return r
    for ob, host in cands:
        names = [r.name_full for r in rigs_of(ob)]
        for n in names[1:]:
            if find(n) != find(names[0]):
                up[find(n)] = find(names[0])
    # Group by the rig object itself: linked libraries can hold different objects with the same name, so
    # names alone would merge separate characters. name_full adds the library when it is needed. A rig
    # that comes in with its instance (none of its joined rigs is in the scene) is one character per instance.
    groups, hosts, uses, per_instance = {}, {}, {}, set()
    scene_rigs = {find(o.name_full) for o in sc.objects if o.type == "ARMATURE"}
    for ob, host in cands:
        rig = rig_of(ob)
        if rig is not None:
            key = find(rig.name_full)
            if host is not None and key not in scene_rigs:
                key = f"{key} in {host.name_full}"
                per_instance.add(key)
            for r in rigs_of(ob):
                uses.setdefault(key, {}).setdefault(r.name_full, 0)
                uses[key][r.name_full] += 1
        elif any(r.search(ob.name) for r in hero_res):
            key = hero_root(ob).name_full
        else:
            continue
        groups.setdefault(key, []).append(ob)
        hosts.setdefault(key, []).append(host.name_full if host else None)
    # a joined character is named after the rig that moves most of its meshes ('RabbitRig', not its face rig)
    for key in list(groups):
        if key in uses and key not in per_instance:
            best = max(uses[key], key=lambda r: (uses[key][r], r == key))
            if best not in groups:
                groups[best], hosts[best] = groups.pop(key), hosts.pop(key)
    by_list = {id(groups[k]): hosts[k] for k in groups}
    # a rig deforming exactly one mesh is named after that mesh ('Hero spine' -> 'Hero')
    named = {}
    for key, members in groups.items():
        named[members[0].name_full if len(members) == 1 else key] = members
    short = [re.sub(r" \[.*\]$", "", n) for n in named]
    named = {(sn if short.count(sn) == 1 else n): m for sn, (n, m) in zip(short, named.items())}
    stems = [canon(n) for n in named]
    subs = {(canon(n) if stems.count(canon(n)) == 1 else n): m for n, m in named.items()}
    return subs, {k: by_list[id(m)] for k, m in subs.items()}


def seq_strips(se):
    """Sequencer strips: Blender 5 calls them strips_all, 4.x sequences_all."""
    return se.strips_all if hasattr(se, "strips_all") else se.sequences_all


# Timeline: master sequencer or a single scene.
master = None
for s in bpy.data.scenes:
    if s.sequence_editor and any(st.type == "SCENE" for st in seq_strips(s.sequence_editor)):
        master = s
        break

if master:
    strips = sorted((st for st in seq_strips(master.sequence_editor) if st.type == "SCENE" and not st.mute),
                    key=lambda st: (st.frame_final_start, -st.channel))
    f0, f1 = master.frame_start, master.frame_end
    fps = master.render.fps / master.render.fps_base
else:
    strips = []
    sc = bpy.context.scene
    f0, f1 = sc.frame_start, sc.frame_end
    fps = sc.render.fps / sc.render.fps_base
    if sc.sequence_editor and any(st.type in ("MOVIE", "IMAGE") and not st.mute for st in seq_strips(sc.sequence_editor)):
        print(f"[probe] WARNING {sc.name}'s sequencer plays movie/image strips, so a render shows those; this "
              f"checks the 3D scene's own camera instead.", flush=True)

# Particle systems (fur, grass) cost seconds a frame to evaluate and do not move a subject's box.
for ob in bpy.data.objects:
    for m in ob.modifiers:
        if m.type == "PARTICLE_SYSTEM":
            try:
                m.show_viewport = False
            except (AttributeError, RuntimeError):   # linked, not editable
                pass

start = f0      # the film's first frame: timecodes, and the frames of a rendered video, count from here
if args.frames:
    a, b = args.frames.split("-")
    f0, f1 = int(a), int(b)


def shot_at(f):
    """Scene, scene-local frame and the strip's camera override (None: use the scene's camera, read after
    frame_set, because timeline markers bound to cameras switch scene.camera only when the frame is set)."""
    if not master:
        return bpy.context.scene, f, None
    best = None
    for st in strips:
        if st.frame_final_start <= f < st.frame_final_end:
            if best is None or st.channel > best.channel:
                best = st
    if best is None:
        return None, None, None
    sc = best.scene
    local = int(round(f - best.frame_start + sc.frame_start))
    return sc, local, best.scene_camera


hero_cache = {}


def heroes(sc, dg):
    if sc.name not in hero_cache:
        hero_cache[sc.name], host_cache[sc.name] = subjects_in(sc, dg)
        names = list(hero_cache[sc.name])
        print(f"[probe] {sc.name}: {len(names)} subjects {names[:30]}", flush=True)
        if not names:
            print(f"[probe] WARNING {sc.name}: no subjects. Subjects are meshes deformed by an armature, or "
                  f"objects whose names match --hero REGEX.", flush=True)
        owner = {}
        for k, members in hero_cache[sc.name].items():
            for ob in members:
                owner[ob.name_full] = k
        owner_cache[sc.name] = owner
        # a --hero object's own hierarchy (hull, cockpit, engines) never blocks it
        family_cache[sc.name] = {k: {root_of(m).name_full for m in members}
                                 for k, members in hero_cache[sc.name].items() if rig_of(members[0]) is None}
    return hero_cache[sc.name]


owner_cache = {}
family_cache = {}
host_cache = {}
_see = {}


def see_through(ob):
    """Objects a ray should pass: invisible to the camera, or only volume materials (fog, light shafts)."""
    if ob.name not in _see:
        mats = [sl.material for sl in getattr(ob, "material_slots", []) if sl.material]

        def volume_only(m):
            if not (m.use_nodes and m.node_tree):
                return False
            outs = [n for n in m.node_tree.nodes if n.type == "OUTPUT_MATERIAL"]
            return bool(outs) and all(not o.inputs["Surface"].is_linked and o.inputs["Volume"].is_linked for o in outs)

        _see[ob.name] = (not getattr(ob, "visible_camera", True)) or (bool(mats) and all(volume_only(m) for m in mats))
    return _see[ob.name]


rng = np.random.default_rng(7)
sample_cache = {}


def gp_mat_unseen(m):
    """A grease-pencil material that draws nothing: hidden, or neither a visible stroke nor a visible fill."""
    gp = getattr(m, "grease_pencil", None) if m else None
    if gp is None:
        return False
    return gp.hide or ((not gp.show_stroke or gp.color[3] < 0.01) and (not gp.show_fill or gp.fill_color[3] < 0.01))


def gp_points(ob_eval):
    """Stroke points of a grease-pencil object in object space (Blender 4.3+ GREASEPENCIL, or legacy GPENCIL).
    Only what the render draws: hidden or fully transparent layers, materials and points are skipped. So are
    one-point strokes: a stray dot of the pen is a pixel on screen, but far from the drawing it can double
    the box (the Bike Ride girl has one a frame or two at a time, up to her own height off to the side)."""
    unseen = np.array([gp_mat_unseen(sl.material) for sl in ob_eval.material_slots] or [False])
    pts = []
    for layer in ob_eval.data.layers:
        if getattr(layer, "hide", False) or getattr(layer, "opacity", 1.0) < 0.01:
            continue
        if ob_eval.type == "GREASEPENCIL":
            fr = layer.current_frame()
            if fr is None or fr.drawing is None:
                continue
            d = fr.drawing
            att = d.attributes.get("position")
            if att is None or not len(att.data):
                continue
            n = len(att.data)
            co = np.empty(n * 3)
            att.data.foreach_get("vector", co)
            off = np.empty(len(d.curve_offsets), dtype=np.int32)
            d.curve_offsets.foreach_get("value", off)
            counts = np.diff(off)
            keep_curve = counts > 1
            mi = d.attributes.get("material_index")
            if mi is not None and len(mi.data) == len(counts):
                idx = np.empty(len(counts), dtype=np.int32)
                mi.data.foreach_get("value", idx)
                keep_curve &= ~unseen[np.clip(idx, 0, len(unseen) - 1)]
            elif unseen[0]:
                keep_curve[:] = False
            keep = np.repeat(keep_curve, counts)
            op = d.attributes.get("opacity")
            if op is not None and len(op.data) == n:
                opa = np.empty(n)
                op.data.foreach_get("value", opa)
                keep &= opa > 0.01
            pts.append(co.reshape(-1, 3)[keep])
        else:
            fr = layer.active_frame
            for st in (fr.strokes if fr else []):
                if len(st.points) < 2 or unseen[min(st.material_index, len(unseen) - 1)]:
                    continue
                co = np.empty(len(st.points) * 3)
                st.points.foreach_get("co", co)
                strength = np.empty(len(st.points))
                st.points.foreach_get("strength", strength)
                pts.append(co.reshape(-1, 3)[strength > 0.01])
    return np.concatenate(pts) if pts else np.zeros((0, 3))


def world_verts(ob_eval, key, cap=None, mw=None):
    """World-space sample points; mw overrides the object's matrix (a member placed by a collection instance)."""
    if ob_eval.type in ("GREASEPENCIL", "GPENCIL"):
        co = gp_points(ob_eval)
        n = len(co)
        if n == 0:
            return co
        cap = cap or args.max_verts
        if n > cap:
            co = co[np.linspace(0, n - 1, cap).astype(int)]
        m = np.array(ob_eval.matrix_world if mw is None else mw)
        return co @ m[:3, :3].T + m[:3, 3]
    me = ob_eval.to_mesh()
    try:
        n = len(me.vertices)
        if n == 0:
            return np.zeros((0, 3))
        co = np.empty(n * 3, dtype=np.float64)
        me.vertices.foreach_get("co", co)
        co = co.reshape(n, 3)
    finally:
        ob_eval.to_mesh_clear()
    cap = cap or args.max_verts
    if n > cap:
        if (key, n) not in sample_cache:
            sample_cache[(key, n)] = np.sort(rng.choice(n, cap, replace=False))
        co = co[sample_cache[(key, n)]]
    m = np.array(ob_eval.matrix_world if mw is None else mw)
    return co @ m[:3, :3].T + m[:3, 3]


def project(sc, cam_eval, pts):
    """Camera-space projection matching bpy_extras world_to_camera_view: returns u, v (0..1 inside frame), depth."""
    inv = np.array(cam_eval.matrix_world.inverted())
    p = pts @ inv[:3, :3].T + inv[:3, 3]
    frame = [Vector(c) for c in cam_eval.data.view_frame(scene=sc)]
    dz = -frame[0].z
    xs = [c.x for c in frame]
    ys = [c.y for c in frame]
    depth = -p[:, 2]
    if cam_eval.data.type == "ORTHO":   # no perspective divide; view_frame is already the ortho extent
        scale = np.where(depth > 1e-6, 1.0, np.nan)
    else:
        with np.errstate(divide="ignore", invalid="ignore"):
            scale = np.where(depth > 1e-6, dz / depth, np.nan)
    u = (p[:, 0] * scale - min(xs)) / (max(xs) - min(xs))
    v = (p[:, 1] * scale - min(ys)) / (max(ys) - min(ys))
    return u, v, depth


ortho_ref = {}
warned_nocam = {}
out = open(args.out, "w")
out.write(json.dumps({"meta": {"film": bpy.path.basename(bpy.data.filepath), "fps": fps, "start": start, "f0": f0, "f1": f1, "master": master.name if master else None,
                               "every": args.every, "rays": args.rays,
                               "strips": [{"scene": st.scene.name, "start": st.frame_final_start,
                                           "end": st.frame_final_end} for st in strips]}}) + "\n")

t0 = time.time()
cur_scene = None
for f in range(f0, f1 + 1, args.every):
    sc, local, cam = shot_at(f)
    if sc is None:
        out.write(json.dumps({"f": f, "empty": True, "why": "no scene strip"}) + "\n")
        continue
    with bpy.context.temp_override(scene=sc, view_layer=sc.view_layers[0]):
        sc.frame_set(local)
        dg = bpy.context.evaluated_depsgraph_get()
    cam = cam or sc.camera
    if cam is None:
        if not warned_nocam.get(sc.name):
            print(f"[probe] WARNING {sc.name} has no camera at frame {local}", flush=True)
            warned_nocam[sc.name] = True
        out.write(json.dumps({"f": f, "empty": True, "why": "no camera", "scene": sc.name}) + "\n")
        continue
    cam_eval = cam.evaluated_get(dg)
    cm = cam_eval.matrix_world
    fwd = (cm.to_3x3() @ Vector((0, 0, -1))).normalized()   # camera rigs can be scaled
    up = (cm.to_3x3() @ Vector((0, 1, 0))).normalized()
    ortho = cam_eval.data.type == "ORTHO"
    lens = cam_eval.data.lens
    if ortho:   # a lens-like number so a zoom (ortho_scale jump) still reads as a lens change in analyze
        ortho_ref.setdefault(cam.name_full, cam_eval.data.ortho_scale)
        lens = 50.0 * ortho_ref[cam.name_full] / max(cam_eval.data.ortho_scale, 1e-9)
    rec = {"f": f, "scene": sc.name, "local": local,
           "cam": {"name": cam.name, "loc": list(cm.translation), "fwd": list(fwd), "up": list(up),
                   "lens": lens, "sensor": cam_eval.data.sensor_width,
                   **({"ortho_scale": cam_eval.data.ortho_scale} if ortho else {})},
           "heroes": {}}
    origin = cm.translation
    owner = None
    subs = heroes(sc, dg)
    # where collection instances put their members this frame (the empty can move, or be hidden)
    want = {(hs, m.name_full) for k, ms in subs.items() for m, hs in zip(ms, host_cache[sc.name][k]) if hs}
    placed = {}
    if want:
        for inst in dg.object_instances:
            if inst.is_instance and inst.parent:
                key = (inst.parent.original.name_full, inst.object.original.name_full)
                if key in want and key not in placed:
                    placed[key] = inst.matrix_world.copy()
    for k, members in subs.items():
        owner = owner_cache[sc.name]
        h = {"name": members[0].name if len(members) == 1 else f"{len(members)} meshes"}
        hosts = host_cache[sc.name][k]
        shown = [(ob, placed.get((hs, ob.name_full)) if hs else None) for ob, hs in zip(members, hosts)
                 if not (ob.evaluated_get(dg).hide_render or (hs and (hs, ob.name_full) not in placed)
                         or (not hs and any(c.hide_render for c in ob.users_collection)))]
        if not shown:
            h["hidden"] = True
            rec["heroes"][k] = h
            continue
        cap = max(64, args.max_verts // len(shown))
        parts = [world_verts(ob.evaluated_get(dg), ob.name, cap, mw) if ob.type in GEOM
                 else np.array([list(ob.evaluated_get(dg).matrix_world.translation)]) for ob, mw in shown]
        # drop members far from the rest (render-visible helper meshes parked off to the side)
        if len(parts) >= 4:
            cen = [np.median(p_, axis=0) if len(p_) else None for p_ in parts]
            ok = [c for c in cen if c is not None]
            if len(ok) >= 4:
                mid = np.median(ok, axis=0)
                dd = [np.linalg.norm(c - mid) if c is not None else 0 for c in cen]
                md = float(np.median([x for x, c in zip(dd, cen) if c is not None]))
                parts = [p_ for p_, x in zip(parts, dd) if md == 0 or x <= 5 * md or x < 1e-6]
        pts = np.concatenate([p for p in parts if len(p)]) if any(len(p) for p in parts) else np.zeros((0, 3))
        pts = pts[np.isfinite(pts).all(axis=1)]
        if len(pts) == 0:
            h["empty"] = True
            rec["heroes"][k] = h
            continue
        u, v, d = project(sc, cam_eval, pts)
        front = d > max(1e-4, cam_eval.data.clip_start)   # points behind the near clip are not seen
        inside = front & (u >= 0) & (u <= 1) & (v >= 0) & (v <= 1)
        h["in_frame"] = float(inside.mean())
        h["in_front"] = float(front.mean())
        if front.any():
            uf, vf = u[front], v[front]
            h["box"] = [float(uf.min()), float(vf.min()), float(uf.max()), float(vf.max())]  # unclipped
            h["center"] = [float(np.median(uf)), float(np.median(vf))]
            h["dist"] = float(np.median(d[front]))
        if inside.any() and args.rays:
            idx = np.flatnonzero(inside)
            pick = idx[np.linspace(0, len(idx) - 1, min(args.rays, len(idx))).astype(int)]
            blocked = {}
            for i in pick:
                target = Vector(pts[i])
                if ortho:   # parallel rays along the view axis, from the camera plane
                    dist = float(d[i])
                    o, direction = target - fwd * dist, fwd.normalized()
                else:
                    vec = target - origin
                    dist = vec.length
                    o, direction = origin.copy(), vec.normalized()
                left = dist * 0.995
                for _ in range(8):   # skip objects the render will not show (ray_cast sees viewport objects)
                    hit, loc, nrm, fi, hob, mat = sc.ray_cast(dg, o, direction, distance=left)
                    if not hit or hob is None:
                        break
                    orig = hob.original if hasattr(hob, "original") else hob
                    if hob.hide_render or orig.hide_render or see_through(orig):
                        step = (loc - o).length + 1e-4
                        o, left = loc + direction * 1e-4, left - step
                        continue
                    name = orig.name
                    who = owner.get(orig.name_full, canon(name))
                    family = family_cache[sc.name].get(k)
                    if who != k and not any(r.search(name) for r in ignore_res) and \
                            not (family and root_of(orig).name_full in family):
                        blocked[who] = blocked.get(who, 0) + 1
                    break
            h["occluded"] = sum(blocked.values()) / len(pick)
            if blocked:
                h["occluders"] = blocked
        rec["heroes"][k] = h
    out.write(json.dumps(rec) + "\n")
    if (f - f0) % 24 == 0:
        out.flush()   # a killed run still leaves a usable track
    if (f - f0) % (240 * args.every) == 0:
        print(f"[probe] frame {f}/{f1}  {sc.name} local {local}  {time.time() - t0:.0f}s", flush=True)
        out.flush()

out.close()
print(f"[probe] done {f1 - f0 + 1} frames in {time.time() - t0:.0f}s -> {args.out}", flush=True)
