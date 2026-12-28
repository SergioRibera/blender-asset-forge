---
name: blender-asset-forge
description: "Use when a Blender scene, model or animation needs ready-made or AI-generated assets for free: find and import 3D models, HDRIs, PBR textures or materials from Poly Haven, ambientCG, Sketchfab, Poly Pizza, BlendKit or the user's own itch.io library (bought packs such as Kenney), or generate a 3D model (GLB) from a text prompt or a reference image with free Hugging Face Spaces (FLUX + TRELLIS). Also when the user asks for props, characters, environments, a sky, a ground material, or 'something like X' to place in a scene, or asks which licenses and credits the assets in a scene need. Works through the Blender MCP execute_blender_code tool; no Blender add-on required."
license: MIT
---

# Blender asset forge

Free asset pipeline for Blender: **search → fetch into a local cache → import into the open scene**,
or **generate → import** when nothing suitable exists. Two scripts, standard library only:

- `scripts/forge.py` runs in the shell (Bash). Searches, downloads, generates. Prints JSON.
- `scripts/blender_io.py` runs **inside Blender** through `execute_blender_code`. Imports.

`<skill>` below means this skill's directory (resolve the symlink if installed under `~/.claude/skills`).

## 0. Keys

Keys live in `~/.config/blender-asset-forge/env` (`KEY=value` lines, chmod 600). `forge.py` loads
that file into its own process only; nothing is exported to the shell. Real environment variables
win. Check what is configured without printing secrets:

```bash
python3 <skill>/scripts/forge.py doctor
```

Never ask the user to paste a token into the chat; tell them to put it in that file.

## 1. Pick the source (cheapest, safest first)

| Need | Source | Command type | Key |
|---|---|---|---|
| Realistic props, furniture, plants, rocks | `polyhaven` | `--type models` | none, CC0 |
| Sky / lighting (HDRI) | `polyhaven` (best), `ambientcg` | `--type hdris` | none, CC0 |
| Tileable PBR material (wood, ground, metal) | `ambientcg`, `polyhaven` | `--type materials` / `textures` | none, CC0 |
| AI-assisted CC0 props and furniture | `horrd` (explicit only, outside `search all`) | models, GLB | none, daily download limit |
| Characters, animals, stylized or animated models | `sketchfab` (`--license cc0` or `by`) | models | search: none, download: `SKETCHFAB_API_TOKEN` |
| Low-poly game-style props | `polypizza` | models | `POLY_PIZZA_API_KEY` |
| Blender-native procedural materials, vehicles, furniture, props Poly Haven lacks | `blendkit` (free only by default) | `--type materials` / `models` / `hdris` | search: none, download: `BLENDKIT_API_KEY` |
| Game-ready modular kits the user owns (Kenney, Quaternius, KayKit…) | `itch` (their itch.io library) | packs, then single models | `ITCH_API_KEY` |
| Nothing fits / bespoke design | `generate text` or `generate image` | — | optional `HF_TOKEN` |

Prefer CC0. Poly Haven has ~500 realistic models, no characters. For characters and animals go to
Sketchfab first; generate only when search fails or the user wants a unique design.

## 2. Search, then show the user before downloading big things

```bash
python3 <skill>/scripts/forge.py search polyhaven "tree" --type models --limit 5
python3 <skill>/scripts/forge.py search horrd "rocker switch" --limit 3
python3 <skill>/scripts/forge.py search sketchfab "parrot" --license cc0 --limit 8
python3 <skill>/scripts/forge.py search all "rock" --limit 3          # every source at once
```

Each hit has `id`, `name`, `license`, `thumbnail`, `page` (and `faces`, `animated` on Sketchfab).
Present 3-5 candidates with license and link; let the user choose unless the request is unambiguous.
Watch `faces`: >500k faces is heavy for a viewport scene; say so.

## 3. Fetch into the cache

```bash
python3 <skill>/scripts/forge.py fetch polyhaven tree_small_02 --res 1k        # glTF + textures
python3 <skill>/scripts/forge.py fetch polyhaven kloofendal_48d_partly_cloudy_puresky --res 2k
python3 <skill>/scripts/forge.py fetch ambientcg Bark016 --res 1k              # -> "maps": {...}
python3 <skill>/scripts/forge.py fetch horrd universal-home-221-collection2-cc0
python3 <skill>/scripts/forge.py fetch sketchfab <uid>
```

