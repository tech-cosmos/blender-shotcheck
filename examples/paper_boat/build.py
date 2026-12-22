# SPDX-License-Identifier: GPL-3.0-or-later
"""Build 'Paper boat', the short film in the shotcheck video. Everything is made here, no assets.

  blender -b --factory-startup --python build.py -- --out boat.blend              # with 6 planted mistakes
  blender -b --factory-startup --python build.py -- --out boat-fixed.blend --fixed

boat.truth.json, written next to the film, lists the planted mistakes and the real cuts.
The boat is parented to an armature, so shotcheck finds it without --hero.
"""
import argparse
import json
import math
import random
import sys

import bmesh
import bpy
from mathutils import Euler, Matrix, Vector, noise

ap = argparse.ArgumentParser()
ap.add_argument("--out", required=True)
ap.add_argument("--fixed", action="store_true", help="the same film without the mistakes")
args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:])
BAD = not args.fixed
random.seed(4)

bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
sc.name = "PaperBoat"
sc.render.fps = 24
sc.render.resolution_x, sc.render.resolution_y = 1920, 1080

# shot: name, first frame, last frame. Every shot sits on its own stretch of water, 300 m apart.
SHOTS = [("moonrise", 1, 120), ("lanterns", 121, 216), ("close", 217, 312), ("rocks", 313, 432),
         ("mirror", 433, 552), ("home", 553, 672)]
sc.frame_start, sc.frame_end = 1, SHOTS[-1][2]
ORIGIN = {name: Vector((i * 300.0, 0, 0)) for i, (name, _, _) in enumerate(SHOTS)}
RANGE = {name: (a, b) for name, a, b in SHOTS}


def smooth(t):
    t = min(1.0, max(0.0, t))
    return t * t * t * (t * (6 * t - 15) + 10)


def link(ob):
    sc.collection.objects.link(ob)
    return ob


# ------------------------------------------------------------------------------------------ materials
def material(name):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    return m, nt, nt.nodes.new("ShaderNodeOutputMaterial")


def node(nt, kind, inputs=None, **props):
    n = nt.nodes.new("ShaderNode" + kind)
    for k, v in props.items():
        setattr(n, k, v)
    for k, v in (inputs or {}).items():
        if isinstance(v, bpy.types.NodeSocket):
            nt.links.new(v, n.inputs[k])
        else:
            n.inputs[k].default_value = v
    return n


def math_(nt, op, a, b=0.0, c=0.0):
    return node(nt, "Math", {0: a, 1: b, 2: c}, operation=op).outputs[0]


def ramp(nt, fac, stops, interp="LINEAR"):
    n = node(nt, "ValToRGB", {"Fac": fac})
    n.color_ramp.interpolation = interp
    el = n.color_ramp.elements
    while len(el) < len(stops):
        el.new(0.5)
    for e, (p, c) in zip(el, stops):
        e.position, e.color = p, (*c, 1) if len(c) == 3 else c
    return n.outputs["Color"]


HAZE = (0.012, 0.046, 0.074)


def hazed(nt, shader, near=30.0, far=170.0, top=0.92):
    """Distance haze: far things fade to the colour of the horizon."""
    d = node(nt, "CameraData").outputs["View Distance"]
    f = node(nt, "MapRange", {"Value": d, "From Min": near, "From Max": far, "To Max": top},
             interpolation_type="SMOOTHSTEP").outputs[0]
    e = node(nt, "Emission", {"Color": (*HAZE, 1), "Strength": 1.0}).outputs[0]
    return node(nt, "MixShader", {0: f, 1: shader, 2: e}).outputs[0]


