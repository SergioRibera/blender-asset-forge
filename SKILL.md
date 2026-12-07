---
name: blender-asset-forge
description: "Use when a Blender scene, model or animation needs ready-made or AI-generated assets for free: find and import 3D models, HDRIs, PBR textures or materials from Poly Haven, ambientCG, Sketchfab or Poly Pizza, or generate a 3D model (GLB) from a text prompt or a reference image with free Hugging Face Spaces (FLUX + TRELLIS). Also when the user asks for props, characters, environments, a sky, a ground material, or 'something like X' to place in a scene, or asks which licenses and credits the assets in a scene need. Works through the Blender MCP execute_blender_code tool; no Blender add-on required."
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
| Characters, animals, stylized or animated models | `sketchfab` (`--license cc0` or `by`) | models | search: none, download: `SKETCHFAB_API_TOKEN` |
| Low-poly game-style props | `polypizza` | models | `POLY_PIZZA_API_KEY` |
| Nothing fits / bespoke design | `generate text` or `generate image` | — | optional `HF_TOKEN` |

Prefer CC0. Poly Haven has ~500 realistic models, no characters. For characters and animals go to
Sketchfab first; generate only when search fails or the user wants a unique design.

## 2. Search, then show the user before downloading big things

```bash
python3 <skill>/scripts/forge.py search polyhaven "tree" --type models --limit 5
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
python3 <skill>/scripts/forge.py fetch sketchfab <uid>
```

Output: `main` (model or HDRI file), or `maps` (texture role → path), plus `credit`.
Use `--res 1k` by default; 2k for hero assets; 4k only when asked. Cache:
`$FORGE_CACHE` or `~/.cache/blender-asset-forge`; repeat fetches are free.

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

## Failure guide

| Symptom | Cause / fix |
|---|---|
| `HTTP 401` Poly Pizza | missing `POLY_PIZZA_API_KEY` |
| Sketchfab `needs SKETCHFAB_API_TOKEN` | free token at sketchfab.com → Settings → Password & API |
| `requested GPU duration ... larger than maximum` | Space default too heavy for free tier; already using 512 for TRELLIS.2, fall back to v1 |
| `space ... is SLEEPING/BUILDING` | wait a minute and retry once, or use `--backend` for the other Space |
| Space API changed (`no endpoint /...`) | run the space's `/gradio_api/info`, update `image_to_3d` in forge.py |
| Imported model huge/tiny or sideways | pass `height=`; glTF is Y-up but the importer converts; FBX may need rotation fix |
