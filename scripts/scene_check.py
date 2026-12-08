"""Scene sanity checks that mesh-level QA does not cover. Runs inside Blender.

Two entry points, both return a JSON-serialisable dict with `errors`, `warnings`, `pass`:

  scene_check(ground=None, water=None, floaters=None, connectors=None, tol=0.05)
      Physical / semantic consistency of placed objects: floating or buried props, props resting
      on water, bases hanging over a cliff or the void, exact duplicates, hollow hulls cut by a
      water plane, docks and bridges that do not reach land, importer helper shapes left in the
      render, sizes outside the plausible range for the object's category.

  frame_check(image, focal=(), key=())
      Composition of a rendered frame from the scene camera: focal point vs the thirds, subject
      contrast against its surroundings, blown highlights and crushed blacks, key objects cut by
      the frame edge or occluded, and a 3x3 density map.

Live (MCP):  exec(open("<skill>/scripts/scene_check.py").read()); result = scene_check(ground=["Isla"])
Headless:    blender -b scene.blend -P scene_check.py -- --ground Isla --image shot.png --focal Hero

Mesh problems inside one asset (z-fighting, normals, detached islands) belong to a mesh QA tool
such as blender-asset-qa's qa_check.py; this file looks at how objects sit in the world.
"""
from __future__ import annotations

import json
import math
import re
import sys

import bpy
import numpy as np
from mathutils import Vector

WATER_RE = re.compile(r"agua|water|ocean|sea\b|mar\b|lake|lago|river|r[ií]o\b|pond|estanque", re.I)
GROUND_RE = re.compile(r"isla|island|terrain|terreno|ground|suelo|floor|landscape", re.I)
FLOATER_RE = re.compile(r"bote|boat|barco|barca|ship|raft|balsa|buoy|boya|canoe|canoa", re.I)
CONNECTOR_RE = re.compile(r"muelle|dock|pier|jetty|bridge|puente|pasarela|walkway", re.I)
# plausible heights in metres, by name keyword (English and Spanish)
SIZE_RANGES = [
    (re.compile(r"barrel|barril", re.I), 0.5, 1.3),
    (re.compile(r"crate|caja", re.I), 0.3, 1.4),
    (re.compile(r"chair|silla", re.I), 0.6, 1.3),
    (re.compile(r"table|mesa", re.I), 0.5, 1.2),
    (re.compile(r"door|puerta", re.I), 1.8, 3.2),
    (re.compile(r"hero|heroe|human|humano|character|personaje|orc|orco|knight|caballero|npc", re.I), 1.3, 2.4),
    (re.compile(r"tree|arbol|árbol|pine|pino", re.I), 2.5, 40.0),
    (re.compile(r"house|casa|cabin|cabaña|posada|inn", re.I), 3.0, 25.0),
    (re.compile(r"lamp|farol|lantern|lampara|lámpara", re.I), 0.2, 6.0),
]


# --------------------------------------------------------------------------- helpers
def _visible(ob) -> bool:
    return ob.visible_get() and not ob.hide_render


def _root(ob):
    while ob.parent is not None:
        ob = ob.parent
    return ob


def _world_verts(ob, depsgraph) -> np.ndarray:
    """World-space vertices of an object's evaluated mesh (empty array if none)."""
    ev = ob.evaluated_get(depsgraph)
    try:
        me = ev.to_mesh()
    except RuntimeError:
        return np.zeros((0, 3))
    if me is None or not len(me.vertices):
        ev.to_mesh_clear()
        return np.zeros((0, 3))
    co = np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get("co", co)
    ev.to_mesh_clear()
    co = co.reshape(-1, 3)
    m = np.array(ev.matrix_world)
    return co @ m[:3, :3].T + m[:3, 3]


def _groups(depsgraph):
    """{root: world vertices of every visible mesh below it}."""
    out: dict = {}
    for ob in bpy.context.scene.objects:
        if ob.type != "MESH" or not _visible(ob):
            continue
        v = _world_verts(ob, depsgraph)
        if len(v):
            r = _root(ob)
            out[r] = np.vstack([out[r], v]) if r in out else v
    return out