def paper(name, color, glow=0.55):
    m, nt, out = material(name)
    co = node(nt, "TexCoord").outputs["Object"]
    fibre = node(nt, "TexNoise", {"Vector": co, "Scale": 38.0, "Detail": 6.0, "Roughness": 0.7}).outputs["Fac"]
    tint = node(nt, "MixRGB", {0: math_(nt, "MULTIPLY", fibre, 0.35), 1: (*color, 1),
                               2: (color[0] * .7, color[1] * .62, color[2] * .55, 1)}).outputs[0]
    bump = node(nt, "Bump", {"Height": fibre, "Strength": 0.18, "Distance": 0.02}).outputs[0]
    dif = node(nt, "BsdfDiffuse", {"Color": tint, "Normal": bump}).outputs[0]
    tr = node(nt, "BsdfTranslucent", {"Color": tint, "Normal": bump}).outputs[0]
    nt.links.new(node(nt, "MixShader", {0: glow, 1: dif, 2: tr}).outputs[0], out.inputs["Surface"])
    return m


# ------------------------------------------------------------------------------------------ the boat
def boat_mesh():
    """A folded paper boat, 2 m from tip to tip: hull, folded brim, and the peak in the middle."""
    V, Fa = [], []

    def tri(*pts):
        i = len(V)
        V.extend(pts)
        Fa.append(tuple(range(i, i + len(pts))))
    for sy in (1, -1):
        for sx in (1, -1):
            T, R = (sx * 1.0, 0, .58), (0, sy * .36, .37)
            K, B = (sx * .52, 0, 0), (0, sy * .17, 0)
            tri(T, K, R)
            tri(K, B, R)
            # the brim: the second layer of paper, folded over the hull
            o = sy * .022
            tri((sx * 1.0, o * .3, .585), (sx * .60, sy * .150 + o, .23), (0, sy * .36 + o, .15), (0, sy * .36 + o * 1.4, .385))
            tri((0, 0, 1.12), (sx * .62, 0, .28), (0, sy * .21, .30))
    tri((.52, 0, 0), (0, .17, 0), (-.52, 0, 0), (0, -.17, 0))
    me = bpy.data.meshes.new("Boat")
    me.from_pydata([Vector(v) for v in V], [], Fa)
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.triangulate(bm, faces=bm.faces)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-4)
    bmesh.ops.subdivide_edges(bm, edges=bm.edges, cuts=3, use_grid_fill=True)
    for v in bm.verts:      # hand-folded, not machined
        v.co += Vector(noise.noise_vector(v.co * 2.3)) * 0.006
    bm.to_mesh(me)
    bm.free()
    return me


boat = link(bpy.data.objects.new("Boat", boat_mesh()))
boat.data.materials.append(paper("BoatPaper", (.92, .80, .64), .62))
rig = link(bpy.data.objects.new("BoatRig", bpy.data.armatures.new("BoatRig")))
sc.view_layers[0].objects.active = rig
bpy.ops.object.mode_set(mode="EDIT")
bone = rig.data.edit_bones.new("Hull")
bone.head, bone.tail = (0, 0, 0), (0, 0, .5)
bpy.ops.object.mode_set(mode="OBJECT")
boat.parent = rig
rig.rotation_mode = "XYZ"
for nm, z, x, watts in (("Candle", .42, 0, 25), ("CandleFore", .34, .42, 7), ("CandleAft", .34, -.42, 7)):
    lamp = bpy.data.lights.new(nm, "POINT")
    lamp.color, lamp.energy, lamp.shadow_soft_size = (1.0, .43, .13), watts, .05
    lo = link(bpy.data.objects.new(nm, lamp))
    lo.location, lo.parent = (x, 0, z), rig