Output: `main` (model or HDRI file), or `maps` (texture role → path), plus `credit`.
Use `--res 1k` by default; 2k for hero assets; 4k only when asked. Cache:
`$FORGE_CACHE` or `~/.cache/blender-asset-forge`; repeat fetches are free.

### itch.io library (packs the user bought or claimed)

`search itch` matches pack titles in the user's library and, once a pack is fetched, the single
models inside it. Packs are zips of hundreds of models, so fetch a pack once, then work per model:

```bash
python3 <skill>/scripts/forge.py search itch "dungeon"            # kind: pack (downloaded: false)
python3 <skill>/scripts/forge.py fetch itch 123456                # several uploads? it lists them
python3 <skill>/scripts/forge.py fetch itch 123456/7890123        # one upload; nested zips extracted
python3 <skill>/scripts/forge.py search itch "wall door"          # kind: model, id 123456:<path>
python3 <skill>/scripts/forge.py fetch itch "123456:Models/GLB format/wall-door.glb"
```

The library is cached for a day (`~/.cache/blender-asset-forge/itch/library.json`; delete it to
refresh). Same model in several formats: the index keeps glb > gltf > blend > fbx > obj. Kenney
packs are CC0; for others read the `license_files` in `credit.json`. Bought packs are for use in
the user's projects, never redistribute the raw files (that includes committing them to a repo).

## 4. Generate with AI (free, Hugging Face ZeroGPU)

```bash
python3 <skill>/scripts/forge.py generate text "a scarlet macaw parrot, cartoon style" --seed 7
python3 <skill>/scripts/forge.py generate image /path/to/reference.png
```

Text → image with FLUX.1-schnell (prompt is wrapped for a single centered object on white),
then image → GLB with TRELLIS.2 (512 res) falling back to TRELLIS v1. Takes 1-3 min.
Show the user the `reference` image path: if the picture is wrong the mesh will be too, so
re-roll with another `--seed` or a sharper prompt before blaming the 3D step.

Quota: anonymous ZeroGPU is a few minutes per day. On "exceeded your ZeroGPU quota / runs limit"
tell the user to set `HF_TOKEN` (free account, read token) and retry, or wait for the reset the
error names. Do not loop retries. Generated meshes are triangle soup with baked textures: fine for
props and background characters, they need retopology and rigging before animation
(see scenario-blender-retopology and scenario-blender-rigging if installed).

## 5. Import into the open Blender scene

Through `execute_blender_code` (or `execute_blender_code_for_cli` for a saved .blend):

```python
exec(open("<skill>/scripts/blender_io.py").read())
result = import_model("<main path>", name="Arbol", height=3.0, location=(2, 0, 0))
```

- `import_model(path, name, collection="Assets", height=None, location=(0,0,0), on_floor=True)`:
  glb/gltf/fbx/obj/stl/ply/usd/blend. Groups everything under one empty named `name`, scales to
  `height` metres, rests it on the floor. Returns objects, faces, armatures, actions, size, credit.
- `set_hdri(path, strength=1.0, rotation_deg=0, background_visible=True)`: makes a new world and
  assigns it; the old world is kept and reported as `previous_world`.
- `pbr_material(name, maps, displacement_scale=0.0, uv_scale=1.0)` then
  `assign_material(object_name, material_name)`: `maps` is the dict from `fetch`.

Rules: inspect the scene first, never delete or replace user objects, keep everything in the
`Assets` collection unless told otherwise. After importing, render a thumbnail or take a viewport
screenshot and check scale, orientation and materials before moving on. For a toon / 2D look,
swap materials for the scene's toon shader instead of keeping the PBR ones.

## Work in stages (never one giant script)

`execute_blender_code` runs on Blender's main thread. A long script freezes the user's Blender
and the MCP call times out (about 2 min), leaving the scene half-built. Build scenes as a
sequence of small calls, each finishing in seconds:

1. **One concern per call:** room shell / import 3-6 assets / place furniture / fill one shelf
   unit / desk props / lights / camera / render settings. Never import, place, light and
   render in the same call.
