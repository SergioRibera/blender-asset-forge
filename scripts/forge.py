#!/usr/bin/env python3
"""blender-asset-forge: search, download and AI-generate free 3D assets.

Standard library only. Every command prints one JSON document on stdout;
progress and diagnostics go to stderr.

    forge.py search polyhaven parrot --type models
    forge.py fetch polyhaven ArmChair_01 --res 1k
    forge.py generate text "a scarlet macaw parrot, cartoon style"
    forge.py generate image ./ref.png
    forge.py credits

Keys (all optional) are read from the environment or, preferably, from
~/.config/blender-asset-forge/env (KEY=VALUE lines, chmod 600):
    HF_TOKEN               Hugging Face token, raises the free ZeroGPU quota
    SKETCHFAB_API_TOKEN    needed to download from Sketchfab (search works without)
    POLY_PIZZA_API_KEY     needed for Poly Pizza
    BLENDKIT_API_KEY       needed to download from BlendKit (search works without)
    ITCH_API_KEY           your itch.io library (owned packs, e.g. Kenney)
    FORGE_CACHE            cache dir (default: $XDG_CACHE_HOME/blender-asset-forge)
    FORGE_ENV_FILE         alternative path for the key file
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any

USER_AGENT = "blender-asset-forge/0.1"
TIMEOUT = 60


# --------------------------------------------------------------------------- #
# plumbing
# --------------------------------------------------------------------------- #
class ForgeError(RuntimeError):
    """Expected failure with a message meant for the user."""


def log(msg: str) -> None:
    print(f"[forge] {msg}", file=sys.stderr, flush=True)


def config_file() -> Path:
    if env := os.environ.get("FORGE_ENV_FILE"):
        return Path(env).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "blender-asset-forge" / "env"


def load_env_file() -> None:
    """Load KEY=VALUE lines from the forge config file into this process only.

    Real environment variables win. The file is never exported to the shell,
    so tokens stay out of the system environment and out of agent settings.
    """
    path = config_file()
    if not path.is_file():
        return
    if path.stat().st_mode & 0o077:
        log(f"warning: {path} is readable by others; run: chmod 600 {path}")
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        if key and value:
            os.environ.setdefault(key, value)


def cache_root() -> Path:
    if env := os.environ.get("FORGE_CACHE"):
        return Path(env).expanduser()
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "blender-asset-forge"


def _request(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None,
             method: str | None = None) -> urllib.request.Request:
    h = {"User-Agent": USER_AGENT}
    h.update(headers or {})
    return urllib.request.Request(url, data=data, headers=h, method=method)


def http_json(url: str, *, payload: Any = None, headers: dict[str, str] | None = None) -> Any:
    data = None
    h = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload).encode()
        h["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(_request(url, data=data, headers=h), timeout=TIMEOUT) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:500]
        raise ForgeError(f"HTTP {e.code} on {url}: {body}") from None
    except urllib.error.URLError as e:
        raise ForgeError(f"network error on {url}: {e.reason}") from None


def download(url: str, dest: Path, *, headers: dict[str, str] | None = None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with urllib.request.urlopen(_request(url, headers=headers), timeout=TIMEOUT) as r, \
                open(tmp, "wb") as f:
            shutil.copyfileobj(r, f, length=1 << 20)
    except urllib.error.HTTPError as e:
        tmp.unlink(missing_ok=True)
        raise ForgeError(f"HTTP {e.code} downloading {url}") from None
    tmp.replace(dest)
    return dest


def safe_extract(zip_path: Path, dest: Path) -> list[Path]:
    """Extract a zip, refusing entries that escape dest."""
    dest = dest.resolve()
    out: list[Path] = []
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            target = (dest / info.filename).resolve()
            if not target.is_relative_to(dest):
                raise ForgeError(f"unsafe path in archive: {info.filename}")
            if info.is_dir():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            out.append(target)
    return out


def slug(text: str, n: int = 48) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return s[:n] or "asset"


def write_credit(folder: Path, record: dict[str, Any]) -> None:
    record = {**record, "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    (folder / "credit.json").write_text(json.dumps(record, indent=2, ensure_ascii=False))


def score(query: str, *fields: Any) -> int:
    """Crude relevance: every query word must appear somewhere; exact-word hits weigh more."""
    words = [w for w in re.split(r"\W+", query.lower()) if w]
    hay = " ".join(str(f) for f in fields).lower()
    tokens = set(re.split(r"\W+", hay))
    if not words:
        return 1
    if not all(w in hay for w in words):
        return 0
    return sum(3 if w in tokens else 1 for w in words)


MAP_PATTERNS = {
    "color": r"(diff|diffuse|color|albedo|basecolor|base_color)",
    "normal": r"(nor_gl|normalgl|normal_gl|_normal(?!dx))",
    "roughness": r"(rough)",
    "metallic": r"(metal)",
    "ao": r"(_ao_|ambientocclusion|_ao\.)",
    "displacement": r"(disp|height)",
    "arm": r"(_arm_)",
    "opacity": r"(opacity|alpha)",
}


def classify_maps(files: list[Path]) -> dict[str, str]:
    maps: dict[str, str] = {}
    for f in sorted(files):
        if f.suffix.lower() not in {".jpg", ".jpeg", ".png", ".exr", ".tif", ".tiff"}:
            continue
        name = f.name.lower()
        if "nor_dx" in name or "normaldx" in name or "preview" in name:
            continue
        for key, pat in MAP_PATTERNS.items():
            if key not in maps and re.search(pat, name):
                maps[key] = str(f)
                break
    return maps


# --------------------------------------------------------------------------- #
# Poly Haven (CC0, no key)  https://api.polyhaven.com
# --------------------------------------------------------------------------- #
PH_API = "https://api.polyhaven.com"
PH_TYPES = {"models": "models", "hdris": "hdris", "textures": "textures",
            "model": "models", "hdri": "hdris", "texture": "textures"}


def polyhaven_search(query: str, kind: str, limit: int) -> list[dict[str, Any]]:
    t = PH_TYPES.get(kind)
    if not t:
        raise ForgeError(f"polyhaven types: models, hdris, textures (got {kind!r})")
    assets = http_json(f"{PH_API}/assets?t={t}")
    hits = []
    for aid, a in assets.items():
        s = score(query, aid, a.get("name"), a.get("tags"), a.get("categories"))
        if s:
            hits.append((s, a.get("download_count", 0), aid, a))
    hits.sort(key=lambda h: (-h[0], -h[1]))
    return [{
        "source": "polyhaven", "id": aid, "name": a.get("name"), "type": t,
        "tags": a.get("tags", [])[:8], "license": "CC0",
        "thumbnail": f"https://cdn.polyhaven.com/asset_img/thumbs/{aid}.png?width=256",
        "page": f"https://polyhaven.com/a/{aid}",
    } for _, _, aid, a in hits[:limit]]


def _ph_pick(entry: dict[str, Any], res: str) -> tuple[str, dict[str, Any]]:
    if res in entry:
        return res, entry[res]
    order = ["1k", "2k", "4k", "8k", "16k"]
    for r in order:
        if r in entry:
            return r, entry[r]
    raise ForgeError("no resolution available")


def polyhaven_fetch(aid: str, res: str, fmt: str | None) -> dict[str, Any]:
    info = http_json(f"{PH_API}/info/{aid}")
    files = http_json(f"{PH_API}/files/{aid}")
    kind = {0: "hdris", 1: "textures", 2: "models"}.get(info.get("type"), "models")
    folder = cache_root() / "polyhaven" / f"{aid}_{res}"
    result: dict[str, Any] = {"source": "polyhaven", "id": aid, "type": kind, "folder": str(folder)}

    if kind == "hdris":
        r, e = _ph_pick(files["hdri"], res)
        f = e.get(fmt or "hdr") or e.get("exr")
        result["main"] = str(download(f["url"], folder / Path(f["url"]).name))
        result["resolution"] = r
    elif kind == "models":
        fmt = fmt or next((f for f in ("gltf", "blend", "fbx", "usd") if f in files), "gltf")
        if fmt not in files:
            raise ForgeError(f"{aid}: formats available {sorted(k for k in files if k in ('gltf','blend','fbx','usd'))}")
        r, e = _ph_pick(files[fmt], res)
        main = e[fmt]
        main_path = download(main["url"], folder / Path(main["url"]).name)
        for rel, inc in (main.get("include") or {}).items():
            download(inc["url"], folder / rel)
        result["main"] = str(main_path)
        result["resolution"] = r
    else:  # textures: individual maps
        want = {"Diffuse": "color", "nor_gl": "normal", "Rough": "roughness", "Metal": "metallic",
                "AO": "ao", "Displacement": "displacement", "arm": "arm"}
        # some textures ship colour variants (col_1, col_2, ...) instead of Diffuse
        variants = sorted(k for k in files if k.lower().startswith("col"))
        if "Diffuse" not in files and variants:
            want = {variants[0]: "color", **{k: v for k, v in want.items() if k != "Diffuse"}}
            result["color_variants"] = variants
        maps: dict[str, str] = {}
        for key, role in want.items():
            if key not in files:
                continue
            r, e = _ph_pick(files[key], res)
            ext = fmt or ("png" if role in ("displacement",) and "png" in e else "jpg")
            f = e.get(ext) or next(iter(e.values()))
            maps[role] = str(download(f["url"], folder / Path(f["url"]).name))
            result["resolution"] = r
        result["maps"] = maps

    authors = ", ".join(info.get("authors", {}).keys())
    credit = {"source": "polyhaven", "id": aid, "name": info.get("name"), "license": "CC0",
              "authors": authors, "url": f"https://polyhaven.com/a/{aid}"}
    write_credit(folder, credit)
    result["credit"] = credit
    return result


# --------------------------------------------------------------------------- #
# ambientCG (CC0, no key)  https://ambientcg.com/api/v2
# --------------------------------------------------------------------------- #
ACG_API = "https://ambientcg.com/api/v2/full_json"
ACG_TYPES = {"materials": "Material", "material": "Material", "textures": "Material",
             "hdris": "HDRI", "hdri": "HDRI", "models": "3DModel", "model": "3DModel"}


def ambientcg_search(query: str, kind: str, limit: int) -> list[dict[str, Any]]:
    t = ACG_TYPES.get(kind)
    if not t:
        raise ForgeError(f"ambientcg types: materials, hdris, models (got {kind!r})")
    qs = urllib.parse.urlencode({"q": query, "type": t, "limit": limit, "sort": "Popular",
                                 "include": "tagData,previewData"})
    data = http_json(f"{ACG_API}?{qs}")
    out = []
    for a in data.get("foundAssets", []):
        prev = (a.get("previewImage") or {})
        out.append({
            "source": "ambientcg", "id": a["assetId"], "name": a.get("displayName") or a["assetId"],
            "type": a.get("dataType"), "tags": (a.get("tags") or [])[:8], "license": "CC0",
            "thumbnail": prev.get("256-PNG") or prev.get("128-PNG"),
            "page": f"https://ambientcg.com/view?id={a['assetId']}",
        })
    return out


def ambientcg_fetch(aid: str, res: str, fmt: str | None) -> dict[str, Any]:
    qs = urllib.parse.urlencode({"id": aid, "include": "downloadData"})
    data = http_json(f"{ACG_API}?{qs}")
    found = data.get("foundAssets") or []
    if not found:
        raise ForgeError(f"ambientcg: no asset {aid}")
    a = found[0]
    downloads = a["downloadFolders"]["default"]["downloadFiletypeCategories"]["zip"]["downloads"]
    attrs = {d["attribute"]: d for d in downloads}
    want = [f"{res.upper()}-{(fmt or 'JPG').upper()}", f"{res.upper()}-HDR", f"{res.upper()}-EXR",
            "1K-JPG", "2K-JPG", "1K-HDR", "2K-HDR"]
    pick = next((attrs[w] for w in want if w in attrs), downloads[0])
    folder = cache_root() / "ambientcg" / f"{aid}_{pick['attribute']}"
    zpath = download(pick["downloadLink"], folder / pick["fileName"])
    files = safe_extract(zpath, folder)
    result: dict[str, Any] = {"source": "ambientcg", "id": aid, "type": a.get("dataType"),
                              "folder": str(folder), "variant": pick["attribute"]}
    hdr = [f for f in files if f.suffix.lower() in (".hdr", ".exr")]
    models = [f for f in files if f.suffix.lower() in (".obj", ".fbx", ".glb", ".gltf", ".blend", ".usdc", ".usdz")]
    if a.get("dataType") == "HDRI" and hdr:
        result["main"] = str(hdr[0])
    elif a.get("dataType") == "3DModel" and models:  # material zips also ship a preview .usdc
        result["main"] = str(models[0])
        result["maps"] = classify_maps(files)
    else:
        result["maps"] = classify_maps(files)
    credit = {"source": "ambientcg", "id": aid, "license": "CC0",
              "authors": "ambientCG (Lennart Demes)", "url": f"https://ambientcg.com/view?id={aid}"}
    write_credit(folder, credit)
    result["credit"] = credit
    return result


# --------------------------------------------------------------------------- #
# Horrd (opt-in, first-party CC0 GLBs only)
# --------------------------------------------------------------------------- #
HORRD = "https://horrd.com"


def _horrd_model(row: dict[str, Any]) -> bool:
    if not isinstance(row, dict) or not isinstance(row.get("title"), str):
        return False
    uid = row.get("id")
    return (isinstance(uid, str) and bool(re.fullmatch(r"[a-z0-9_-]{1,63}", uid))
            and row.get("provider") == "horrd" and row.get("kind") == "Model"
            and row.get("license") == "CC0-1.0" and row.get("page") == f"{HORRD}/asset/{uid}"
            and isinstance(row.get("files"), (list, dict)) and "GLB" in row["files"])


def horrd_search(query: str, kind: str, limit: int) -> list[dict[str, Any]]:
    if kind not in ("model", "models") or limit < 1:
        return []
    params = urllib.parse.urlencode({"provider": "horrd", "kind": "Model", "q": query,
                                     "limit": min(limit, 50)})
    data = http_json(f"{HORRD}/v1/assets?{params}")
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ForgeError("Invalid Horrd search response")
    return [{"source": "horrd", "id": m["id"], "name": m["title"], "license": m["license"],
             "thumbnail": m.get("preview"), "page": m["page"]}
            for m in data["items"][:limit] if _horrd_model(m)]


def horrd_fetch(uid: str, res: str, fmt: str | None) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z0-9_-]{1,63}", uid) or fmt not in (None, "glb"):
        raise ForgeError("Horrd requires a model ID and supports GLB only")
    meta = http_json(f"{HORRD}/v1/assets/{uid}")
    if not _horrd_model(meta) or meta["id"] != uid or not isinstance(meta["files"], dict):
        raise ForgeError("Expected a first-party Horrd CC0 model")
    file = meta["files"]["GLB"]
    url = f"{HORRD}/assets/files/{uid}-model.glb"
    if (not isinstance(file, dict) or file.get("url") != url
            or not isinstance(file.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", file["sha256"])
            or not isinstance(file.get("bytes"), int) or file["bytes"] <= 0):
        raise ForgeError("Invalid Horrd file metadata")
    folder = cache_root() / "horrd" / uid
    # A new revision gets its own file. Verify cached bytes before every import.
    main = download(url, folder / (file["sha256"] + ".glb"))
    digest = hashlib.sha256()
    with main.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    if main.stat().st_size != file["bytes"] or digest.hexdigest() != file["sha256"]:
        main.unlink(missing_ok=True)
        raise ForgeError("Horrd GLB size or SHA-256 mismatch")
    credit = {"source": "horrd", "id": uid, "name": meta["title"], "authors": meta.get("author"),
              "url": meta["page"], "license": meta["license"], "sha256": file["sha256"],
              "license_url": "https://creativecommons.org/publicdomain/zero/1.0/"}
    write_credit(folder, credit)
    return {"source": "horrd", "id": uid, "type": "models", "folder": str(folder),
            "main": str(main), "credit": credit}


# --------------------------------------------------------------------------- #
# Sketchfab (search free; download needs a free account token)
# --------------------------------------------------------------------------- #
SF_API = "https://api.sketchfab.com/v3"


def sketchfab_search(query: str, kind: str, limit: int, license_: str | None) -> list[dict[str, Any]]:
    params = {"type": "models", "q": query, "downloadable": "true", "count": min(limit, 24),
              "archives_flavours": "false"}
    if license_:
        params["license"] = license_
    data = http_json(f"{SF_API}/search?{urllib.parse.urlencode(params)}")
    out = []
    for m in data.get("results", []):
        thumbs = sorted((m.get("thumbnails") or {}).get("images", []), key=lambda i: i.get("width", 0))
        thumb = next((t["url"] for t in thumbs if t.get("width", 0) >= 200), thumbs[-1]["url"] if thumbs else None)
        out.append({
            "source": "sketchfab", "id": m["uid"], "name": m.get("name"),
            "author": (m.get("user") or {}).get("username"),
            "license": (m.get("license") or {}).get("label"),
            "faces": m.get("faceCount"), "animated": bool(m.get("animationCount")),
            "thumbnail": thumb, "page": m.get("viewerUrl"),
        })
    return out


def sketchfab_fetch(uid: str, res: str, fmt: str | None) -> dict[str, Any]:
    token = os.environ.get("SKETCHFAB_API_TOKEN")
    if not token:
        raise ForgeError("Sketchfab download needs SKETCHFAB_API_TOKEN (free: sketchfab.com -> Settings -> Password & API)")
    auth = {"Authorization": f"Token {token}"}
    meta = http_json(f"{SF_API}/models/{uid}")
    links = http_json(f"{SF_API}/models/{uid}/download", headers=auth)
    folder = cache_root() / "sketchfab" / uid
    if "glb" in links and (fmt in (None, "glb")):
        main = download(links["glb"]["url"], folder / f"{slug(meta.get('name', uid))}.glb")
    elif "gltf" in links:
        zpath = download(links["gltf"]["url"], folder / "model.zip")
        files = safe_extract(zpath, folder)
        main = next((f for f in files if f.suffix == ".gltf"), files[0])
    else:
        raise ForgeError(f"sketchfab: no glb/gltf download for {uid}: {list(links)}")
    lic = meta.get("license") or {}
    user = meta.get("user") or {}
    credit = {"source": "sketchfab", "id": uid, "name": meta.get("name"),
              "license": lic.get("label"), "license_url": lic.get("url"),
              "authors": user.get("displayName") or user.get("username"),
              "url": meta.get("viewerUrl"),
              "attribution": f"\"{meta.get('name')}\" by {user.get('displayName') or user.get('username')} "
                             f"({meta.get('viewerUrl')}) licensed under {lic.get('label')}"}
    write_credit(folder, credit)
    return {"source": "sketchfab", "id": uid, "type": "models", "folder": str(folder),
            "main": str(main), "animated": bool(meta.get("animationCount")), "credit": credit}


# --------------------------------------------------------------------------- #
# Poly Pizza (free key)  https://poly.pizza/docs
# --------------------------------------------------------------------------- #
PP_API = "https://api.poly.pizza/v1.1"


def _pp_headers() -> dict[str, str]:
    key = os.environ.get("POLY_PIZZA_API_KEY")
    if not key:
        raise ForgeError("Poly Pizza needs POLY_PIZZA_API_KEY (free: poly.pizza/settings/api)")
    return {"x-auth-token": key}


def _pp_item(m: dict[str, Any]) -> dict[str, Any]:
    creator = m.get("Creator") or {}
    return {"source": "polypizza", "id": m.get("ID"), "name": m.get("Title"),
            "author": creator.get("Username") if isinstance(creator, dict) else creator,
            "license": m.get("Licence") or m.get("License"),
            "animated": bool(m.get("Animated")), "thumbnail": m.get("Thumbnail"),
            "download": m.get("Download"), "page": f"https://poly.pizza/m/{m.get('ID')}"}


def polypizza_search(query: str, kind: str, limit: int) -> list[dict[str, Any]]:
    data = http_json(f"{PP_API}/search/{urllib.parse.quote(query)}", headers=_pp_headers())
    return [_pp_item(m) for m in (data.get("results") or [])[:limit]]


def polypizza_fetch(mid: str, res: str, fmt: str | None) -> dict[str, Any]:
    m = _pp_item(http_json(f"{PP_API}/model/{urllib.parse.quote(mid)}", headers=_pp_headers()))
    if not m["download"]:
        raise ForgeError(f"polypizza: no download url for {mid}")
    folder = cache_root() / "polypizza" / mid
    main = download(m["download"], folder / f"{slug(m['name'] or mid)}.glb")
    credit = {"source": "polypizza", "id": mid, "name": m["name"], "license": m["license"],
              "authors": m["author"], "url": m["page"],
              "attribution": f"\"{m['name']}\" by {m['author']} ({m['page']}) {m['license']}"}
    write_credit(folder, credit)
    return {"source": "polypizza", "id": mid, "type": "models", "folder": str(folder),
            "main": str(main), "animated": m["animated"], "credit": credit}


# --------------------------------------------------------------------------- #
# BlendKit (search free; download needs a free account API key)
# --------------------------------------------------------------------------- #
BK_API = "https://www.blendkit.com/api/v1"
BK_TYPES = {"models": "model", "model": "model", "materials": "material", "material": "material",
            "textures": "material", "hdris": "hdr", "hdri": "hdr", "scenes": "scene", "brushes": "brush"}


def blendkit_search(query: str, kind: str, limit: int, include_paid: bool = False) -> list[dict[str, Any]]:
    t = BK_TYPES.get(kind)
    if not t:
        raise ForgeError(f"blendkit types: {sorted(set(BK_TYPES))} (got {kind!r})")
    q = f"{query} asset_type:{t}" + ("" if include_paid else " is_free:true")
    data = http_json(f"{BK_API}/search/?{urllib.parse.urlencode({'query': q, 'page_size': min(limit, 40)})}")
    out = []
    for r in data.get("results", []):
        author = r.get("author") or {}
        out.append({
            "source": "blendkit", "id": r.get("assetBaseId") or r.get("id"), "name": r.get("displayName") or r.get("name"),
            "type": r.get("assetType"), "free": r.get("isFree"), "license": r.get("license"),
            "validated": r.get("verificationStatus") == "validated",
            "rating": r.get("ratingsAverage", {}).get("quality") if isinstance(r.get("ratingsAverage"), dict) else r.get("ratingsAverage"),
            "author": author.get("fullName") if isinstance(author, dict) else author,
            "files": [f.get("fileType") for f in r.get("files", [])],
            "thumbnail": r.get("thumbnailMiddleUrl"), "page": f"https://www.blendkit.com/asset-gallery-detail/{r.get('id')}/",
        })
    out.sort(key=lambda x: (not x["validated"],), reverse=False)
    return out[:limit]


def blendkit_fetch(asset_base_id: str, res: str, fmt: str | None) -> dict[str, Any]:
    key = os.environ.get("BLENDKIT_API_KEY")
    if not key:
        raise ForgeError("BlendKit download needs BLENDKIT_API_KEY (free: blendkit.com -> profile -> API key)")
    auth = {"Authorization": f"Bearer {key}"}
    data = http_json(f"{BK_API}/search/?{urllib.parse.urlencode({'query': f'asset_base_id:{asset_base_id}'})}", headers=auth)
    results = data.get("results") or []
    if not results:
        raise ForgeError(f"blendkit: no asset {asset_base_id}")
    r = results[0]
    files = {f.get("fileType"): f for f in r.get("files", [])}
    want = [f"resolution_{res.upper()}", "blend"] if res else ["blend"]
    f = next((files[k] for k in want if k in files), None)
    if not f or not f.get("downloadUrl"):
        raise ForgeError(f"blendkit: no downloadable file for {asset_base_id}; have {sorted(files)}")
    link = http_json(f"{f['downloadUrl']}?{urllib.parse.urlencode({'scene_uuid': str(uuid.uuid4())})}", headers=auth)
    url = link.get("filePath")
    if not url:
        raise ForgeError(f"blendkit: download refused ({link}); paid assets need a Full plan")
    folder = cache_root() / "blendkit" / f"{asset_base_id}_{f.get('fileType')}"
    name = Path(urllib.parse.urlparse(url).path).name or f"{slug(r.get('name', asset_base_id))}.blend"
    main = download(url, folder / name)
    if main.suffix.lower() == ".zip":
        files_out = safe_extract(main, folder)
        main = next((p for p in files_out if p.suffix == ".blend"), main)
    author = r.get("author") or {}
    credit = {"source": "blendkit", "id": asset_base_id, "name": r.get("displayName") or r.get("name"),
              "type": r.get("assetType"), "license": r.get("license"),
              "authors": author.get("fullName") if isinstance(author, dict) else author,
              "url": f"https://www.blendkit.com/asset-gallery-detail/{r.get('id')}/",
              "note": "BlendKit Royalty Free: use in any project, do not redistribute the asset file"}
    write_credit(folder, credit)
    return {"source": "blendkit", "id": asset_base_id, "type": r.get("assetType"), "folder": str(folder),
            "main": str(main), "credit": credit}


# --------------------------------------------------------------------------- #
# itch.io (your owned library: purchases, claimed bundles, Kenney packs)
# https://itch.io/docs/api/serverside + api.itch.io as used by the itch app
# --------------------------------------------------------------------------- #
ITCH_API = "https://api.itch.io"
ITCH_MODEL_EXT = {".glb": 0, ".gltf": 1, ".blend": 2, ".fbx": 3, ".obj": 4, ".dae": 5, ".stl": 6}
ITCH_LIBRARY_TTL = 24 * 3600
ITCH_FORMAT_DIR = re.compile(r"^(models?|glb|gltf|fbx|obj|dae|blend|stl)( ?format)?$", re.I)
ITCH_SKIP_UPLOAD = re.compile(r"\.(exe|msi|apk|dmg|app|x86_64|deb|rpm|appimage)$", re.I)


def _itch_auth() -> dict[str, str]:
    key = os.environ.get("ITCH_API_KEY")
    if not key:
        raise ForgeError("itch.io needs ITCH_API_KEY (itch.io -> Settings -> API keys -> Generate)")
    return {"Authorization": f"Bearer {key}"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _itch_library(refresh: bool = False) -> list[dict[str, Any]]:
    """Every owned key with its game, cached for a day (a big library is many pages)."""
    path = cache_root() / "itch" / "library.json"
    if not refresh and path.is_file() and time.time() - path.stat().st_mtime < ITCH_LIBRARY_TTL:
        return json.loads(path.read_text())
    auth, keys, page = _itch_auth(), [], 1
    while True:
        data = http_json(f"{ITCH_API}/profile/owned-keys?page={page}", headers=auth)
        batch = data.get("owned_keys") or []
        for k in batch:
            g = k.get("game") or {}
            user = g.get("user") or {}
            keys.append({"key_id": k.get("id"), "game_id": g.get("id") or k.get("game_id"),
                         "title": g.get("title"), "author": user.get("display_name") or user.get("username"),
                         "username": user.get("username"), "url": g.get("url"),
                         "classification": g.get("classification"), "text": g.get("short_text"),
                         "thumbnail": g.get("cover_url")})
        if len(batch) < int(data.get("per_page") or 50):
            break
        page += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(keys, ensure_ascii=False))
    log(f"itch: {len(keys)} owned items cached")
    return keys


def _itch_pack(game_id: str) -> dict[str, Any]:
    pack = next((k for k in _itch_library() if str(k["game_id"]) == str(game_id)), None)
    if not pack:
        pack = next((k for k in _itch_library(refresh=True) if str(k["game_id"]) == str(game_id)), None)
    if not pack:
        raise ForgeError(f"itch: game {game_id} is not in your library (buy or claim it first)")
    return pack


def _itch_license(pack: dict[str, Any]) -> str:
    return "CC0" if (pack.get("username") or "").lower() == "kenney" else "see pack page / bundled license file"


def _itch_index(folder: Path) -> list[dict[str, Any]]:
    """Model files of one extracted pack; one entry per model, best format wins."""
    best: dict[str, tuple[int, Path]] = {}
    for p in folder.rglob("*"):
        rank = ITCH_MODEL_EXT.get(p.suffix.lower())
        if rank is None or not p.is_file() or "__MACOSX" in p.parts:
            continue
        parents = [d for d in p.relative_to(folder).parent.parts if not ITCH_FORMAT_DIR.search(d)]
        k = "/".join([*parents, p.stem.lower()])
        if k not in best or rank < best[k][0]:
            best[k] = (rank, p)
    return [{"name": p.stem, "format": p.suffix.lower()[1:], "path": str(p.relative_to(folder))}
            for _, p in sorted(best.values(), key=lambda t: str(t[1]))]


def itch_search(query: str, kind: str, limit: int) -> list[dict[str, Any]]:
    """Owned packs whose title matches, plus single models inside packs already fetched."""
    root = cache_root() / "itch"
    hits: list[tuple[int, dict[str, Any]]] = []
    for pack in _itch_library():
        s = score(query, pack["title"], pack["author"], pack["text"])
        if s:
            downloaded = (root / str(pack["game_id"]) / "index.json").is_file()
            hits.append((s + 2, {"source": "itch", "kind": "pack", "id": str(pack["game_id"]),
                                 "name": pack["title"], "author": pack["author"],
                                 "license": _itch_license(pack), "downloaded": downloaded,
                                 "thumbnail": pack["thumbnail"], "page": pack["url"]}))
    for idx in root.glob("*/index.json"):
        meta = json.loads(idx.read_text())
        for m in meta["models"]:
            s = score(query, m["name"], m["path"])
            if s:
                hits.append((s, {"source": "itch", "kind": "model", "id": f"{meta['game_id']}:{m['path']}",
                                 "name": m["name"], "format": m["format"], "pack": meta["title"],
                                 "license": meta["license"], "page": meta["url"]}))
    hits.sort(key=lambda t: -t[0])
    return [h for _, h in hits[:limit]]


def _itch_download(upload: dict[str, Any], key_id: Any, dest: Path) -> Path:
    """api.itch.io answers with a redirect to the CDN; follow it without the API key."""
    name = Path(upload.get("filename") or "").name
    if not name or name in (".", ".."):
        name = f"upload-{upload['id']}"
    target = (dest / name).resolve()
    if not target.is_relative_to(dest.resolve()):
        raise ForgeError(f"itch: unsafe upload filename {upload.get('filename')!r}")
    if target.is_file() and target.stat().st_size > 0:
        return target
    url = f"{ITCH_API}/uploads/{upload['id']}/download?download_key_id={key_id}"
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(_request(url, headers=_itch_auth()), timeout=TIMEOUT) as r:
            location = json.load(r).get("url")
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307, 308):
            raise ForgeError(f"itch: HTTP {e.code} on upload {upload['id']}: "
                             f"{e.read().decode(errors='replace')[:300]}") from None
        location = e.headers.get("Location")
    if not location:
        raise ForgeError(f"itch: no download url for upload {upload['id']}")
    size = upload.get("size") or 0
    log(f"itch: downloading {target.name} ({size / 1e6:.0f} MB)")
    return download(location, target)


def _extract_tree(archive: Path, dest: Path, depth: int = 0) -> None:
    """Extract a zip and the zips inside it (Kenney bundles nest one pack per zip)."""
    for f in safe_extract(archive, dest):
        if f.suffix.lower() == ".zip" and depth < 2:
            _extract_tree(f, f.with_suffix(""), depth + 1)
            f.unlink()


def itch_fetch(ident: str, res: str, fmt: str | None) -> dict[str, Any]:
    """`<game_id>` downloads the pack (asks to pick when it has several uploads),
    `<game_id>/<upload_id>` downloads one upload, `<game_id>:<path>` returns one model
    from a pack already downloaded."""
    root = cache_root() / "itch"
    if ":" in ident:
        game_id, rel = ident.split(":", 1)
        folder = root / game_id
        main = (folder / rel).resolve()
        if not main.is_relative_to(folder.resolve()) or not main.is_file():
            raise ForgeError(f"itch: {rel} not found in pack {game_id}; fetch the pack first")
        credit = json.loads((folder / "credit.json").read_text())
        return {"source": "itch", "id": ident, "type": "models", "folder": str(main.parent),
                "main": str(main), "credit": credit}

    game_id, _, upload_id = ident.partition("/")
    pack = _itch_pack(game_id)
    data = http_json(f"{ITCH_API}/games/{game_id}/uploads?download_key_id={pack['key_id']}",
                     headers=_itch_auth())
    uploads = [u for u in data.get("uploads") or []
               if not ITCH_SKIP_UPLOAD.search(u.get("filename") or "")]
    if upload_id:
        uploads = [u for u in uploads if str(u.get("id")) == upload_id]
    elif fmt:
        uploads = [u for u in uploads if fmt.lower() in (u.get("filename") or "").lower()]
    if not uploads:
        raise ForgeError(f"itch: no asset uploads for {ident}")
    if len(uploads) > 1:
        listing = [{"id": f"{game_id}/{u['id']}", "file": u.get("filename"),
                    "mb": round((u.get("size") or 0) / 1e6, 1)} for u in uploads]
        raise ForgeError("itch: pack has several uploads, fetch one by id: "
                         + json.dumps(listing, ensure_ascii=False))

    folder = root / str(game_id)
    up = uploads[0]
    archive = _itch_download(up, pack["key_id"], folder / "_downloads")
    if archive.suffix.lower() == ".zip":
        _extract_tree(archive, folder / slug(archive.stem))
    else:
        shutil.copy2(archive, folder / archive.name)
    models = _itch_index(folder)
    licenses = [str(p.relative_to(folder)) for p in folder.rglob("*")
                if p.is_file() and re.match(r"licen[cs]e", p.name, re.I) and "_downloads" not in p.parts]
    credit = {"source": "itch", "id": str(game_id), "name": pack["title"], "license": _itch_license(pack),
              "authors": pack["author"], "url": pack["url"], "license_files": licenses[:5],
              "note": "bought or claimed on itch.io: use in your projects, do not redistribute the pack"}
    write_credit(folder, credit)
    (folder / "index.json").write_text(json.dumps(
        {"game_id": str(game_id), "title": pack["title"], "url": pack["url"],
         "license": credit["license"], "models": models}, ensure_ascii=False))
    return {"source": "itch", "id": str(game_id), "type": "pack", "folder": str(folder),
            "archive": str(archive), "models": len(models),
            "sample": [m["path"] for m in models[:15]], "credit": credit,
            "next": f"forge.py search itch '<word>' finds single models; fetch itch {game_id}:<path>"}


# --------------------------------------------------------------------------- #
# Minimal Gradio queue client for Hugging Face Spaces (ZeroGPU, free)
# --------------------------------------------------------------------------- #
class Space:
    """Talks the Gradio 4/5 queue protocol with one session, so stateful apps work."""

    def __init__(self, space_id: str) -> None:
        self.space_id = space_id
        self.headers = {}
        if tok := os.environ.get("HF_TOKEN"):
            self.headers["Authorization"] = f"Bearer {tok}"
        meta = http_json(f"https://huggingface.co/api/spaces/{space_id}", headers=self.headers)
        stage = (meta.get("runtime") or {}).get("stage")
        if stage != "RUNNING":
            raise ForgeError(f"space {space_id} is {stage}, not RUNNING")
        host = meta.get("host") or f"https://{space_id.replace('/', '-').replace('.', '-').lower()}.hf.space"
        self.base = host.rstrip("/")
        cfg = http_json(f"{self.base}/config", headers=self.headers)
        self.prefix = cfg.get("api_prefix", "/gradio_api").rstrip("/")
        self.fn_index = {d["api_name"]: d.get("id", i)
                         for i, d in enumerate(cfg.get("dependencies", [])) if d.get("api_name")}
        # /info hides gr.State inputs, but the queue wants one slot per input component.
        comp_type = {c["id"]: c.get("type") for c in cfg.get("components", [])}
        self.input_is_state = {d["api_name"]: [comp_type.get(i) == "state" for i in d.get("inputs", [])]
                               for d in cfg.get("dependencies", []) if d.get("api_name")}
        info = http_json(f"{self.base}{self.prefix}/info", headers=self.headers)
        self.params = {name.lstrip("/"): ep["parameters"] for name, ep in info.get("named_endpoints", {}).items()}
        self.session = uuid.uuid4().hex[:11]

    def upload(self, path: Path) -> dict[str, Any]:
        boundary = uuid.uuid4().hex
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{path.name}\"\r\n"
                f"Content-Type: {mime}\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        req = _request(f"{self.base}{self.prefix}/upload", data=body,
                       headers={**self.headers, "Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            server_path = json.load(r)[0]
        return {"path": server_path, "orig_name": path.name, "mime_type": mime,
                "meta": {"_type": "gradio.FileData"}}

    def call(self, api_name: str, **kwargs: Any) -> list[Any]:
        api_name = api_name.lstrip("/")
        if api_name not in self.fn_index:
            raise ForgeError(f"{self.space_id}: no endpoint /{api_name}; have {sorted(self.fn_index)}")
        named = []
        for p in self.params.get(api_name, []):
            name = p.get("parameter_name")
            if name in kwargs:
                named.append(kwargs.pop(name))
            elif p.get("parameter_has_default"):
                named.append(p.get("parameter_default"))
            else:
                named.append(None)
        if kwargs:
            raise ForgeError(f"/{api_name}: unknown params {sorted(kwargs)}")
        values = iter(named)
        slots = self.input_is_state.get(api_name) or [False] * len(named)
        data = [None if is_state else next(values, None) for is_state in slots]
        joined = http_json(f"{self.base}{self.prefix}/queue/join", headers=self.headers, payload={
            "data": data, "fn_index": self.fn_index[api_name], "session_hash": self.session,
            "event_data": None, "trigger_id": None})
        event_id = joined.get("event_id")
        url = f"{self.base}{self.prefix}/queue/data?session_hash={self.session}"
        last = 0.0
        with urllib.request.urlopen(_request(url, headers=self.headers), timeout=900) as r:
            for raw in r:
                line = raw.decode(errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                msg = json.loads(line[5:])
                kind = msg.get("msg")
                if msg.get("event_id") not in (None, event_id):
                    continue
                if kind == "estimation" and time.time() - last > 10:
                    last = time.time()
                    log(f"{self.space_id} queue rank {msg.get('rank')} eta {msg.get('rank_eta')}")
                elif kind == "process_starts":
                    log(f"{self.space_id} /{api_name} running")
                elif kind == "process_completed":
                    out = msg.get("output") or {}
                    if not msg.get("success", False):
                        err = out.get("error") or msg.get("title") or "unknown error"
                        if "quota" in str(err).lower():
                            err += " | set HF_TOKEN (free account) for more ZeroGPU quota, or wait"
                        raise ForgeError(f"{self.space_id} /{api_name} failed: {err}")
                    return out.get("data", [])
                elif kind in ("unexpected_error", "close_stream"):
                    raise ForgeError(f"{self.space_id} /{api_name}: {msg.get('message', kind)}")
        raise ForgeError(f"{self.space_id} /{api_name}: stream ended without result")

    def save(self, value: Any, dest_dir: Path, stem: str) -> Path:
        """Download a Gradio file output (dict/url/path) into dest_dir."""
        if isinstance(value, dict):
            url = value.get("url") or f"{self.base}{self.prefix}/file={value.get('path')}"
            name = value.get("orig_name") or Path(value.get("path") or "out").name
        else:
            url = value if str(value).startswith("http") else f"{self.base}{self.prefix}/file={value}"
            name = Path(str(value)).name
        ext = Path(name).suffix or ".bin"
        return download(url, dest_dir / f"{stem}{ext}", headers=self.headers)


T2I_SPACE = "black-forest-labs/FLUX.1-schnell"
I23D_BACKENDS = ("microsoft/TRELLIS.2", "trellis-community/TRELLIS")
OBJECT_PROMPT = ("{p}. Single isolated object, full view, centered, three-quarter view, "
                 "plain pure white background, soft even studio lighting, no shadow on ground, "
                 "clean 3D render, no text")


def text_to_image(prompt: str, out_dir: Path, seed: int | None) -> Path:
    sp = Space(T2I_SPACE)
    kw: dict[str, Any] = {"prompt": OBJECT_PROMPT.format(p=prompt.rstrip(". "))}
    if seed is not None:
        kw.update(seed=seed, randomize_seed=False)
    res = sp.call("infer", **kw)
    return sp.save(res[0], out_dir, "reference")


def _is_glb(v: Any) -> bool:
    s = json.dumps(v) if isinstance(v, dict) else str(v)
    return ".glb" in s.lower()


def image_to_3d(image: Path, out_dir: Path, seed: int, backend: str | None) -> tuple[Path, str]:
    errors = []
    for space_id in ([backend] if backend else I23D_BACKENDS):
        try:
            sp = Space(space_id)
            if "start_session" in sp.fn_index:
                sp.call("start_session")
            img = sp.upload(image)
            if "preprocess_image" in sp.fn_index:
                key = sp.params["preprocess_image"][0]["parameter_name"]
                img = sp.call("preprocess_image", **{key: img})[0]
            if "generate_glb" in sp.fn_index:                      # TRELLIS.2
                # 512 keeps the requested GPU time inside the free ZeroGPU limit
                outs = sp.call("generate_glb", image=img, seed=seed, resolution="512")
            elif "generate_and_extract_glb" in sp.fn_index:        # TRELLIS v1
                outs = sp.call("generate_and_extract_glb", image=img, seed=seed)
            else:
                raise ForgeError(f"{space_id}: unknown API {sorted(sp.fn_index)}")
            glb = next((o for o in outs if _is_glb(o)), None)
            if glb is None:
                raise ForgeError(f"{space_id}: no .glb in outputs {outs!r:.300}")
            return sp.save(glb, out_dir, "model"), space_id
        except ForgeError as e:
            log(str(e))
            errors.append(str(e))
    raise ForgeError("all image-to-3D backends failed: " + " || ".join(errors))


def generate(mode: str, value: str, seed: int, backend: str | None) -> dict[str, Any]:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    label = slug(value if mode == "text" else Path(value).stem)
    folder = cache_root() / "generated" / f"{stamp}_{label}"
    folder.mkdir(parents=True, exist_ok=True)
    if mode == "text":
        log(f"text -> image via {T2I_SPACE}")
        image = text_to_image(value, folder, seed)
    else:
        src = Path(value).expanduser()
        if not src.is_file():
            raise ForgeError(f"image not found: {src}")
        image = folder / f"reference{src.suffix.lower()}"
        shutil.copyfile(src, image)
    log("image -> 3D")
    glb, used = image_to_3d(image, folder, seed, backend)
    credit = {"source": "generated", "id": folder.name, "prompt": value if mode == "text" else None,
              "image_model": T2I_SPACE if mode == "text" else "user image",
              "mesh_model": used, "seed": seed,
              "license": "AI-generated: FLUX.1-schnell (Apache-2.0) + TRELLIS (MIT); check the Space terms"}
    write_credit(folder, credit)
    return {"source": "generated", "type": "models", "folder": str(folder), "reference": str(image),
            "main": str(glb), "backend": used, "credit": credit}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
SEARCH = {"polyhaven": polyhaven_search, "ambientcg": ambientcg_search,
          "sketchfab": sketchfab_search, "polypizza": polypizza_search, "blendkit": blendkit_search,
          "itch": itch_search, "horrd": horrd_search}
FETCH = {"polyhaven": polyhaven_fetch, "ambientcg": ambientcg_fetch,
         "sketchfab": sketchfab_fetch, "polypizza": polypizza_fetch, "blendkit": blendkit_fetch,
         "itch": itch_fetch, "horrd": horrd_fetch}


def credits() -> dict[str, Any]:
    root = cache_root()
    items = [json.loads(p.read_text()) for p in sorted(root.glob("*/*/credit.json"))]
    return {"cache": str(root), "count": len(items), "credits": items}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="forge.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search", help="search a source")
    s.add_argument("source", choices=sorted(SEARCH) + ["all"])
    s.add_argument("query")
    s.add_argument("--type", default="models", help="models | hdris | textures/materials")
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--license", help="sketchfab license filter, e.g. cc0, by")

    f = sub.add_parser("fetch", help="download an asset into the cache")
    f.add_argument("source", choices=sorted(FETCH))
    f.add_argument("id")
    f.add_argument("--res", default="1k", help="1k | 2k | 4k (Poly Haven / ambientCG)")
    f.add_argument("--format", help="gltf | blend | fbx (Poly Haven models); jpg | png textures; "
                   "itch: substring of the upload filename")

    g = sub.add_parser("generate", help="AI-generate a GLB for free on Hugging Face ZeroGPU")
    g.add_argument("mode", choices=["text", "image"])
    g.add_argument("value", help="prompt text, or path to a reference image")
    g.add_argument("--seed", type=int, default=42)
    g.add_argument("--backend", choices=I23D_BACKENDS, help="force one image-to-3D Space")

    sub.add_parser("credits", help="list license/attribution of everything in the cache")
    sub.add_parser("doctor", help="show which keys are configured (never prints their values)")

    a = ap.parse_args(argv)
    load_env_file()
    if a.cmd == "doctor":
        keys = ("HF_TOKEN", "SKETCHFAB_API_TOKEN", "POLY_PIZZA_API_KEY", "BLENDKIT_API_KEY", "ITCH_API_KEY")
        print(json.dumps({"config_file": str(config_file()), "config_exists": config_file().is_file(),
                          "cache": str(cache_root()),
                          "keys": {k: bool(os.environ.get(k)) for k in keys}}, indent=2))
        return 0
    try:
        if a.cmd == "search":
            if a.source == "all":
                out: dict[str, Any] = {}
                for name in ("polyhaven", "ambientcg", "blendkit", "sketchfab", "polypizza", "itch"):
                    try:
                        if name == "sketchfab":
                            out[name] = sketchfab_search(a.query, a.type, a.limit, a.license)
                        else:
                            out[name] = SEARCH[name](a.query, a.type, a.limit)
                    except ForgeError as e:
                        out[name] = {"error": str(e)}
                result: Any = out
            elif a.source == "sketchfab":
                result = sketchfab_search(a.query, a.type, a.limit, a.license)
            else:
                result = SEARCH[a.source](a.query, a.type, a.limit)
        elif a.cmd == "fetch":
            result = FETCH[a.source](a.id, a.res, a.format)
        elif a.cmd == "generate":
            result = generate(a.mode, a.value, a.seed, a.backend)
        else:
            result = credits()
    except ForgeError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