# ------------------------------------------------------------------------------------------ water
wm, nt, out = material("Water")
geo = node(nt, "NewGeometry").outputs["Position"]
swell = node(nt, "Value")
calm = node(nt, "Value")
rings = node(nt, "Value")
clock = node(nt, "Value")
clock.outputs[0].default_value = 0
clock.outputs[0].keyframe_insert("default_value", frame=1)
clock.outputs[0].default_value = (sc.frame_end - 1) / 24
clock.outputs[0].keyframe_insert("default_value", frame=sc.frame_end)
stretch = node(nt, "Mapping", {"Vector": geo, "Scale": (.55, 1.0, 1.0)}).outputs[0]
h = None
for scale, amp, speed in ((.42, 1.0, .22), (1.5, .34, .45), (5.2, .09, .9)):
    n = node(nt, "TexNoise", {"Vector": stretch, "W": math_(nt, "MULTIPLY", clock.outputs[0], speed),
                              "Scale": scale, "Detail": 2.0, "Roughness": .45}, noise_dimensions="4D").outputs["Fac"]
    n = math_(nt, "MULTIPLY", n, amp)
    h = n if h is None else math_(nt, "ADD", h, n)
h = math_(nt, "MULTIPLY", h, swell.outputs[0])
# rings that spread from the boat
near = node(nt, "TexCoord", object=rig).outputs["Object"]
flat = node(nt, "VectorMath", {0: near, 1: (.75, 1.25, 0)}, operation="MULTIPLY").outputs[0]
r = node(nt, "VectorMath", {0: flat}, operation="LENGTH").outputs["Value"]
wave = math_(nt, "SINE", math_(nt, "SUBTRACT", math_(nt, "MULTIPLY", r, 7.5), math_(nt, "MULTIPLY", clock.outputs[0], 5.5)))
fade = math_(nt, "EXPONENT", math_(nt, "MULTIPLY", r, -.42))
h = math_(nt, "ADD", h, math_(nt, "MULTIPLY", math_(nt, "MULTIPLY", wave, fade), rings.outputs[0]))
bump = node(nt, "Bump", {"Height": h, "Strength": 1.0, "Distance": 1.0}).outputs[0]
gloss = node(nt, "BsdfGlossy", {"Color": (.86, .95, 1, 1), "Roughness": .035, "Normal": bump}).outputs[0]
deep = node(nt, "BsdfDiffuse", {"Color": (.004, .020, .030, 1), "Normal": bump}).outputs[0]
fres = node(nt, "Fresnel", {"IOR": 1.33, "Normal": bump}).outputs[0]
mirror = node(nt, "MapRange", {"Value": fres, "From Min": 0.0, "From Max": .6, "To Min": calm.outputs[0], "To Max": 1.0}).outputs[0]
nt.links.new(hazed(nt, node(nt, "MixShader", {0: mirror, 1: deep, 2: gloss}).outputs[0], 60, 420, .9), out.inputs["Surface"])
bpy.ops.mesh.primitive_plane_add(size=5000, location=(750, 0, 0))
sea = bpy.context.object
sea.name = "Sea"
sea.data.materials.append(wm)


def key(sock, frame, value):
    """Hold a value from this frame until the next key."""
    sock.default_value = value
    sock.keyframe_insert("default_value", frame=frame)