def _bvhs(depsgraph):
    """{root: [BVHTree of each visible mesh below it]} in world space."""
    from mathutils.bvhtree import BVHTree
    out: dict = {}
    for ob in bpy.context.scene.objects:
        if ob.type != "MESH" or not _visible(ob):
            continue
        ev = ob.evaluated_get(depsgraph)
        me = ev.to_mesh()
        if me is not None and len(me.polygons):
            mw = ev.matrix_world
            verts = [mw @ v.co for v in me.vertices]
            tree = BVHTree.FromPolygons(verts, [tuple(p.vertices) for p in me.polygons])
            out.setdefault(_root(ob), []).append(tree)
        ev.to_mesh_clear()
    return out


def _cast_down(bvhs, x, y, top, skip_root, max_z=None, min_z=-1e5):
    """Highest upward-facing surface straight below (x, y, top) on any root except `skip_root`,
    at or below `max_z`. Casting per root makes surfaces that coincide with the object's own
    base (a prop placed exactly on a floor) count as support."""
    down = Vector((0, 0, -1))
    best = (None, None)
    for root, trees in bvhs.items():
        if root is skip_root:
            continue
        for t in trees:
            origin = Vector((x, y, top))
            for _ in range(16):
                loc, n, _i, _d = t.ray_cast(origin, down, top - min_z)
                if loc is None:
                    break
                if n.z > 0.1 and (max_z is None or loc.z <= max_z):
                    if best[0] is None or loc.z > best[0]:
                        best = (loc.z, root)
                    break
                origin = loc + down * 1e-4
    return best


def _round(v, n=3):
    return [round(float(c), n) for c in v]


