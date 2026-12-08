"""blender-asset-forge: import helpers that run INSIDE Blender (bpy).

Load once per call through the Blender MCP `execute_blender_code` tool:

    exec(open("/path/to/blender_io.py").read())
    result = import_model("/cache/.../model.glb", name="Parrot", height=1.2)

Every public function returns a JSON-serialisable dict. Nothing here deletes
or edits objects that existed before the call.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import bpy
from mathutils import Vector

MODEL_IMPORTERS = {
    ".glb": lambda p: bpy.ops.import_scene.gltf(filepath=p),
    ".gltf": lambda p: bpy.ops.import_scene.gltf(filepath=p),
    ".fbx": lambda p: bpy.ops.import_scene.fbx(filepath=p),
    ".obj": lambda p: bpy.ops.wm.obj_import(filepath=p),
    ".stl": lambda p: bpy.ops.wm.stl_import(filepath=p),
    ".ply": lambda p: bpy.ops.wm.ply_import(filepath=p),
    ".usd": lambda p: bpy.ops.wm.usd_import(filepath=p),
    ".usda": lambda p: bpy.ops.wm.usd_import(filepath=p),
    ".usdc": lambda p: bpy.ops.wm.usd_import(filepath=p),
    ".usdz": lambda p: bpy.ops.wm.usd_import(filepath=p),
}


def _collection(name: str) -> bpy.types.Collection:
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
    if col.name not in {c.name for c in bpy.context.scene.collection.children_recursive}:
        bpy.context.scene.collection.children.link(col)
    return col


def _append_blend(path: str) -> None:
    with bpy.data.libraries.load(path, link=False) as (src, dst):
        dst.objects = list(src.objects)
    for ob in dst.objects:
        if ob is not None:
            bpy.context.scene.collection.objects.link(ob)


def _world_bbox(objects) -> tuple[Vector, Vector]:
    lo = Vector((float("inf"),) * 3)
    hi = Vector((float("-inf"),) * 3)
    for ob in objects:
        if ob.type not in {"MESH", "CURVE", "SURFACE", "META", "FONT"}:
            continue
        for c in ob.bound_box:
            w = ob.matrix_world @ Vector(c)
            lo = Vector(map(min, lo, w))
            hi = Vector(map(max, hi, w))
    if lo.x == float("inf"):
        return Vector(), Vector()
    return lo, hi


def _world_matrix(ob) -> "Matrix":
    """World matrix computed from the parent chain, valid without a depsgraph update."""
    m = ob.matrix_basis.copy()
    while ob.parent is not None:
        m = ob.parent.matrix_basis @ ob.matrix_parent_inverse @ m
        ob = ob.parent
    return m


def world_bounds(root) -> tuple[Vector, Vector]:
    """Bounds of a root and all its mesh descendants, no view_layer.update() needed."""
    obs = [root, *root.children_recursive]
    lo = Vector((float("inf"),) * 3)
    hi = Vector((float("-inf"),) * 3)
    for ob in obs:
        if ob.type != "MESH":
            continue
        mw = _world_matrix(ob)
        for c in ob.bound_box:
            w = mw @ Vector(c)
            lo = Vector(map(min, lo, w))
            hi = Vector(map(max, hi, w))
    return lo, hi


def duplicate(root, collection=None):
    """Linked duplicate of a whole hierarchy (meshes shared, no new data).
    Imported models are often root -> RootNode -> mesh; copying only the
    first level leaves an empty with no geometry."""
    col = collection or root.users_collection[0]
    mapping = {}
    for ob in [root, *root.children_recursive]:
        nb = ob.copy()
        col.objects.link(nb)
        mapping[ob] = nb
    for ob, nb in mapping.items():
        if ob.parent in mapping:
            nb.parent = mapping[ob.parent]
            nb.matrix_parent_inverse = ob.matrix_parent_inverse.copy()
    return mapping[root]


def place(name: str, xy, z: float = 0.0, rot_deg=(0.0, 0.0, 0.0), scale=None) -> dict:
    """Rotate/scale a root, then centre it on `xy` with its lowest point at `z`.
    Pure matrix math: safe to call many times in one stage."""
    from mathutils import Euler
    ob = bpy.data.objects[name]
    ob.rotation_euler = Euler([r * 3.14159265 / 180 for r in rot_deg])
    if scale is not None:  # None keeps the current scale (imports are often pre-scaled)
        ob.scale = (scale,) * 3 if isinstance(scale, (int, float)) else scale
    lo, hi = world_bounds(ob)
    if lo.x == float("inf"):
        raise ValueError(f"{name} has no mesh in its hierarchy; duplicate it with duplicate()")
    c = (lo + hi) / 2
    ob.location += Vector((xy[0] - c.x, xy[1] - c.y, z - lo.z))
    lo, hi = world_bounds(ob)
    return {"object": ob.name, "min": [round(v, 3) for v in lo], "max": [round(v, 3) for v in hi]}


def _credit(path: Path) -> dict | None:
    for folder in path.parents[:8]:  # itch packs keep credit.json at the pack root
        f = folder / "credit.json"
        if f.is_file():
            return json.loads(f.read_text())
    return None


def import_model(path: str, name: str | None = None, collection: str = "Assets",
                 height: float | None = None, location=(0.0, 0.0, 0.0),
                 on_floor: bool = True) -> dict:
    """Import a model, group it under one empty, optionally scale to `height` metres
    and rest it on the floor at `location`."""
    p = Path(path)
    if not p.is_file():
        return {"error": f"file not found: {p}"}
    ext = p.suffix.lower()
    before = set(bpy.data.objects)
    if ext == ".blend":
        _append_blend(str(p))
    elif ext in MODEL_IMPORTERS:
        if bpy.context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        MODEL_IMPORTERS[ext](str(p))
    else:
        return {"error": f"unsupported format {ext}"}
    new = [ob for ob in bpy.data.objects if ob not in before]
    # The glTF importer adds an Icosphere as bone display shape; it renders as a
    # white ball and inflates the bounds used for height/floor placement.
    shapes = {pb.custom_shape for ob in new if ob.type == "ARMATURE"
              for pb in ob.pose.bones if pb.custom_shape in new}
    for pb in (pb for a in new if a.type == "ARMATURE" for pb in a.pose.bones):
        if pb.custom_shape in shapes:
            pb.custom_shape = None
    new = [ob for ob in new if ob not in shapes]
    for ob in shapes:
        bpy.data.objects.remove(ob)
    if not new:
        return {"error": "importer created no objects"}

    name = name or p.stem
    col = _collection(collection)
    # The root must own `name`: imported parts often share the asset's name.
    clash = bpy.data.objects.get(name)
    if clash is not None and clash in new:
        clash.name = f"{name}_part"
    root = bpy.data.objects.new(name, None)
    root.empty_display_type = "PLAIN_AXES"
    col.objects.link(root)
    for ob in new:
        for c in list(ob.users_collection):
            c.objects.unlink(ob)
        col.objects.link(ob)
        if ob.parent is None:
            ob.parent = root
    bpy.context.view_layer.update()

    lo, hi = _world_bbox(new)
    size = hi - lo
    if height and size.z > 1e-6:
        root.scale *= height / size.z
        bpy.context.view_layer.update()
        lo, hi = _world_bbox(new)
        size = hi - lo
    if on_floor:
        center = (lo + hi) / 2
        root.location += Vector(location) - Vector((center.x, center.y, lo.z))
        bpy.context.view_layer.update()

    meshes = [ob for ob in new if ob.type == "MESH"]
    return {
        "root": root.name,
        "collection": col.name,
        "objects": [ob.name for ob in new],
        "meshes": len(meshes),
        "faces": sum(len(ob.data.polygons) for ob in meshes),
        "armatures": [ob.name for ob in new if ob.type == "ARMATURE"],
        "actions": sorted({ob.animation_data.action.name for ob in new
                           if ob.animation_data and ob.animation_data.action}),
        "size_m": [round(v, 3) for v in size],
        "credit": _credit(p),
    }


def set_hdri(path: str, strength: float = 1.0, rotation_deg: float = 0.0,
             background_visible: bool = True) -> dict:
    """Create a new world using an HDRI and assign it to the current scene.
    The previous world is kept (not deleted) and reported."""
    p = Path(path)
    if not p.is_file():
        return {"error": f"file not found: {p}"}
    scene = bpy.context.scene
    previous = scene.world.name if scene.world else None
    world = bpy.data.worlds.new(f"HDRI_{p.stem}")
    world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()
    coord = nt.nodes.new("ShaderNodeTexCoord")
    mapping = nt.nodes.new("ShaderNodeMapping")
    env = nt.nodes.new("ShaderNodeTexEnvironment")
    bg = nt.nodes.new("ShaderNodeBackground")
    out = nt.nodes.new("ShaderNodeOutputWorld")
    for i, n in enumerate((coord, mapping, env, bg, out)):
        n.location = (i * 260 - 600, 0)
    env.image = bpy.data.images.load(str(p), check_existing=True)
    mapping.inputs["Rotation"].default_value[2] = rotation_deg * 3.14159265 / 180
    bg.inputs["Strength"].default_value = strength
    nt.links.new(coord.outputs["Generated"], mapping.inputs["Vector"])
    nt.links.new(mapping.outputs["Vector"], env.inputs["Vector"])
    nt.links.new(env.outputs["Color"], bg.inputs["Color"])
    nt.links.new(bg.outputs["Background"], out.inputs["Surface"])
    if not background_visible:  # keep the HDRI lighting, render a transparent background
        scene.render.film_transparent = True
    scene.world = world
    return {"world": world.name, "previous_world": previous, "credit": _credit(p)}


def pbr_material(name: str, maps: dict, displacement_scale: float = 0.0,
                 uv_scale: float = 1.0) -> dict:
    """Build a Principled BSDF material from a dict of map paths
    (keys: color, normal, roughness, metallic, ao, displacement, arm, opacity)."""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    out = nt.nodes.get("Material Output")
    coord = nt.nodes.new("ShaderNodeTexCoord")
    mapping = nt.nodes.new("ShaderNodeMapping")
    mapping.inputs["Scale"].default_value = (uv_scale,) * 3
    nt.links.new(coord.outputs["UV"], mapping.inputs["Vector"])
    coord.location, mapping.location = (-1300, 0), (-1100, 0)

    def tex(key: str, y: int, color: bool) -> bpy.types.Node | None:
        f = maps.get(key)
        if not f or not os.path.isfile(f):
            return None
        n = nt.nodes.new("ShaderNodeTexImage")
        n.image = bpy.data.images.load(f, check_existing=True)
        n.image.colorspace_settings.name = "sRGB" if color else "Non-Color"
        n.location = (-800, y)
        n.label = key
        nt.links.new(mapping.outputs["Vector"], n.inputs["Vector"])
        return n

    used = []
    if c := tex("color", 400, True):
        ao = tex("ao", 650, False)
        if ao:
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type, mix.blend_type = "RGBA", "MULTIPLY"
            mix.inputs[0].default_value = 1.0
            mix.location = (-450, 450)
            nt.links.new(c.outputs["Color"], mix.inputs[6])
            nt.links.new(ao.outputs["Color"], mix.inputs[7])
            nt.links.new(mix.outputs[2], bsdf.inputs["Base Color"])
            used.append("ao")
        else:
            nt.links.new(c.outputs["Color"], bsdf.inputs["Base Color"])
        used.append("color")
    if (arm := tex("arm", 100, False)) and not maps.get("roughness"):
        sep = nt.nodes.new("ShaderNodeSeparateColor")
        sep.location = (-450, 100)
        nt.links.new(arm.outputs["Color"], sep.inputs["Color"])
        nt.links.new(sep.outputs["Green"], bsdf.inputs["Roughness"])
        nt.links.new(sep.outputs["Blue"], bsdf.inputs["Metallic"])
        used.append("arm")
    if r := tex("roughness", 150, False):
        nt.links.new(r.outputs["Color"], bsdf.inputs["Roughness"])
        used.append("roughness")
    if m := tex("metallic", -100, False):
        nt.links.new(m.outputs["Color"], bsdf.inputs["Metallic"])
        used.append("metallic")
    if o := tex("opacity", -350, False):
        nt.links.new(o.outputs["Color"], bsdf.inputs["Alpha"])
        used.append("opacity")
    if nm := tex("normal", -600, False):
        nmap = nt.nodes.new("ShaderNodeNormalMap")
        nmap.location = (-450, -600)
        nt.links.new(nm.outputs["Color"], nmap.inputs["Color"])
        nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])
        used.append("normal")
    if displacement_scale and (d := tex("displacement", -850, False)):
        disp = nt.nodes.new("ShaderNodeDisplacement")
        disp.location = (-200, -850)
        disp.inputs["Scale"].default_value = displacement_scale
        nt.links.new(d.outputs["Color"], disp.inputs["Height"])
        nt.links.new(disp.outputs["Displacement"], out.inputs["Displacement"])
        used.append("displacement")
    return {"material": mat.name, "maps_used": used}


def assign_material(object_name: str, material_name: str) -> dict:
    ob = bpy.data.objects.get(object_name)
    mat = bpy.data.materials.get(material_name)
    if ob is None or mat is None or ob.type != "MESH":
        return {"error": "object must be an existing mesh and material must exist"}
    if ob.data.users > 1:
        return {"error": f"mesh {ob.data.name} is shared by {ob.data.users} objects; make single-user first"}
    ob.data.materials.clear()
    ob.data.materials.append(mat)
    return {"object": ob.name, "material": mat.name}