# ------------------------------------------------------------------------------------------ sky
w = bpy.data.worlds.new("Night")
sc.world = w
w.use_nodes = True
nt = w.node_tree
nt.nodes.clear()
ray = node(nt, "TexCoord").outputs["Generated"]
z = node(nt, "SeparateXYZ", {0: ray}).outputs["Z"]
sky = ramp(nt, math_(nt, "ABSOLUTE", z), [(0, HAZE), (.10, (.008, .030, .066)), (.32, (.004, .012, .040)), (1, (.002, .005, .022))], "EASE")
band = node(nt, "Mapping", {"Vector": ray, "Rotation": (.5, .9, .3), "Scale": (.8, 3.2, .8)}).outputs[0]
milk = node(nt, "TexNoise", {"Vector": band, "Scale": 1.6, "Detail": 9.0, "Roughness": .62, "Distortion": .5}).outputs["Fac"]
milk = ramp(nt, milk, [(.50, (0, 0, 0)), (.64, (.020, .050, .090)), (.78, (.16, .13, .19))], "EASE")
stars = node(nt, "Value")
up = math_(nt, "MULTIPLY", node(nt, "MapRange", {"Value": z, "From Min": .02, "From Max": .30}).outputs[0], stars.outputs[0])
milk = node(nt, "MixRGB", {0: 1.0, 1: milk, 2: up}, blend_type="MULTIPLY").outputs[0]
sky = node(nt, "MixRGB", {0: 1.0, 1: sky, 2: milk}, blend_type="ADD").outputs[0]
for scale, size, power in ((46, .034, 9.0), (120, .062, 3.0)):
    v = node(nt, "TexVoronoi", {"Vector": ray, "Scale": scale})
    dot = math_(nt, "LESS_THAN", v.outputs["Distance"], size)
    lum = math_(nt, "POWER", node(nt, "SeparateColor", {0: v.outputs["Color"]}).outputs[0], 5.0)
    star = math_(nt, "MULTIPLY", math_(nt, "MULTIPLY", math_(nt, "MULTIPLY", dot, lum), power), up)
    tint = node(nt, "MixRGB", {0: node(nt, "SeparateColor", {0: v.outputs["Color"]}).outputs[1],
                               1: (.65, .8, 1, 1), 2: (1, .82, .6, 1)}).outputs[0]
    sky = node(nt, "MixRGB", {0: 1.0, 1: sky, 2: node(nt, "MixRGB", {0: 1.0, 1: tint, 2: star}, blend_type="MULTIPLY").outputs[0]},
               blend_type="ADD").outputs[0]
moon_dir = node(nt, "CombineXYZ")
moon_size = node(nt, "Value")
aim = node(nt, "VectorMath", {0: moon_dir.outputs[0]}, operation="NORMALIZE").outputs[0]
cosang = node(nt, "VectorMath", {0: ray, 1: aim}, operation="DOT_PRODUCT").outputs["Value"]
ang = math_(nt, "ARCCOSINE", math_(nt, "MINIMUM", cosang, .9999999))
q = math_(nt, "DIVIDE", ang, moon_size.outputs[0])                 # 1 at the edge of the disc
disc = node(nt, "MapRange", {"Value": q, "From Min": 1.0, "From Max": .985}).outputs[0]
local = node(nt, "VectorMath", {0: node(nt, "VectorMath", {0: ray, 1: aim}, operation="SUBTRACT").outputs[0],
                                "Scale": 1.0}, operation="SCALE")
nt.links.new(math_(nt, "DIVIDE", 1.0, moon_size.outputs[0]), local.inputs["Scale"])
seas = node(nt, "TexNoise", {"Vector": local.outputs[0], "Scale": 1.55, "Detail": 7.0, "Roughness": .58, "Distortion": .25}).outputs["Fac"]
face = ramp(nt, seas, [(.34, (.26, .165, .10)), (.50, (.66, .47, .29)), (.68, (.98, .80, .55))], "EASE")
limb = math_(nt, "SUBTRACT", 1.0, math_(nt, "MULTIPLY", math_(nt, "POWER", q, 4.0), .42))
face = node(nt, "MixRGB", {0: 1.0, 1: face, 2: math_(nt, "MULTIPLY", limb, .80)}, blend_type="MULTIPLY").outputs[0]
halo = math_(nt, "MULTIPLY", math_(nt, "EXPONENT", math_(nt, "MULTIPLY", math_(nt, "SUBTRACT", q, 1.0), -2.1)), .11)
glow = node(nt, "MixRGB", {0: 1.0, 1: (1.0, .74, .46, 1), 2: halo}, blend_type="MULTIPLY").outputs[0]
sky = node(nt, "MixRGB", {0: 1.0, 1: sky, 2: glow}, blend_type="ADD").outputs[0]
sky = node(nt, "MixRGB", {0: disc, 1: sky, 2: face}).outputs[0]
bg = node(nt, "Background", {"Color": sky, "Strength": 1.0}).outputs[0]
nt.links.new(bg, nt.nodes.new("ShaderNodeOutputWorld").inputs["Surface"])
sun = link(bpy.data.objects.new("Moonlight", bpy.data.lights.new("Moonlight", "SUN")))
sun.data.color, sun.data.energy, sun.data.angle = (.62, .80, 1.0), .95, .05
sun.rotation_euler = (math.radians(58), 0, math.radians(38))