# --------------------------------------------------------------------------- scene_check
def scene_check(ground=None, water=None, floaters=None, connectors=None, tol=0.05,
                ignore=()) -> dict:
    scene = bpy.context.scene
    dg = bpy.context.evaluated_depsgraph_get()
    groups = _groups(dg)
    bvhs = _bvhs(dg)
    names = {r.name: r for r in groups}

    def pick(arg, rx, flat=False):
        if arg:
            return {names[n] for n in arg if n in names}
        found = {r for r, v in groups.items() if rx.search(r.name)}
        if flat:
            found = {r for r in found if np.ptp(groups[r][:, 2]) < 0.1}
        return found

    water_set = pick(water, WATER_RE, flat=True)
    ground_set = pick(ground, GROUND_RE) - water_set
    floater_set = pick(floaters, FLOATER_RE)
    connector_set = pick(connectors, CONNECTOR_RE)
    water_z = {r: float(np.median(groups[r][:, 2])) for r in water_set}

    errors, warnings, report = [], [], {}
    # base layer: floor modules / slabs at the lowest level of the scene count as ground
    solid = [v for r, v in groups.items() if r not in water_set]
    base_z = min(float(v[:, 2].min()) for v in solid) if solid else 0.0
    skip = water_set | ground_set | {names[n] for n in ignore if n in names}

    # importer helpers that render (glTF bone-display icospheres and similar)
    shapes = {pb.custom_shape for ob in scene.objects if ob.type == "ARMATURE"
              for pb in ob.pose.bones if pb.custom_shape}
    for ob in scene.objects:
        if ob.type == "MESH" and _visible(ob) and (ob in shapes or (
                ob.name.startswith(("Icosphere", "WGT-", "WGT_")) and ob.parent is not None)):
            errors.append(f"{ob.name}: importer/bone helper shape is visible in the render (under {_root(ob).name})")

    # exact duplicates: same meshes, same world transform
    seen = {}
    for r in groups:
        if r in skip:
            continue
        meshes = tuple(sorted(o.data.name for o in [r, *r.children_recursive] if o.type == "MESH"))
        key = (meshes, tuple(round(c, 3) for row in r.matrix_world for c in row))
        if key in seen:
            errors.append(f"{r.name}: exact duplicate of {seen[key].name} (same meshes, same place)")
        else:
            seen[key] = r

    for r, v in groups.items():
        if r in skip:
            continue
        lo, hi = v.min(0), v.max(0)
        h = float(hi[2] - lo[2])
        # contact footprint: vertices in the lowest 10 % (min 5 cm) of the object's height
        band_h = max(0.05, 0.1 * h)
        band = v[v[:, 2] <= lo[2] + band_h]
        clo, chi = band.min(0), band.max(0)
        cx, cy = (clo[0] + chi[0]) / 2, (clo[1] + chi[1]) / 2
        ix, iy = (chi[0] - clo[0]) * 0.35, (chi[1] - clo[1]) * 0.35
        pts = [(cx, cy), (cx - ix, cy - iy), (cx + ix, cy - iy), (cx - ix, cy + iy), (cx + ix, cy + iy)]
        reach = float(lo[2]) + max(0.3, 0.5 * h)
        hits = [_cast_down(bvhs, x, y, reach + 0.01, r, reach) for x, y in pts]
        gaps, kinds, ground_gaps = [], [], []
        for z, ob in hits:
            if ob is None:
                kinds.append("void")
                continue
            kinds.append("water" if ob in water_set else "ground" if ob in ground_set else "object")
            gaps.append(lo[2] - z)
            if ob in ground_set or ob in water_set:
                ground_gaps.append(lo[2] - z)
        info = {"height": round(h, 2), "support": kinds[0], "gap_min": None, "gap_max": None}
        if gaps:
            info["gap_min"], info["gap_max"] = round(min(gaps), 3), round(max(gaps), 3)
        report[r.name] = info
        is_floater = r in floater_set

        if r in connector_set:
            continue  # judged below
        if is_floater:
            if not water_set:
                continue
            wz = max(water_z.values())
            if lo[2] > wz + tol:
                errors.append(f"{r.name}: floats above the water ({lo[2] - wz:.2f} m)")
            # hollow hull: lowest up-facing interior surface near the centre must be above water
            deck = _hull_floor(r, dg, cx, cy, ix, iy)
            if deck is not None and deck < wz - 0.01:
                errors.append(f"{r.name}: water plane cuts the hull interior (floor {deck:.2f} < water {wz:.2f}); "
                              f"raise it {wz - deck + 0.1:.2f} m")
            continue

        # standing in water (rocks, posts, pillars): it reaches below the surface, the seabed holds it
        if water_set and lo[2] < max(water_z.values()) - tol:
            continue
        if kinds.count("void") == len(kinds):
            if lo[2] <= base_z + tol:
                report[r.name]["support"] = "base layer"
            else:
                errors.append(f"{r.name}: nothing under it")
            continue
        if lo[2] <= base_z + tol and "void" in kinds:
            continue  # a floor piece at the base level whose edge has nothing below
        if "water" in kinds and kinds.count("water") >= 3:
            errors.append(f"{r.name}: rests on the water plane, not on land or a deck")
        elif "water" in kinds or "void" in kinds:
            warnings.append(f"{r.name}: part of its base hangs over {'water' if 'water' in kinds else 'the void'} "
                            f"(cliff or edge): move it inland")
        if gaps:
            if min(gaps) > tol:
                errors.append(f"{r.name}: floating {min(gaps):.2f} m above its support")
            elif max(gaps) > max(0.25, 0.15 * h) and kinds[0] != "water":
                warnings.append(f"{r.name}: base gap up to {max(gaps):.2f} m on a slope; "
                                f"sink it, move it or flatten the ground under it")
        if ground_gaps and min(ground_gaps) < -max(0.5, 0.5 * h):
            warnings.append(f"{r.name}: buried {-min(ground_gaps):.2f} m")
        for rx, a, b in SIZE_RANGES:
            if rx.search(r.name) and not (a <= h <= b):
                warnings.append(f"{r.name}: {h:.2f} m tall, outside the usual {a}-{b} m for its kind")
                break

    # docks and bridges must reach land at one end at least
    for r in connector_set:
        v = groups[r]
        lo, hi = v.min(0), v.max(0)
        long_x = (hi[0] - lo[0]) >= (hi[1] - lo[1])
        ends = ([(lo[0] + 0.15, (lo[1] + hi[1]) / 2), (hi[0] - 0.15, (lo[1] + hi[1]) / 2)] if long_x else
                [((lo[0] + hi[0]) / 2, lo[1] + 0.15), ((lo[0] + hi[0]) / 2, hi[1] - 0.15)])
        wz = max(water_z.values()) if water_z else -1e9
        land = []
        for x, y in ends:
            z, ob = _cast_down(bvhs, x, y, float(hi[2]) + 1, r)
            land.append(ob is not None and ob not in water_set and z > wz)
        report[r.name] = {"ends_on_land": land}
        if not any(land):
            errors.append(f"{r.name}: neither end reaches land; extend it or move it to the shore")

    return {"pass": not errors, "errors": errors, "warnings": warnings,
            "ground": sorted(o.name for o in ground_set), "water": sorted(o.name for o in water_set),
            "floaters": sorted(o.name for o in floater_set), "connectors": sorted(o.name for o in connector_set),
            "checked": len(report), "objects": report}