2. **Save after every stage** (`bpy.ops.wm.save_mainfile()`), after a first
   `save_as_mainfile` to a durable path. A crash or timeout then costs one stage, not the scene.
3. **No depsgraph updates in loops.** Do not call `view_layer.update()` or read `matrix_world`
   per object inside a loop. Use `place()` / `world_bounds()` from `blender_io.py`, which do
   the matrix math themselves, or compute bounds once per source object and reuse them.
4. **Repeats are copies of one source:** many books, rocks or plants are linked duplicates
   (`obj.copy()`, shared mesh) or Geometry Nodes instances, never re-imports.
5. **Cap a call at roughly 150 new objects.** Fill large sets (a bookcase, a forest) in
   several calls, e.g. one shelf unit per call.
6. **Look between stages:** a low-res render (30-40 %, 32-64 samples) or a viewport
   screenshot. Keep final-quality renders for the end, in their own call.
7. **Final renders run outside the live session.** Save, then render the `.blend` with a
   background Blender (`blender -b scene.blend -S <scene> --python-expr "...render(write_still=True)"`,
   enabling the GPU in that process). The user's Blender stays responsive and the render
   survives MCP timeouts.
8. If a call times out, do not resend it. Ask Blender for the state first (what exists,
   `bpy.data.is_dirty`), then continue from the last completed stage.

## 6. Licenses and credits

Every fetched asset folder has a `credit.json`. CC0 needs no credit. CC-BY (common on Sketchfab
and Poly Pizza) **requires** attribution: copy the `attribution` string into the project credits.
Never use CC-BY-NC assets for commercial work; never use assets marked "Editorial".

```bash
python3 <skill>/scripts/forge.py credits      # everything in the cache with license + author
```

## Scattering imported variants (dense vegetation)

Poly Haven sets (trees, grass, ferns, rocks) arrive as one mesh object per variant with the origin
at its base. For dense scenes, move variants into excluded "library" collections and instance them
with a Geometry Nodes scatter (Distribute Points on Faces → Instance on Points with Collection Info,
Separate + Reset Children, Pick Instance) driven by per-vertex density attributes on the terrain.
Instances keep VRAM low: ~75k instances of 7M-face trees render on a 12 GB GPU.

Blender 5.x: Geometry Nodes modifier inputs are no longer ID properties. Set them with
`getattr(mod.properties.inputs, socket.identifier).value = x`, not `mod["Socket_1"] = x`.

## Imported-asset pitfalls

- **glTF splits big meshes into 65,535-vertex chunks.** One chunk can hold parts of several
  wheels or panels, so its bounding box looks absurd (a 3.4 m "tyre"). Never delete parts of an
  imported model because the bbox looks wrong; inspect vertex distributions first.
- **Ground a vehicle by its tyres, not its bbox:** take a low percentile (0.5 %) of the tyre
  vertices' world Z to ignore stray vertices, then raycast the road under the car.
- **Sketchfab models are often display pieces:** check for extra wheels, stands or shadow
  planes before placing, and render a check from the shot camera.
- **Align the sun lamp with the HDRI sun:** find the brightest pixel of the HDRI
  (`u,v` → azimuth `(u-0.5)·2π = atan2(y,-x)`, elevation `v·180-90`) and rotate the world
  mapping so it sits where the shot needs it. A low sun is blocked by tall trees; lift the
  lamp a few degrees or open a gap in the tree line.

- **Boats and anything floating on a flat water plane:** the plane cuts through hollow hulls.
  Find the hull's interior floor (lowest up-facing faces near the centre) and raise the boat
  until that floor is ~0.1 m above the water; the keel stays under, so it still reads as
  floating. This is also the game-engine fix (no depth-mask shader needed).

- **Ground check before the final render** (raycast the terrain, no depsgraph loop): for trees
  sample a 0.45 m ring around the trunk, for props ~30 % of their footprint, and set the base
  5 cm under the lowest hit. A trunk over a cliff edge cannot be sunk: move it inland to a flat,
  free spot, and test the terrain material too (never onto `Camino`/`Arena`).
- **Buildings on slopes get a terrain pad**, not a sink: flatten terrain vertices under the
  footprint (+0.3 m) to the base height with a ~2 m smoothstep falloff, then re-ground every
  prop, because pads lift and lower the ground around them.