#          moon direction     radius   swell  mirror  rings  stars
# (mirror: how much the water reflects when you look straight down)
MOOD = {"moonrise": ((.10, 1, .185), .150, .070, .10, .028, 1.0),
        "lanterns": ((-.55, 1, .30), .070, .055, .10, .026, 1.4),
        "close": ((.42, 1, .17), .105, .050, .10, .022, 1.0),
        "rocks": ((-.12, 1, .24), .120, .075, .10, .028, 1.0),
        "mirror": ((-.62, .30, 1), .085, .0035, .95, .0045, 4.0),
        "home": ((0, 1, .222), .220, .060, .10, .026, 1.0)}
for name, (a, _b) in RANGE.items():
    d, rad, sw, mi, ri, st = MOOD[name]
    for i in range(3):
        key(moon_dir.inputs[i], a, d[i])
    for n, v in ((moon_size, rad), (swell, sw), (calm, mi), (rings, ri), (stars, st)):
        key(n.outputs[0], a, v)

# ------------------------------------------------------------------------------------------ lanterns and rocks
lm, nt, out = material("LanternPaper")
zz = node(nt, "SeparateXYZ", {0: node(nt, "TexCoord").outputs["Generated"]}).outputs["Z"]
glowc = ramp(nt, zz, [(0, (1.0, .46, .12)), (.4, (1.0, .25, .035)), (1, (.42, .055, .006))])
flick = node(nt, "ObjectInfo").outputs["Random"]
nt.links.new(hazed(nt, node(nt, "Emission", {"Color": glowc, "Strength": math_(nt, "ADD", 1.0, math_(nt, "MULTIPLY", flick, 1.3))}).outputs[0],
                   40, 260, .75), out.inputs["Surface"])
bm = bmesh.new()
bmesh.ops.create_cone(bm, cap_ends=True, segments=4, radius1=.19, radius2=.235, depth=.42, matrix=Matrix.Translation((0, 0, .23)))
lantern_mesh = bpy.data.meshes.new("Lantern")
bm.to_mesh(lantern_mesh)
bm.free()
lantern_mesh.materials.append(lm)


def lantern(at, scale=1.0):
    ob = link(bpy.data.objects.new("Lantern", lantern_mesh))
    ob.scale = (scale,) * 3
    ph, turn = random.uniform(0, 6.28), random.uniform(0, 1.6)
    for f in range(1, sc.frame_end + 1, 12):
        t = f / 24
        ob.location = at + Vector((.10 * t * .3, 0, .02 * math.sin(1.7 * t + ph)))
        ob.rotation_euler = (.06 * math.sin(1.3 * t + ph), .06 * math.cos(1.1 * t + ph), turn + .05 * t)
        ob.keyframe_insert("location", frame=f)
        ob.keyframe_insert("rotation_euler", frame=f)
    return ob


def scatter(shot, n, xr, yr, avoid=lambda x, y: False, scale=(.7, 1.15)):
    done = 0
    while done < n:
        x, y = random.uniform(*xr), random.uniform(*yr)
        if not avoid(x, y):
            lantern(ORIGIN[shot] + Vector((x, y, 0)), random.uniform(*scale))
            done += 1


scatter("moonrise", 34, (-34, 34), (7, 75), lambda x, y: abs(x) < 1.5 and y < 20)
scatter("lanterns", 46, (-16, 26), (2.4, 34))
for x, y in ((-3.4, -3.9), (1.2, -4.25), (4.9, -3.7), (8.6, -4.1)):      # close to the lens, out of focus
    lantern(ORIGIN["lanterns"] + Vector((x, y, 0)), .8)