def _hull_floor(root, dg, cx, cy, ix, iy):
    """Lowest up-facing face centre in the middle of a hull, or None."""
    best = None
    for ob in [root, *root.children_recursive]:
        if ob.type != "MESH":
            continue
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        mw = ev.matrix_world
        nm = mw.to_3x3()
        for p in me.polygons:
            n = (nm @ p.normal).normalized()
            if n.z < 0.7:
                continue
            c = mw @ p.center
            if abs(c.x - cx) < ix and abs(c.y - cy) < iy and (best is None or c.z < best):
                best = c.z
        ev.to_mesh_clear()
    return best


# --------------------------------------------------------------------------- frame_check
def _project(scene, cam, pts):
    from bpy_extras.object_utils import world_to_camera_view
    return [world_to_camera_view(scene, cam, Vector(p)) for p in pts]


def _box_corners(v):
    lo, hi = v.min(0), v.max(0)
    return [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]


def frame_check(image, focal=(), key=()) -> dict:
    """`image`: a render of the scene camera. `focal`: the one subject the shot is about.
    `key`: other objects that must read (enemies, goal, interactables)."""
    scene = bpy.context.scene
    cam = scene.camera
    dg = bpy.context.evaluated_depsgraph_get()
    img = bpy.data.images.load(image, check_existing=False)
    w, h = img.size
    px = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    bpy.data.images.remove(img)
    rgb = px.reshape(h, w, 4)[:, :, :3]          # row 0 = bottom of the image
    lum = rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    errors, warnings, objs = [], [], {}

    clip = float((rgb.max(2) >= 0.995).mean())
    crush = float((lum <= 0.01).mean())
    if clip > 0.02:
        warnings.append(f"{clip:.1%} of the frame is clipped white")
    if crush > 0.25:
        warnings.append(f"{crush:.1%} of the frame is crushed black")

    groups = _groups(dg)
    names = {r.name: r for r in groups}
    cam_loc = cam.matrix_world.translation

    def region(r):
        p = _project(scene, cam, _box_corners(groups[r]))
        p = [q for q in p if q.z > 0]
        if not p:
            return None
        x0, x1 = min(q.x for q in p), max(q.x for q in p)
        y0, y1 = min(q.y for q in p), max(q.y for q in p)
        return x0, y0, x1, y1

    def stats(x0, y0, x1, y1):
        a, b = int(np.clip(x0, 0, 1) * w), int(np.clip(x1, 0, 1) * w)
        c, d = int(np.clip(y0, 0, 1) * h), int(np.clip(y1, 0, 1) * h)
        if b <= a or d <= c:
            return None
        return lum[c:d, a:b]

    def occlusion(r):
        v = groups[r]
        idx = np.linspace(0, len(v) - 1, min(24, len(v))).astype(int)
        blocked = 0
        for i in idx:
            p = Vector(v[i])
            d = p - cam_loc
            ok, loc, _n, _i, ob, _m = scene.ray_cast(dg, cam_loc, d.normalized(), distance=d.length - 0.05)
            if ok and _root(ob.original) is not r:
                blocked += 1
        return blocked / len(idx)

    for role, items in (("focal", focal), ("key", key)):
        for n in items:
            r = names.get(n)
            if r is None:
                errors.append(f"{n}: not found among visible objects")
                continue
            reg = region(r)
            if reg is None:
                errors.append(f"{n}: behind the camera")
                continue
            x0, y0, x1, y1 = reg
            rec = {"role": role, "screen_box": _round(reg)}
            inside = x0 >= 0 and y0 >= 0 and x1 <= 1 and y1 <= 1
            if x1 < 0 or y1 < 0 or x0 > 1 or y0 > 1:
                errors.append(f"{n}: outside the frame")
                objs[n] = rec
                continue
            if not inside:
                warnings.append(f"{n}: cut by the frame edge")
            area = (min(x1, 1) - max(x0, 0)) * (min(y1, 1) - max(y0, 0))
            rec["frame_area"] = round(area, 4)
            if role == "focal" and area < 0.002:
                warnings.append(f"{n}: tiny in frame ({area:.2%} of the image); move the camera in or scale the subject")
            occ = occlusion(r)
            rec["occluded"] = round(occ, 2)
            if occ > 0.5:
                (errors if role == "focal" else warnings).append(f"{n}: {occ:.0%} hidden behind other objects")
            sub = stats(x0, y0, x1, y1)
            pad_x, pad_y = (x1 - x0) * 0.75, (y1 - y0) * 0.75
            ring = stats(x0 - pad_x, y0 - pad_y, x1 + pad_x, y1 + pad_y)
            if sub is not None and ring is not None and ring.size > sub.size:
                s_mean = float(sub.mean())
                r_mean = float((ring.sum() - sub.sum()) / (ring.size - sub.size))
                contrast = (max(s_mean, r_mean) + 0.05) / (min(s_mean, r_mean) + 0.05)
                rec.update(lum=round(s_mean, 3), surround=round(r_mean, 3), contrast=round(contrast, 2),
                           clipped=round(float((sub >= 0.995).mean()), 3))
                if role == "focal" and contrast < 1.25:
                    warnings.append(f"{n}: low contrast with its surroundings ({contrast:.2f}:1); "
                                    f"light it, rim it or darken the background")
                if s_mean < 0.06:
                    warnings.append(f"{n}: lost in shadow (mean luminance {s_mean:.2f})")
                if rec["clipped"] > 0.15:
                    warnings.append(f"{n}: {rec['clipped']:.0%} of it is blown out; lower the light on it")
            if role == "focal":
                cxs, cys = (max(x0, 0) + min(x1, 1)) / 2, (max(y0, 0) + min(y1, 1)) / 2
                thirds = min(math.hypot(cxs - tx, cys - ty) for tx in (1 / 3, 2 / 3) for ty in (1 / 3, 2 / 3))
                centre = math.hypot(cxs - 0.5, cys - 0.5)
                rec.update(screen_centre=_round((cxs, cys)), to_thirds=round(thirds, 3), to_centre=round(centre, 3))
                if thirds > 0.12 and centre > 0.08:
                    warnings.append(f"{n}: focal point at ({cxs:.2f}, {cys:.2f}) is neither on a third nor "
                                    f"centred (symmetry); reframe")
            objs[n] = rec

    # 3x3 density: projected centres of every visible root
    grid = np.zeros((3, 3), dtype=int)
    for r, v in groups.items():
        c = _project(scene, cam, [v.mean(0)])[0]
        if 0 <= c.x < 1 and 0 <= c.y < 1 and c.z > 0:
            grid[2 - int(c.y * 3), int(c.x * 3)] += 1
    total = int(grid.sum())
    left, right = int(grid[:, 0].sum()), int(grid[:, 2].sum())
    if total >= 9 and max(left, right) > 3 * max(1, min(left, right)):
        warnings.append(f"visual weight lopsided: {left} objects in the left third vs {right} in the right")
    return {"pass": not errors, "errors": errors, "warnings": warnings,
            "image": image, "size": [w, h], "clipped": round(clip, 4), "crushed": round(crush, 4),
            "density_3x3": grid.tolist(), "objects": objs}