- **Every prop needs a support:** cargo on the dock deck or on land, never on the water plane;
  a dock must reach the shore. Stacked items sit on the top of what is under them.
- Steep terrain faces (normal z < 0.5) read better as rock than as soil or sand.
- `place(..., scale=None)` keeps the current scale; pass a number only to rescale.

## Scene check before the final render (mandatory)

`scripts/scene_check.py` checks how objects sit in the world, which mesh QA does not:

```bash
blender -b scene.blend -P <skill>/scripts/scene_check.py -- \
    --image preview.png --focal Hero --key Chest Boss --json report.json
```

Or live: `exec(open("<skill>/scripts/scene_check.py").read()); result = scene_check()`.

- `scene_check()` errors: something floating, resting on the water plane, nothing under it,
  exact duplicates, a hull interior below the water, a dock or bridge with no end on land,
  importer helper shapes in the render. Warnings: base hanging over a cliff, gaps under a base
  on a slope, buried objects, implausible sizes for the name (barrel, door, character, tree…).
  Ground, water, floaters and connectors are found by name (`Isla`, `Agua`, `bote`, `muelle`…)
  or passed with `--ground/--water/--floaters/--connectors`; `--ignore` skips intended cases
  (flames inside a brazier). Floor modules at the scene's lowest level count as ground.
- `frame_check(image, focal, key)` on a preview render: focal point vs thirds or centre,
  subject contrast against its surroundings, subject tiny in frame, lost in shadow or blown
  out, key objects cut by the frame or hidden behind others, clipped/crushed frame,
  lopsided visual weight.

Fix every error, fix or justify every warning, re-run until it passes. Mesh-level QA inside one
asset (z-fighting, normals, detached islands) is `blender-asset-qa`'s `qa_check.py` if installed.

## Modular kits (Kenney and similar)

- **Measure before building:** read each GLB's accessor min/max (no Blender needed) to get the
  grid. Kenney's Modular Dungeon Kit is a 4 m grid, 20/12 m rooms, 4.2 m walls; Mini Dungeon and
  Graveyard props are ~0.4x human scale (scale x2.4-2.5 next to the modular kit).
- **Snap by origin, not by bounds:** kit origins sit at the cell centre on the floor, so set
  `root.location` to the cell centre. `place()` centres the bounding box, which shifts
  asymmetric pieces (an open door, a corridor end).
- **Render a top-down orthographic Workbench view** of the kit and of the layout before dressing:
  it shows which sides of each room are open, wrong rotations, and doorways left open to the void.
- **Seal unused doorways** with the kit's wall piece; delete stray floor-detail islands that
  stick out past the wall (shared mesh, so once fixes every copy).
- **Animated characters** (Kenney Mini characters ship 32 actions each) keep their actions in
  the glTF export; `import_model` drops the importer's bone-shape icosphere so it neither
  renders nor inflates the size.
- Packs reuse texture file names (`colormap.png`); Blender keeps them apart as `colormap`,
  `colormap.001`… pointing at each pack's file. Wrong colours usually mean a palette choice of
  the pack (Graveyard flames are green), not a texture mix-up.
- **EEVEE world volume darkens everything 30+ m away** (sun and ambient get absorbed): skip it
  for top-down game cameras; use bloom and emissive props for atmosphere.
- Node tricks on a palette texture (masking the flame colour to emission) render in Blender
  but do not survive glTF export; engines get the plain texture.

## Failure guide

| Symptom | Cause / fix |
|---|---|
| `HTTP 401` Poly Pizza | missing `POLY_PIZZA_API_KEY` |
| Sketchfab `needs SKETCHFAB_API_TOKEN` | free token at sketchfab.com → Settings → Password & API |
| `requested GPU duration ... larger than maximum` | Space default too heavy for free tier; already using 512 for TRELLIS.2, fall back to v1 |
| `space ... is SLEEPING/BUILDING` | wait a minute and retry once, or use `--backend` for the other Space |
| Space API changed (`no endpoint /...`) | run the space's `/gradio_api/info`, update `image_to_3d` in forge.py |
| Imported model huge/tiny or sideways | pass `height=`; glTF is Y-up but the importer converts; FBX may need rotation fix |