scatter("close", 26, (-22, 24), (6, 46))
scatter("rocks", 14, (-22, 24), (9, 44))
scatter("mirror", 15, (-9, 9), (-6, 6), lambda x, y: abs(y - .20 * x) < 1.7, (.5, .75))
scatter("home", 60, (-40, 40), (10, 95), lambda x, y: abs(x) < 3.5)

rm, nt, out = material("Rock")
co = node(nt, "TexCoord").outputs["Object"]
grain = node(nt, "TexNoise", {"Vector": co, "Scale": 3.0, "Detail": 9.0, "Roughness": .65}).outputs["Fac"]
rockc = ramp(nt, grain, [(.3, (.010, .016, .022)), (.7, (.050, .066, .078))])
rb = node(nt, "BsdfPrincipled", {"Base Color": rockc, "Roughness": .55,
                                 "Normal": node(nt, "Bump", {"Height": grain, "Strength": .8, "Distance": .12}).outputs[0]}).outputs[0]
nt.links.new(hazed(nt, rb, 18, 120, .85), out.inputs["Surface"])


def rock(at, size, seed):
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=5, radius=1.0)
    off = Vector((seed * 7.3, seed * 3.1, 0))
    for v in bm.verts:
        p = v.co.copy()
        ridge = 1 - abs(noise.noise(p * 1.4 + off))
        v.co = p * (.62 + .38 * ridge + .13 * noise.noise(p * 4.2 + off))
        v.co.x *= 1 - .22 * max(0, v.co.z)
        v.co.y *= 1 - .22 * max(0, v.co.z)
    me = bpy.data.meshes.new("Rock")
    bm.to_mesh(me)
    bm.free()
    me.materials.append(rm)
    ob = link(bpy.data.objects.new("Rock", me))
    ob.location, ob.scale = ORIGIN["rocks"] + Vector(at), size
    return ob


for i, (at, size) in enumerate([((-9.5, 9, .2), (3.2, 2.6, 6.4)), ((9.6, 15, .2), (4.2, 3.2, 8.6)), ((17, 26, 0), (5, 4, 12)),
                                ((-19, 30, 0), (7, 5, 14)), ((3.5, 42, 0), (4, 4, 7)), ((-6.2, 4.5, 0), (1.1, 1.0, 1.5))]):
    rock(at, size, i + 1)
if BAD:
    rock((.55, -2.6, -.1), (.98, .7, 2.5), 9).name = "NearRock"        # stands between the camera and the boat

# ------------------------------------------------------------------------------------------ boat animation
# Where the boat is on its stretch of water, and which way it points, on every frame.
PATH = {"moonrise": lambda t: (Vector((-2.4 + 4.6 * t, 0, 0)), .10),
        "lanterns": lambda t: (Vector((-1.0 + 5.6 * t, 0, 0)), -.06),
        "close": lambda t: (Vector((-.5 + 1.4 * t, 0, 0)), -.42),
        "rocks": lambda t: (Vector((-3.6 + 7.0 * t, 0, 0)), .05),
        "mirror": lambda t: (Vector((-2.6 + 5.0 * t, -.52 + 1.0 * t, 0)), .20),
        "home": lambda t: (Vector((-2.0 + 3.0 * t, 1.6 + 5.6 * t, 0)), .80)}


def shot_of(f):
    return next(n for n, a, b in SHOTS if a <= f <= b)


def boat_pose(f):
    name = shot_of(f)
    a, b = RANGE[name]
    at, yaw = PATH[name]((f - a) / (b - a))
    t = f / 24
    calm_ = .25 if name == "mirror" else 1.0
    bob = calm_ * (.030 * math.sin(2.1 * t) + .012 * math.sin(3.7 * t + 1)) - .07
    rot = Euler((calm_ * .060 * math.sin(1.7 * t + .6), calm_ * .050 * math.sin(2.1 * t + 1.4), yaw + .03 * math.sin(.9 * t)))
    return ORIGIN[name] + at + Vector((0, 0, bob)), rot


