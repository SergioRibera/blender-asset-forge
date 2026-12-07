<div align="center">

# blender-asset-forge

**Free assets and free AI-generated models for agents that drive Blender.**

Search, download and import CC0 models, HDRIs and PBR materials, or generate a 3D model from a
prompt, straight into the open scene. Built as an agent skill on top of the official
[Blender MCP server](https://www.blender.org/lab/mcp-server/).

![License: MIT](https://img.shields.io/badge/license-MIT-blue)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB)
![Dependencies: none](https://img.shields.io/badge/dependencies-stdlib%20only-success)
![Blender 5.x](https://img.shields.io/badge/Blender-5.x-E87D0D)

</div>

---

## Why

The official Blender MCP server gives an agent precise control of Blender: Python execution,
API docs, scene inspection, screenshots. What it does not do is bring things into the scene.
`blender-asset-forge` fills that gap without adding a second Blender add-on, without telemetry,
and without paid services.

| | Official Blender MCP | + blender-asset-forge |
|---|---|---|
| Model, light, render with `bpy` | ✅ | ✅ |
| Search and import free assets | — | ✅ Poly Haven, ambientCG, Sketchfab, Poly Pizza |
| Generate a model from text or an image | — | ✅ FLUX + TRELLIS on free Hugging Face ZeroGPU |
| License and attribution tracking | — | ✅ `credit.json` per asset |

## How it works

```mermaid
flowchart LR
    A[Agent] -->|Bash| F[forge.py<br/>search · fetch · generate]
    F -->|HTTP| S[(Poly Haven · ambientCG<br/>Sketchfab · Poly Pizza)]
    F -->|Gradio queue| H[(HF Spaces<br/>FLUX → TRELLIS)]
    F --> C[~/.cache/blender-asset-forge<br/>files + credit.json]
    A -->|Blender MCP<br/>execute_blender_code| B[blender_io.py<br/>import · HDRI · PBR]
    C --> B
```

- **`scripts/forge.py`**: shell CLI. Searches, downloads into a local cache, generates models.
  Standard library only; every command prints one JSON document.
- **`scripts/blender_io.py`**: runs inside Blender. Imports a model grouped under one empty,
  scaled to a height and resting on the floor; builds HDRI worlds and PBR materials.
- **`SKILL.md`**: the workflow the agent follows, which source to pick, licensing rules,
  failure guide.

## Install

```bash
git clone https://github.com/SergioRibera/blender-asset-forge
ln -s "$PWD/blender-asset-forge" ~/.claude/skills/blender-asset-forge
```

You also need Blender 5.x with the official MCP server connected to your agent.

## Keys (optional, all free)

Everything works without keys except Sketchfab downloads, Poly Pizza, and AI generation beyond
the small anonymous quota. Put keys in a private file that only `forge.py` reads; they are never
exported to your shell or stored in agent settings:

```bash
mkdir -p ~/.config/blender-asset-forge
cat > ~/.config/blender-asset-forge/env <<'EOF'
HF_TOKEN=hf_...
SKETCHFAB_API_TOKEN=...
POLY_PIZZA_API_KEY=...
EOF
chmod 600 ~/.config/blender-asset-forge/env
python3 scripts/forge.py doctor     # shows which keys are set, never their values
```

| Key | Get it | Unlocks |
|---|---|---|
| `HF_TOKEN` | huggingface.co → Settings → Tokens (read) | More daily ZeroGPU time for AI generation |
| `SKETCHFAB_API_TOKEN` | sketchfab.com → Settings → Password & API | Downloads (characters, animals, animated models) |
| `POLY_PIZZA_API_KEY` | poly.pizza → API | Low-poly game-style models |

Environment variables still work and take precedence. `FORGE_ENV_FILE` points to another file;
`FORGE_CACHE` moves the cache.

## Usage

```bash
# search
python3 scripts/forge.py search polyhaven "fir tree" --type models
python3 scripts/forge.py search ambientcg "wood floor" --type materials
python3 scripts/forge.py search sketchfab "deer" --license cc0
python3 scripts/forge.py search all "rock"

# download into the cache (glTF falls back to .blend/.fbx when needed)
python3 scripts/forge.py fetch polyhaven vintage_microscope --res 2k
python3 scripts/forge.py fetch ambientcg Bark016 --res 1k

# generate a GLB for free
python3 scripts/forge.py generate text "a scarlet macaw parrot, cartoon style" --seed 7
python3 scripts/forge.py generate image ./reference.png

# licenses of everything you fetched
python3 scripts/forge.py credits
```

Inside Blender, through the MCP `execute_blender_code` tool:

```python
exec(open("/path/to/blender-asset-forge/scripts/blender_io.py").read())
result = import_model("/path/to/model.gltf", name="Microscope", height=0.4, location=(0, 0, 0.83))
result = set_hdri("/path/to/sky.hdr", strength=0.8)
mat = pbr_material("Bark", maps)            # maps = the "maps" dict returned by fetch
assign_material("Log", mat["material"])
```

## Sources

| Source | Content | License | Key |
|---|---|---|---|
| [Poly Haven](https://polyhaven.com) | ~500 realistic models, HDRIs, textures | CC0 | none |
| [ambientCG](https://ambientcg.com) | PBR materials, HDRIs | CC0 | none |
| [Sketchfab](https://sketchfab.com) | Characters, animals, animated models | per model (CC0, CC-BY, …) | download only |
| [Poly Pizza](https://poly.pizza) | Low-poly models | CC0 / CC-BY | yes |
| [FLUX.1-schnell](https://huggingface.co/spaces/black-forest-labs/FLUX.1-schnell) → [TRELLIS.2](https://huggingface.co/spaces/microsoft/TRELLIS.2) / [TRELLIS](https://huggingface.co/spaces/trellis-community/TRELLIS) | Text/image → GLB | Apache-2.0 / MIT models; check Space terms | optional |

Every download writes a `credit.json` next to the files. CC-BY assets carry a ready-to-paste
`attribution` string.

## What it has been used for

Built and tested by building real scenes with an agent in Blender 5.3:

- **Naturalist's study at dusk**: 11 CC0 assets (desk, microscope, oil lamp, books, plant,
  floor and plaster materials, sunset HDRI) in a procedurally built room, Cycles, depth of field,
  volumetric dust.
- **Conifer forest river**: ~75k scattered instances (fir trees, saplings, ferns, grass,
  ground cover, river stones) over a procedural valley terrain, moss rocks in 4K, refracting
  water, low mist, Cycles on a 12 GB GPU.

## Notes and limits

- AI generation runs on shared free GPUs. Anonymous quota is a few minutes a day; a free
  `HF_TOKEN` raises it. Space APIs can change; `forge.py` reads each Space's schema at runtime
  and falls back between backends.
- Generated meshes are dense triangles with baked textures: good for props, they need
  retopology and rigging before animation.
- Poly Haven sets can be heavy (a tree set is 7M faces). Instance them instead of duplicating.

## License

MIT for the code. Downloaded and generated assets keep their own licenses; see `credit.json`.
