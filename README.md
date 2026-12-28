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
| Search and import free assets | — | ✅ Poly Haven, ambientCG, BlendKit, Sketchfab, Poly Pizza, your itch.io library |
| Generate a model from text or an image | — | ✅ FLUX + TRELLIS on free Hugging Face ZeroGPU |
| License and attribution tracking | — | ✅ `credit.json` per asset |

## How it works

```mermaid
flowchart LR
    A[Agent] -->|Bash| F[forge.py<br/>search · fetch · generate]
    F -->|HTTP| S[(Poly Haven · ambientCG<br/>Sketchfab · Poly Pizza<br/>BlendKit · itch.io)]
    F -->|Gradio queue| H[(HF Spaces<br/>FLUX → TRELLIS)]
    F --> C[~/.cache/blender-asset-forge<br/>files + credit.json]
    A -->|Blender MCP<br/>execute_blender_code| B[blender_io.py<br/>import · HDRI · PBR]
    C --> B
```

- **`scripts/forge.py`**: shell CLI. Searches, downloads into a local cache, generates models.
  Standard library only; every command prints one JSON document.
- **`scripts/blender_io.py`**: runs inside Blender. Imports a model grouped under one empty,
  scaled to a height and resting on the floor; builds HDRI worlds and PBR materials.
- **`scripts/scene_check.py`**: runs inside Blender before the final render. Flags floating,
  buried or water-borne props, duplicates, hulls cut by water, docks that miss the shore, and
  reads a preview render for focal placement, contrast and blown highlights.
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
BLENDKIT_API_KEY=...
ITCH_API_KEY=...
EOF
chmod 600 ~/.config/blender-asset-forge/env
python3 scripts/forge.py doctor     # shows which keys are set, never their values
```

| Key | Get it | Unlocks |
|---|---|---|
| `HF_TOKEN` | huggingface.co → Settings → Tokens (read) | More daily ZeroGPU time for AI generation |
| `SKETCHFAB_API_TOKEN` | sketchfab.com → Settings → Password & API | Downloads (characters, animals, animated models) |
| `POLY_PIZZA_API_KEY` | poly.pizza → API | Low-poly game-style models |
| `BLENDKIT_API_KEY` | blendkit.com → profile → API key | BlendKit downloads |
| `ITCH_API_KEY` | itch.io → Settings → API keys | Packs you bought or claimed (Kenney, KayKit, …) |

Environment variables still work and take precedence. `FORGE_ENV_FILE` points to another file;
`FORGE_CACHE` moves the cache.

## Usage

```bash
# search
python3 scripts/forge.py search polyhaven "fir tree" --type models
python3 scripts/forge.py search ambientcg "wood floor" --type materials
python3 scripts/forge.py search horrd "rocker switch" --limit 3
python3 scripts/forge.py search sketchfab "deer" --license cc0
python3 scripts/forge.py search all "rock"
python3 scripts/forge.py search itch "dungeon"          # packs in your itch.io library

# download into the cache (glTF falls back to .blend/.fbx when needed)
python3 scripts/forge.py fetch horrd universal-home-221-collection2-cc0
python3 scripts/forge.py fetch polyhaven vintage_microscope --res 2k
python3 scripts/forge.py fetch ambientcg Bark016 --res 1k
python3 scripts/forge.py fetch itch 123456              # download + index a pack you own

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
| [Horrd](https://horrd.com/models/) | AI-assisted props and furniture, GLB only | CC0 | none |
| [Sketchfab](https://sketchfab.com) | Characters, animals, animated models | per model (CC0, CC-BY, …) | download only |
| [Poly Pizza](https://poly.pizza) | Low-poly models | CC0 / CC-BY | yes |
| [BlendKit](https://www.blendkit.com) | Blender-native materials, models, HDRIs (free tier) | Royalty Free / CC0 | download only |
| [itch.io](https://itch.io) | Your library: game asset packs you bought or claimed | per pack (Kenney: CC0) | yes |
| [FLUX.1-schnell](https://huggingface.co/spaces/black-forest-labs/FLUX.1-schnell) → [TRELLIS.2](https://huggingface.co/spaces/microsoft/TRELLIS.2) / [TRELLIS](https://huggingface.co/spaces/trellis-community/TRELLIS) | Text/image → GLB | Apache-2.0 / MIT models; check Space terms | optional |

Select `horrd` explicitly. It is excluded from `search all`. Metadata is free to browse. Check the [daily download allowance](https://horrd.com/v1/quota) before a batch. Forge checks the file size and SHA-256 on both fresh and cached GLBs.

Every download writes a `credit.json` next to the files. CC-BY assets carry a ready-to-paste
`attribution` string.

## Gallery

Every scene below was built by an agent through the Blender MCP server with this skill, in small
staged calls, then rendered headless. Assets come from the sources above; nothing was modelled
by hand.

| | |
|---|---|
| ![Conifer forest river](docs/gallery/river.jpg) | ![Baroque study at dusk](docs/gallery/estudio.jpg) |
| **Conifer forest river**: ~75k scattered Poly Haven instances (firs, ferns, grass, stones) on a procedural valley, refracting water, low mist. Cycles, 512 spp. | **Baroque study at dusk**: Poly Haven furniture, books and props, filled bookcases, oil lamp, smoke from a cigar, volumetric dust. Cycles, 512 spp. |
| ![Baroque study at midnight](docs/gallery/estudio_noche.jpg) | ![Rally drift at sunset](docs/gallery/rally.jpg) |
| **Same study at midnight**: lamp-key lighting with a cold moon fill, AgX High Contrast. | **Rally drift at sunset**: Sketchfab car with counter-steer, wheel spin and motion blur, tyre tracks, 3D gravel scatter, dust, HDRI sun aligned to the lamp. |
| ![Isometric island diorama](docs/gallery/diorama.jpg) | ![Fantasy dungeon](docs/gallery/mazmorra.jpg) |
| **Isometric island diorama (game-ready)**: Quaternius CC0 from Poly Pizza plus an AI-generated lighthouse (FLUX → TRELLIS). EEVEE; ships as a 16 MB GLB. | **Fantasy dungeon (game-ready)**: Kenney CC0 kits from the user's itch.io library on a 4 m grid, three animated characters. EEVEE; ships as a 2.5 MB GLB with 32 animations per character and lights. |

The two game scenes pass `scene_check.py` (nothing floating, nothing on the water, docks reach
land, focal subject readable).

Credits: "Skoda Fabia R5 Rally Car" by SenturyUK (Sketchfab, CC-BY 4.0). Everything else is CC0:
Poly Haven, ambientCG, Quaternius, Kenney.

## Notes and limits

- AI generation runs on shared free GPUs. Anonymous quota is a few minutes a day; a free
  `HF_TOKEN` raises it. Space APIs can change; `forge.py` reads each Space's schema at runtime
  and falls back between backends.
- Generated meshes are dense triangles with baked textures: good for props, they need
  retopology and rigging before animation.
- Poly Haven sets can be heavy (a tree set is 7M faces). Instance them instead of duplicating.

## License

MIT for the code. Downloaded and generated assets keep their own licenses; see `credit.json`.