truth = {"variant": "mistakes" if BAD else "fixed", "fps": 24, "frames": [1, sc.frame_end],
         "cuts": [a for _, a, _ in SHOTS[1:]], "mistakes": [], "controls": []}


def plant(kind, f0, f1, note):
    truth["mistakes"].append(dict(id=f"{kind}-{f0}", kind=kind, frames=[f0, f1], note=note))


for f in range(1, sc.frame_end + 1):
    p, rot = boat_pose(f)
    s = 1.0
    if BAD and f == 75:
        p = p + Vector((.62, 0, .30))
    if BAD and f in (265, 266):
        s = 1.32
    rig.location, rig.rotation_euler, rig.scale = p, rot, (s, s, s)
    for ch in ("location", "rotation_euler", "scale"):
        rig.keyframe_insert(ch, frame=f)
if BAD:
    plant("teleport", 75, 76, "the boat is 0.7 m off its path for one frame")
    plant("size-pop", 265, 267, "the boat is 1.32x its size for two frames")
    plant("blocked", 367, 406, "a rock stands between the camera and the boat")


# ------------------------------------------------------------------------------------------ cameras
def camera(name, lens, fstop):
    c = link(bpy.data.objects.new(name, bpy.data.cameras.new(name)))
    c.data.lens = lens
    c.data.clip_end = 6000
    c.data.dof.use_dof, c.data.dof.aperture_fstop = True, fstop
    c.data.dof.focus_object = rig
    return c


def shoot(cam, shot, at, to, frames=None, roll=lambda t: 0.0, nudge=None):
    a, b = RANGE[shot]
    for f in range(*(frames or (a, b + 1))):
        t = (f - a) / (b - a)
        pos, aim_ = ORIGIN[shot] + Vector(at(t)), ORIGIN[shot] + Vector(to(t))
        m = (aim_ - pos).to_track_quat("-Z", "Y").to_matrix() @ Matrix.Rotation(roll(t), 3, "Z")
        e = m.to_euler("XYZ", cam.rotation_euler) if f > a else m.to_euler()
        if nudge and f in nudge:
            d, tilt = nudge[f]
            pos, e = pos + Vector(d), Euler((e.x + tilt, e.y, e.z))
        cam.location, cam.rotation_euler = pos, e
        cam.keyframe_insert("location", frame=f)
        cam.keyframe_insert("rotation_euler", frame=f)


c1 = camera("CamMoonrise", 38, 5.6)
shoot(c1, "moonrise", lambda t: (-.9 + 1.0 * t, -11.0 + 1.6 * t, 1.25), lambda t: (-.1 + .7 * t, 0, 1.75))
c2 = camera("CamLanterns", 50, 1.0)
bump_ = {169: ((.10, 0, .13), .020), 170: ((-.05, 0, .07), .010)} if BAD else None
shoot(c2, "lanterns", lambda t: (-.7 + 5.5 * t, -7.2, .95), lambda t: (-.55 + 5.5 * t, 0, .72), nudge=bump_)
if BAD:
    plant("camera-jerk", 169, 171, "the camera is knocked for two frames")
c3 = camera("CamClose", 62, 1.4)
if BAD:
    shoot(c3, "close", lambda t: (-2.6 + 1.0 * t, -6.4 + 1.9 * smooth(t), .52), lambda t: (.0 + .75 * t, 0, .58))
    # Not planted: this cut turns the camera only 21 degrees and keeps the boat the same size. It was simply how
    # the film was first shot, and shotcheck found it. The fixed film moves the camera further round and closer.
    truth["mistakes"].append(dict(id="jump-cut-217", kind="jump-cut", frames=[217, 217], note="made by accident"))
else:
    shoot(c3, "close", lambda t: (-3.7 + 1.0 * t, -4.1 + .9 * smooth(t), .46), lambda t: (-.15 + 1.1 * t, 0, .56))