# --------------------------------------------------------------------------- CLI
def _cli(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="scene_check.py")
    ap.add_argument("--ground", nargs="*")
    ap.add_argument("--water", nargs="*")
    ap.add_argument("--floaters", nargs="*")
    ap.add_argument("--connectors", nargs="*")
    ap.add_argument("--ignore", nargs="*", default=[])
    ap.add_argument("--tol", type=float, default=0.05)
    ap.add_argument("--image", help="render to run frame_check on")
    ap.add_argument("--focal", nargs="*", default=[])
    ap.add_argument("--key", nargs="*", default=[])
    ap.add_argument("--no-scene", action="store_true", help="only frame_check")
    ap.add_argument("--json", help="write the result here too")
    a = ap.parse_args(argv)
    out = {}
    if not a.no_scene:
        out["scene"] = scene_check(a.ground, a.water, a.floaters, a.connectors, a.tol, a.ignore)
    if a.image:
        out["frame"] = frame_check(a.image, a.focal, a.key)
    out["pass"] = all(v["pass"] for v in out.values() if isinstance(v, dict))
    text = json.dumps(out, indent=2, ensure_ascii=False)
    if a.json:
        open(a.json, "w").write(text)
    print("SCENE_CHECK_JSON " + json.dumps({k: (v if k == "pass" else {kk: v[kk] for kk in ("pass", "errors", "warnings")})
                                            for k, v in out.items()}, ensure_ascii=False))


if __name__ == "__main__" and "--" in sys.argv and any(x.endswith("scene_check.py") for x in sys.argv):
    _cli(sys.argv[sys.argv.index("--") + 1:])