c4 = camera("CamRocks", 42, 4.0)
shoot(c4, "rocks", lambda t: (-.5 + 1.3 * t, -8.4, 1.3), lambda t: (-1.9 + 3.9 * t, 0, 1.45))
c5 = camera("CamMirror", 36, 22)
shoot(c5, "mirror", lambda t: (-.6 + 1.2 * t, -.25 + .25 * t, 7.2 - .9 * t), lambda t: (-.6 + 1.2 * t, -.10 + .25 * t, 0),
      roll=lambda t: -.16 + .22 * t)
c6 = camera("CamHome", 40, 5.6)
shoot(c6, "home", lambda t: (0, -8.0 + 3.6 * t, .95 + .9 * smooth(t)), lambda t: (0, 6.0 + 6 * t, 1.15 + .75 * t))
plan = [(RANGE[n][0], c) for (n, _, _), c in zip(SHOTS, (c1, c2, c3, c4, c5, c6))]
if BAD:
    c5b = camera("CamMirrorB", 37, 22)            # nearly the same framing: a jump cut
    shoot(c5b, "mirror", lambda t: (-.25 + 1.2 * t, -.10 + .25 * t, 6.7 - .9 * t), lambda t: (-.25 + 1.2 * t, .05 + .25 * t, 0),
          roll=lambda t: -.05 + .22 * t)
    plan.append((488, c5b))
    plant("jump-cut", 488, 488, "a cut to nearly the same framing")
    plan += [(426, c6)]                            # six frames of the last shot, before its time
    a, b = RANGE["home"]
    flash = camera("CamFlash", 70, 5.6)
    for f in range(426, 433):
        q0, _ = boat_pose(f)
        flash.location = q0 + Vector((1.9, -3.0, .5))
        flash.rotation_euler = (q0 + Vector((0, 0, .4)) - flash.location).to_track_quat("-Z", "Y").to_euler()
        flash.keyframe_insert("location", frame=f)
        flash.keyframe_insert("rotation_euler", frame=f)
    plan[-1] = (426, flash)
    plant("flash-shot", 426, 432, "a shot of seven frames")
    truth["cuts"] += [426, 488]
for f, cam in sorted(plan, key=lambda x: x[0]):
    sc.timeline_markers.new(f"F_{f:03d}", frame=f).camera = cam
sc.camera = c1
truth["cuts"].sort()
truth["mistakes"].sort(key=lambda m: m["frames"][0])


# keys are one per frame or held steps
def curves(id_):
    act = id_.animation_data.action
    if hasattr(act, "fcurves") and len(act.fcurves):
        return list(act.fcurves)
    return [fc for lay in act.layers for st in lay.strips for bag in st.channelbags for fc in bag.fcurves]


for id_ in [rig, *(o for o in sc.objects if o.type == "CAMERA")]:
    for fc in curves(id_):
        for k in fc.keyframe_points:
            k.interpolation = "LINEAR"
for nt in (w.node_tree, wm.node_tree):
    for fc in curves(nt):
        held = len(fc.keyframe_points) > 2
        for k in fc.keyframe_points:
            k.interpolation = "CONSTANT" if held else "LINEAR"

# ------------------------------------------------------------------------------------------ render settings
sc.render.engine = "CYCLES"
cy = sc.cycles
cy.samples, cy.use_adaptive_sampling, cy.adaptive_threshold = 48, True, .03
cy.use_denoising = True
cy.max_bounces, cy.transmission_bounces, cy.diffuse_bounces, cy.glossy_bounces = 5, 3, 2, 3
cy.sample_clamp_indirect = 4.0
cy.caustics_reflective = cy.caustics_refractive = False
sc.render.use_persistent_data = True
sc.view_settings.view_transform = "AgX"
sc.view_settings.look = "AgX - Medium High Contrast"
sc.view_settings.exposure = .75
bpy.ops.wm.save_as_mainfile(filepath=args.out)
json.dump(truth, open(args.out.replace(".blend", ".truth.json"), "w"), indent=1)
print("[build] wrote", args.out, "cuts", truth["cuts"], "mistakes", [m["id"] for m in truth["mistakes"]])
