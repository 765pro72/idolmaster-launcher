"""Index and convert local SCSP wardrobe data with GakuActors 1.1.0.

Inputs are a supplied CatalogV1 and plain UnityFS model bundles. No game
executable, credentials, network service, raw game cache writes or Blender
are needed. Existing cards are preserved; each published model must first
pass the converter's real independent outfit test.
"""
import argparse
from collections import defaultdict
from contextlib import contextmanager
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

from actors_import import BODY, CONVERTER_SHA, atomic_json, digest, inspect, load, one, register

TOOLS = {
    "source_job.py": "79a1a8c80b6d9e047b0de33af4f0ec707e85ca19fc0cb140f73a80913cdbc69e",
    "source_skin.py": "92f6226c6408be55fc265c81a38e7b0a8d54733dca850daefe93ea47a2f9edcc",
    "source_face.py": "80caa77f4414f3f2565e9730e47ada0d8bc8664d7fff833ca65d81bc713bf936",
    "scsp_materials.py": "746e65baec912a07690d6528bbf7131d7227b09b143b4a18a6916206a2d834f4",
}
REFERENCE_SHA = "37a23a4878d80f55ad6b8886438a8a7712939ce9c4e7c7f96279c6dc46d34e1e"
FORMAT = 1


def contained(root, name):
    child = (root / name).resolve()
    if not child.is_relative_to(root):
        raise ValueError(f"Path outside data directory: {name}")
    return child


def check_tools(desktop):
    tools = desktop / "Import" / "tools" / "ExternalModel"
    files = {tools / k: v for k, v in TOOLS.items()}
    files[desktop / "GakuActors.Convert.exe"] = CONVERTER_SHA
    files[desktop / "ExternalReference.json"] = REFERENCE_SHA
    fit = desktop / "ModelPreview" / "GakuActors.Fit.exe"
    if fit.exists():
        files[fit] = CONVERTER_SHA
    for path, expected in files.items():
        if not path.resolve().is_relative_to(desktop) or digest(path) != expected:
            raise ValueError(f"Unexpected file in GakuActors distribution: {path.name}")
    return tools


def inventory(roots):
    files = {}
    for root in roots:
        for folder in root.iterdir():
            if not re.fullmatch("[A-Z2-7]{2}", folder.name) or folder.is_symlink() or not folder.is_dir():
                continue
            if not folder.resolve().is_relative_to(root):
                continue
            with os.scandir(folder) as entries:
                for item in entries:
                    if (item.name.startswith(folder.name) and re.fullmatch("[A-Z2-7]{26}", item.name)
                            and item.is_file(follow_symlinks=False)):
                        files.setdefault(item.name, str(root))
    return files


def plan(catalog, files, native=None, names=None):
    # The live cache supplies geometry and dependency names. CatalogV1 only
    # adds friendly labels, set relationships and original accessory choices.
    native = native or {}
    names = names or {}
    ui = load(catalog / "catalog_ui.json") if catalog else {
        "characters": [], "costumeSets": [], "hairstyles": [], "accessories": [], "costumes": []}
    locations = load(catalog / "module_shard_index.json") if catalog else {}
    mapping = load(catalog / "bundles_map.json") if catalog else {}
    shard = lru_cache(maxsize=128)(load)

    @lru_cache(maxsize=None)
    def inputs(module):
        fresh = native.get(module)
        if module in locations:
            spec = shard(contained(catalog, locations[module]))[module]
            parts = [spec["prefabBundle"], *spec["deps"]]
            missing = tuple(k for k in parts if mapping.get(k) not in files)
            if (fresh is None or fresh["missing"] or
                    (not missing and fresh["prefab"] == mapping.get(parts[0]))):
                return tuple(mapping[k] for k in parts if mapping.get(k) in files), missing
        if not fresh:
            return (), (module,)
        missing = tuple(fresh["missing"]) + tuple(a for a in fresh["bundles"] if a not in files)
        return tuple(a for a in fresh["bundles"] if a in files), missing

    characters = {v["id"]: v for v in ui["characters"]}
    sets = {v["costumeId"]: v for v in ui["costumeSets"]}
    hairs = {v["id"]: v for v in ui["hairstyles"]}
    accessories = {v["id"]: v for v in ui["accessories"]}
    groups = defaultdict(list)
    for v in ui["costumes"]:
        code = v["dressModule"]
        if not re.fullmatch(r"m_dress_[A-Za-z0-9_]{1,64}", code):
            raise ValueError("Invalid wardrobe module")
        groups[code].append(v)

    # Unknown native names have no verified owner. Use the first available
    # head as a neutral preview, keeping the code as the label. No costume ID
    # or character attribution is invented for these rows.
    native_heads = {}
    for module in sorted(native):
        match = re.fullmatch(r"m_head_([0-9]{2})", module)
        if match and not inputs(module)[1]:
            identifier = int(match.group(1))
            native_heads[identifier] = module
    native_hair = {}
    for module in sorted(native):
        match = re.fullmatch(r"m_hair_([0-9]{2})_[a-z0-9_]+", module)
        # A hair ending in _4dddd belongs to that precise costume. A
        # partially downloaded catalog must not turn it into a default.
        if (match and not re.search(r"_4[0-9]{4}$", module)
                and not inputs(module)[1] and int(match.group(1)) in native_heads):
            native_hair.setdefault(int(match.group(1)), module)

    def choose(row):
        char = characters[row["charaId"]]
        head = char["headModule"]
        preset = sets.get(row["id"], {})
        hair = hairs.get(preset.get("hairstyleId"), {})
        fallback = False
        if not hair or inputs(hair["hairModule"])[1]:
            hair = next((h for h in ui["hairstyles"] if h["charaId"] == char["id"]
                         and not re.search(r"_4[0-9]{4}$", h["hairModule"])
                         and not inputs(h["hairModule"])[1]), {})
            fallback = True
        style = hair.get("hairModule", "")
        optional = list(hair.get("hairAcceModules", []))
        optional.extend(accessories[k]["acceModule"] for k in preset.get("accessoryIds", []) if k in accessories)
        omitted = [x for x in optional if inputs(x)[1]]
        modules = [head, style, row["dressModule"]]
        extras = sorted(set(optional) - set(omitted))
        missing = sorted(set(k for m in modules for k in inputs(m)[1]))
        if fallback:
            omitted.append("default-hair")
        return dict(performer=char["nameZh"], character=char["id"], modules=modules,
                    extras=extras, omitted=omitted, missing=missing, costumeId=row["id"],
                    costume=row.get("shortName") or row["dressModule"])

    for code, variants in groups.items():
        # Prefer an intact native preset, keeping aliases for shared bodies.
        candidates = [choose(v) for v in variants]
        row = min(candidates, key=lambda x: (len(x["missing"]), len(x["omitted"]), x["costumeId"]))
        row["module"] = code
        row["aliases"] = [dict(id=x["id"], character=x["charaId"],
                               name=characters[x["charaId"]]["nameZh"], title=x.get("shortName", ""),
                               live=bool(x.get("isWearableLive")), switches=x.get("switchIds", []))
                          for x in variants]
        components = {m: sorted(set(inputs(m)[0])) for m in row["modules"] + row["extras"]}
        row["key"] = sha256(json.dumps([FORMAT, components], sort_keys=True).encode()).hexdigest()[:16]
        row["status"] = "missing" if row["missing"] else "available"
        yield row, {k: [(a, files[a]) for a in v] for k, v in components.items()}

    # Discover only exact wardrobe/performer pairs when CatalogV1 has no
    # preset yet. A shared fabric or similar series name is not an identity.
    add_ons = defaultdict(list)
    matching_owners = defaultdict(set)
    hair_sets = defaultdict(list)
    for name in sorted(native):
        part = re.fullmatch(r"m_acce_[01234789]([0-9]{4})_([a-z0-9]+)_(00|all|[lr]1)_([0-9]{2})", name)
        if part:
            add_ons[part[1], part[2], int(part[4])].append(name)
            if part[3] == "00" and not inputs(name)[1]:
                matching_owners[part[1], part[2]].add(int(part[4]))
        hair = re.fullmatch(r"m_hair_([0-9]{2})_[0-9]{3}_4([0-9]{4})", name)
        if hair:
            hair_sets[int(hair[1]), hair[2]].append(name)

    def exact_hair(owner, number):
        options = hair_sets.get((owner, number), ())
        if len(options) == 1 and not inputs(options[0])[1]:
            return options[0]
        return None

    for code in sorted(native.keys() - groups.keys()):
        match = re.fullmatch(r"m_dress_([0-9]{4,6})_([a-z0-9_]{1,50})", code)
        if not match:
            continue
        prefix = re.match(r"^([0-9]{2})[a-z]", match[2])
        hint = int(prefix[1]) if prefix else None
        # An outfit can arrive with its own hair before the default style
        # is downloaded. It can be worn with that exact head and outfit,
        # but it must never become another outfit's fallback.
        exact = exact_hair(hint, match[1]) if match[2].endswith("_00") else None
        own_head = hint in native_heads and (hint in native_hair or exact is not None)
        fallback = min(native_hair.keys() & names.keys() or native_hair, default=None)
        known = own_head and hint in names
        host = hint if known else fallback
        style_owner = host if known else None
        # The name list covers the main cast, not every guest prefab. An
        # exact dress number, series and wearer suffix can identify a guest
        # set. Shared costumes keep their neutral model designation.
        if not known and match[2].endswith("_00") and not match[2].startswith("91pm"):
            owners = matching_owners[match[1], match[2][:-3]]
            equipped = owners & native_hair.keys()
            if hint is None and equipped:
                host = style_owner = fallback if fallback in equipped else min(equipped)
            elif hint in owners and hint not in names:
                if own_head:
                    host = style_owner = hint
                elif f"m_head_{hint:02}" not in native:
                    # A hair-only guest is a fitting on the preview model.
                    # Never mix a member of the main cast during a partial
                    # update, or label this fitting as a complete guest.
                    guest_hair = f"m_hair_{hint:02}_001_00000"
                    if exact or (guest_hair in native and not inputs(guest_hair)[1]):
                        style_owner = hint
        if host is None:
            continue
        # Do not claim that a common or unidentified dress belongs to the
        # character currently modelling it. Keep track of temporary fallbacks.
        model_only = not known
        style = native_hair.get(host) or exact
        extras, omitted = [], []
        if style_owner is not None and match[2].endswith("_00"):
            if style_owner != host:
                style = f"m_hair_{style_owner:02}_001_00000"
            options = hair_sets[style_owner, match[1]]
            if len(options) == 1:
                if not inputs(options[0])[1]:
                    style = options[0]
                else:
                    omitted.append(options[0])
            for item in add_ons[match[1], match[2][:-3], style_owner]:
                (omitted if inputs(item)[1] else extras).append(item)
        tokens = [native_heads[host], style, code]
        label = code.removeprefix("m_dress_").upper()
        missing = list(inputs(code)[1])
        components = {m: sorted(set(inputs(m)[0])) for m in tokens + extras}
        version = sha256(json.dumps([FORMAT, components], sort_keys=True).encode()).hexdigest()[:16]
        row = dict(module=code, performer=names.get(host, f"SCSP {host:02}"), character=host, modules=tokens,
                   costumeId=0, costume=label, key=version, missing=missing, extras=extras, omitted=omitted,
                   aliases=[], unlisted=True, modelOnly=model_only,
                   status="missing" if missing else "available")
        if model_only and style_owner is not None:
            row["styleOwner"] = style_owner
        # Complete producer NPCs include their own face and a taller rest
        # skeleton. Keep them visible in the audit, never join them to an
        # idol head or publish an apparently successful double-headed card.
        if match[2].startswith("91pm"):
            row.update(status="incompatible", performer="SCSP", character=91,
                       reason="制作人整身模型，使用独立骨架")
        yield row, {k: [(a, files[a]) for a in v] for k, v in components.items()}


def plain_bundle(blob):
    if blob.startswith(b"\xba\x01\x00\x00UnityFS\0"):
        blob = blob[4:]
    if not blob.startswith(b"UnityFS\0"):
        raise ValueError("Only plain UnityFS model bundles are supported")
    return blob


@lru_cache(maxsize=96)
def read_asset(addr, folder):
    if not re.fullmatch("[A-Z2-7]{26}", addr):
        raise ValueError("Unexpected bundle identifier")
    file = contained(Path(folder), Path(addr[:2]) / addr)
    if not 0 < file.stat().st_size < 256 * 1024**2:
        raise ValueError("Unexpected bundle size")
    return plain_bundle(file.read_bytes())


def stage(source, items):
    for addr, folder in items:
        target = source / addr
        if not target.exists():
            target.write_bytes(read_asset(addr, folder))


def eye_rgba(planes):
    """Recombine the two original eye planes for non-GPU outfit attachment."""
    import numpy as np

    _, width, height, base = planes[5]
    _, w, h, high = planes[6]
    if (w, h) != (width, height):
        raise ValueError("Mismatched eye control texture sizes")

    def layer(data):
        value = np.frombuffer(data, dtype="uint8").reshape(height, width, 4).astype("float32") / 255
        color = value[:, :, :3]
        linear = np.where(color <= .04045, color / 12.92, ((color + .055) / 1.055) ** 2.4)
        return linear, value[:, :, 3:]

    color, _ = layer(base)
    shine, opacity = layer(high)
    color += (shine - color) * opacity
    srgb = np.where(color <= .0031308, color * 12.92, 1.055 * color.clip(0, 1) ** (1 / 2.4) - .055)
    rgba = np.frombuffer(base, dtype="uint8").copy().reshape(height, width, 4)
    rgba[:, :, :3] = np.rint(srgb.clip(0, 1) * 255).astype("uint8")
    return width, height, rgba.tobytes()


@lru_cache(maxsize=32)
def eye_image(head_files):
    import UnityPy
    import scsp_materials
    from PIL import Image
    import io

    env = UnityPy.load(*(read_asset(a, path) for a, path in head_files), path="")
    for obj in env.objects:
        if obj.type.name != "Material":
            continue
        props = obj.read().m_SavedProperties
        slots = {k: v.m_Texture for k, v in props.m_TexEnvs if v.m_Texture.path_id}
        if "_IrisTex" not in slots:
            continue
        planes = scsp_materials.eye_planes(slots, props)
        if planes:
            width, height, rgba = eye_rgba(planes)
            image = Image.frombytes("RGBA", (width, height), rgba).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            buf = io.BytesIO()
            image.save(buf, format="PNG")
            return buf.getvalue()
    raise ValueError("Missing matching eye material")


def _face_outline(name, joints):
    # This outline is authored in the same coordinates as the animated
    # mouth. Only Head exists on the clothing reference. Its local axes
    # alone rotate an already positioned outline to the side of the face.
    return name.casefold() == "faceline" and {"Head", "CHIN", "NOSE"} <= joints


def export_aligned(job, out, *, renderers=None):
    """Apply the local renderer's basis and retain real, unweighted arm parents."""
    import UnityPy
    import source_job
    import numpy as np
    from actors_rig import anchors, local_to_rig, renderer_matrix
    from scsp_materials import renderer_name

    env = UnityPy.load(*(p.read_bytes() for p in sorted((job / "source").iterdir())), path="")
    if renderers is not None:
        env = renderers(env)
    reference = anchors(env)
    if not reference:
        raise ValueError("Cannot locate the original body reference")
    local = {}
    for obj in env.objects:
        if obj.type.name != "SkinnedMeshRenderer":
            continue
        skin = obj.read()
        raw = skin.m_Mesh.read().m_Name.split("(")[0]
        if not skin.m_Materials or not raw:
            continue
        names = {b.read().m_GameObject.read().m_Name for b in skin.m_Bones if b.path_id}
        if names & reference.keys() or not any(n.lower().startswith("acce") for n in names):
            continue
        matrix = renderer_matrix(skin)
        if matrix is not None:
            label = renderer_name(raw, [m.read() for m in skin.m_Materials])
            local[(label, frozenset(names))] = matrix
    adjustments = []

    class RigWriter(source_job.Writer):
        def part(self, name, part, base, textures, shapes):
            names = {n for n, _, _ in part["b"]}
            parents = {parent for _, parent, _ in part["b"]}
            matrix = None
            if not _face_outline(name, names):
                matrix = local_to_rig(part["b"], reference, part["i"], part["w"])
                if matrix is None:
                    matrix = local.get((name, frozenset(names)))
            if matrix is not None:
                if np.linalg.det(matrix[:3, :3]) < 0:
                    part["f"] = [np.asarray(tri).reshape(-1, 3)[:, ::-1] for tri in part["f"]]
                base = base @ matrix
                shapes = {k: delta @ matrix[:3, :3].T for k, delta in shapes.items()}
                adjustments.append(name)
            # Preserve the same parent transform even when an outfit uses
            # only twist weights. The recovered cluster has no vertex weights.
            for k in ("LeftArm", "RightArm"):
                if k in parents and k not in names and k + "1_rot" in names and k in reference:
                    part["b"].append((k, reference[k][1], np.asarray(reference[k][2]) @ base))
            # Dormant clusters sometimes carry an exporter-local origin. The
            # target binder can see them even if their vertex weight is zero.
            mass = np.bincount(np.asarray(part["i"]).ravel().astype(int),
                               weights=np.asarray(part["w"]).ravel(), minlength=len(part["b"]))
            for i, (k, parent, _) in enumerate(part["b"]):
                if mass[i] == 0 and k in reference:
                    part["b"][i] = (k, parent, np.asarray(reference[k][2]) @ base)
            # Per-prefab decorative bones may share a name with a sleeve.
            # Keep their weights, local parent chain and original bind matrices.
            if any(t.lower().startswith("acce_") for t in textures):
                remap = {k: "acce_local_" + k for k in names
                         if re.match(r"^(?:Ribbon|Bow|Hat)\w*_[LRC]_", k)}
                if remap:
                    part["b"] = [(remap.get(k, k), remap.get(parent, parent), bind)
                                 for k, parent, bind in part["b"]]
            return super().part(name, part, base, textures, shapes)

    draft = out / "aligned.fbx"
    with draft.open("x", encoding="utf8") as handle:
        writer = RigWriter(handle)
        source_job.unity_parts(job, writer, out, "SCSP")
        writer.finish()
    if load(out / "source-report.json") != json.loads(json.dumps(writer.stats)):
        raise ValueError("Unexpected geometry change while aligning the rest pose")
    os.replace(draft, out / "SCSP.fbx")
    return adjustments


def export_model(desktop, job, out, filename, align):
    import gc
    import source_job
    import traceback
    failure = None
    try:
        if align:
            import UnityPy
            from actors_rig import repair_unused
            env = UnityPy.Environment()
            for p in (job / "source").iterdir():
                env.load_file(p.read_bytes(), name=p.name)
            repair_unused(env, job / "source")
            del env
        source_job.convert(job, out, "SCSP")
        if align:
            changes = export_aligned(job, out)
        else:
            changes = []
        try:
            result = card_check(desktop, job, out / filename)
        except RuntimeError as exc:
            if align or not any(x in str(exc) for x in ("Unknown skeleton profile", "Invalid vertical bind order")):
                raise
            changes = export_aligned(job, out)
            result = card_check(desktop, job, out / filename)
            result["restoredArmParents"] = True
        result["alignedParts"] = changes
        return result
    except Exception as exc:
        # Clear UnityPy references before TemporaryDirectory removes the job.
        # Without this Windows may mask the original error as sharing error 32.
        failure = f"{type(exc).__name__} {exc}"
        traceback.clear_frames(exc.__traceback__)
    finally:
        gc.collect()
    raise ValueError(failure)


def card_check(desktop, folder, model):
    converter = desktop / "GakuActors.Convert.exe"
    lib = folder / "Check"
    lib.mkdir(exist_ok=True)
    shutil.copyfile(desktop / "ExternalReference.json", folder / "ExternalReference.json")
    entry = one(converter, lib, model)
    if not re.fullmatch(r"rig_[a-zA-Z0-9_-]{1,60}", entry["id"]):
        raise ValueError("Unexpected model ID")
    atomic_json(lib / (entry["id"] + ".json"), entry)
    info = inspect(desktop, lib).get(entry["id"], {})
    if not info.get("mask", 0) & BODY:
        raise ValueError("Independent outfit test rejected body bindings")
    return dict(face=bool(info.get("canFace")), hair=bool(info.get("canHair")), body=True,
                slots=info["mask"] & 15)


def initialize(desktop):
    sys.path.insert(0, str(check_tools(desktop)))
    import source_job
    if not Path(source_job.__file__).resolve().is_relative_to(desktop):
        raise ValueError("Unexpected source module")


@contextmanager
def _preview_renderers(row, extras):
    """Keep one animated face and the authored initial accessory state."""
    import source_job
    from actors_repair import active_state, selected_rigs, select_renderers
    from actors_stage import attach, oral_parts
    original, write = source_job.UnityPy, source_job.unity_parts
    modules = row["modules"] + extras

    class SelectedAssets:
        @staticmethod
        def load(*paths):
            env = selected_rigs(original.load(*paths, path=""), modules, {})
            env = active_state(env, modules, {})
            return select_renderers(env, modules, {"prefab"}, {})

        def __getattr__(self, attr):
            return getattr(original, attr)

    def collect(job, writer, out, game):
        class Parts:
            def __init__(self):
                self.items = []

            def part(self, *data):
                self.items.append(data)

        parts = Parts()
        write(job, parts, out, game)
        for label, part, matrix, textures, shapes in oral_parts(parts.items, {}):
            # Some facial jewellery is literally named "face". Keep the
            # geometry and texture but do not give it the head's role.
            if label.casefold() == "face":
                label, _ = attach(label, part, textures, shapes, {})
            writer.part(label, part, matrix, textures, shapes)

    try:
        source_job.UnityPy = SelectedAssets()
        source_job.unity_parts = collect
        yield
    finally:
        source_job.UnityPy = original
        source_job.unity_parts = write


def preview_key(desktop, row):
    """Keep legacy preview files immutable when replacing a damaged face."""
    key = row["key"]
    if not re.fullmatch(r"[0-9a-f]{16}", key):
        raise ValueError("Unexpected wardrobe recipe id")
    revised = sha256(("face-space-1:" + key).encode()).hexdigest()[:16]
    models = desktop / "ExternalModels"
    if any(m.startswith("m_acce_7") for m in row["extras"]):
        return revised
    for suffix in ("", "_base"):
        if (models / ("wardrobe_" + revised + suffix) / "wardrobe-info.json").is_file():
            return revised
        info = models / ("wardrobe_" + key + suffix) / "wardrobe-info.json"
        if not info.is_file():
            continue
        stamp = load(info)
        if any(name.casefold() == "faceline" for name in stamp.get("alignedParts", ())):
            return revised
        # In older exports a second full set of mouth and eye channels
        # can be hidden by the source report's name-keyed mesh dictionary.
        count = stamp.get("card", {}).get("morphs", 0)
        report = info.with_name("source-report.json")
        if count and any(s.startswith("m_acce_9") for s in row["extras"]) and report.is_file():
            parts = load(report)
            recorded = sum(len(m.get("channels", ())) for m in parts.values())
            mouth = sum(len(parts.get(role, {}).get("channels", ()))
                        for role in ("face", "tongue", "mouthline", "teeth"))
            if mouth and count - recorded >= mouth:
                return revised
    return key


def preview_materials(materials, native, files):
    # Older catalogs sometimes omit the SwitchModel script. Only extend
    # the catalog graph when the local index covers its entire dependency
    # list. A partial download must not replace a complete older set.
    result = dict(materials)
    for key, existing in materials.items():
        entry = (native or {}).get(key)
        if not entry or entry.get("missing"):
            continue
        graph = entry["bundles"]
        if ({addr for addr, _ in existing} < set(graph)
                and all(addr in files for addr in graph)):
            result[key] = [(addr, files[addr]) for addr in graph]
    return result


def build(desktop, row, materials, attach):
    root = contained(desktop, "ExternalModels")
    path = contained(root, "wardrobe_" + row["key"] + ("" if attach else "_base"))
    model = path / "SCSP.fbx"
    extra = row["extras"] if attach else []
    if not path.exists():
        if shutil.disk_usage(root).free < 2 * 1024**3:
            raise OSError("Less than 2 GiB free")
        with tempfile.TemporaryDirectory(dir=root, prefix="ward-") as temp:
            job = Path(temp)
            (job / "source").mkdir()
            (job / "media").mkdir()
            head = row["modules"][0]
            (job / "media" / "eye_composite.png").write_bytes(eye_image(tuple(materials[head])))
            for key in row["modules"] + extra:
                stage(job / "source", materials[key])
            out = job / "converted"
            with _preview_renderers(row, extra):
                result = export_model(desktop, job, out, model.name, row.get("align", False))
            result.update(key=row["key"], module=row["module"], accessories=extra,
                          sha256=digest(out / model.name))
            atomic_json(out / "wardrobe-info.json", result)
            # Release UnityPy's cyclic PPtr graphs before Windows cleans up
            # the temporary bundle directory, including after a retry.
            import gc
            gc.collect()
            os.rename(out, path)
    info = load(path / "wardrobe-info.json")
    if info["key"] != row["key"] or info["sha256"] != digest(model) or not info["body"]:
        raise ValueError("Existing wardrobe model has changed")
    details = register(desktop / "GakuActors.Convert.exe", desktop / "External", model,
                       row["performer"], row["costume"])
    details.update(body=True, face=info["face"], hair=info["hair"], accessories=info["accessories"],
                   slots=info.get("slots", 0))
    if not info.get("card") or not info.get("fileStamp"):
        info["card"] = details
        info["fileStamp"] = [model.stat().st_size, model.stat().st_mtime_ns]
        atomic_json(path / "wardrobe-info.json", info)
    return details


def convert_one(desktop, row, materials):
    try:
        return build(desktop, row, materials, True)
    except Exception as exc:
        if not row["extras"] or isinstance(exc, OSError):
            raise
        result = build(desktop, row, materials, False)
        result["accessoryError"] = str(exc)[:250]
        return result


def refresh(desktop, rows, quick=False):
    # Previous conversions did not record their verified accessory masks.
    cache = desktop.parent / "ScspIndex" / "card-slots.json"
    slots = load(cache) if cache.is_file() else {}
    for row in rows:
        if row["status"] != "available":
            continue
        for suffix in ["", "_base"]:
            # Full checks also retry optional pieces that previously failed
            # to convert. Fast refresh can reuse an existing partial outfit.
            if suffix and not quick and row["extras"]:
                continue
            path = desktop / "ExternalModels" / ("wardrobe_" + row["key"] + suffix)
            if not (path / "wardrobe-info.json").is_file():
                continue
            stamp = load(path / "wardrobe-info.json")
            model = path / "SCSP.fbx"
            card = stamp.get("card", {})
            if not model.is_file() or not card.get("body") or not re.fullmatch(r"rig_[a-zA-Z0-9_-]+", card.get("id", "")):
                continue
            filename = desktop / "External" / (card["id"] + ".json")
            if not filename.is_file():
                continue
            info = load(filename)
            if (Path(info["source"]).resolve() != model or
                    not all(Path(info[attr]).is_file() for attr in ("portrait", "full"))):
                continue
            fingerprint = [model.stat().st_size, model.stat().st_mtime_ns]
            if not quick or stamp.get("fileStamp") != fingerprint:
                if stamp["sha256"] != digest(model):
                    row.update(status="error", error="Converted model changed. Original retained.")
                    break
                if stamp.get("fileStamp") != fingerprint:
                    stamp["fileStamp"] = fingerprint
                    atomic_json(path / "wardrobe-info.json", stamp)
            if suffix:
                row["omitted"] = sorted(set(row["omitted"] + row["extras"]))
            if "slots" not in card and card["id"] in slots:
                card["slots"] = int(slots[card["id"]]) & 15
            row.update(status="ready", card=card)
            break


def _equipped(row):
    # A previous *_base preview may not have converted its planned extras.
    return set(row.get("card", {}).get("accessories", row.get("extras", ()))) - set(row.get("omitted", ()))


def regressed(before, after):
    """Do not demote a complete look to default hair or torn accessory sets."""
    if after.get("status") == "incompatible":
        return False
    if after.get("status") != "ready":
        return True
    if set(after.get("omitted", ())) - set(before.get("omitted", ())):
        return True
    if not after.get("unlisted") or after.get("key") == before.get("key"):
        return False
    # During download an entire unlisted prefab may disappear. Here there
    # is no catalog entry left for plan() to put into the omitted list.
    if not before.get("modelOnly") and after.get("modelOnly"):
        return True
    if before.get("styleOwner") is not None and after.get("modelOnly"):
        if before["styleOwner"] != after.get("styleOwner"):
            return True
        if before["character"] == before["styleOwner"] and before["character"] != after["character"]:
            return True
    if (before.get("character") == after.get("character")
            or (before.get("styleOwner") is not None
                and before["styleOwner"] == after.get("styleOwner", after.get("character")))):
        hair = before.get("modules", [None, ""])[1]
        special = re.search(r"_4[0-9]{4}$", hair)
        if special and not after["modules"][1].endswith(special[0]):
            return True
        if _equipped(before) - _equipped(after):
            return True
    return False


def preserved_outfits(desktop, rows):
    """Keep an already verified build visible during a partial client update."""
    index = desktop / "local-wardrobe.json"
    if not index.is_file():
        return {}
    known = {r["module"]: r for r in rows}
    previous = {}
    for item in load(index).get("outfits", []):
        key, module = item.get("key", ""), item.get("module", "")
        if not re.fullmatch("[0-9a-f]{16}", key) or not re.fullmatch("m_dress_[a-z0-9_]{1,72}", module):
            continue
        current = known.get(module, {})
        if item.get("status") != "ready" or not regressed(item, current):
            continue
        candidate = dict(item, status="available")
        candidate.pop("card", None)
        refresh(desktop, [candidate], True)
        if candidate["status"] == "ready" and candidate["card"]["id"] == item["card"]["id"]:
            previous[module] = dict(candidate, retained=True)
    return previous


def report(desktop, rows, previous=None, publication=None):
    if previous:
        seen = {r["module"] for r in rows}
        rows = [(dict(previous[r["module"]], pending="incomplete" if r["status"] == "ready" else r["status"])
                 if r["module"] in previous and regressed(previous[r["module"]], r)
                 else r) for r in rows]
        rows.extend(dict(r, pending="missing") for k, r in previous.items() if k not in seen)
    ready = [r for r in rows if r["status"] == "ready"]
    summary = dict(models=len(rows), presets=sum(len(x["aliases"]) for x in rows),
                   ready=len(ready), covered=sum(len(x["aliases"]) for x in ready),
                   retained=sum(bool(x.get("retained")) for x in ready),
                   incompatible=sum(x["status"] == "incompatible" for x in rows),
                   missing=sum(x["status"] == "missing" for x in rows),
                   errors=sum(x["status"] == "error" for x in rows))
    dest = desktop / "local-wardrobe.json"
    payload = dict(version=FORMAT, **summary, outfits=rows)
    if publication is not None:
        publication["preview"] = payload
        return summary
    if not dest.is_file() or load(dest) != payload:
        atomic_json(dest, payload)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path)
    parser.add_argument("catalog", type=Path, help="CatalogV1 folder")
    parser.add_argument("cache", type=Path, nargs="+", help="Local model data roots, in priority order")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="Convert all available distinct bodies")
    group.add_argument("--only", nargs="+", help="Exact module names or numeric costume IDs")
    parser.add_argument("--workers", type=int, default=2, choices=range(1, 13))
    args = parser.parse_args()
    desktop = args.desktop.resolve(strict=True)
    check_tools(desktop)
    for name in ("External", "ExternalModels"):
        contained(desktop, name).mkdir(exist_ok=True)
    return run(desktop, args.catalog.resolve(strict=True), args.cache, args.all, args.only, args.workers)


def preview_inputs(desktop, row, materials, native, files, previous):
    """Use the actual graph, including dependencies absent from CatalogV1."""
    expanded = preview_materials(materials, native, files)
    source = {m: sorted({addr for addr, _ in bundles}) for m, bundles in expanded.items()}
    stamp = sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()[:16]
    key = preview_key(desktop, row)
    # Previously validated legacy paths can be retained when *both* the
    # converter recipe and the entire input graph still match.
    known = previous.get("previewGraph")
    if known and native is not None and any(
            m not in native or native[m].get("missing")
            or not all(a in files for a in native[m]["bundles"]) for m in materials):
        row.update(status="missing", missing=sorted(set(row["missing"]) | {"incomplete-preview-graph"}))
    if (expanded != materials or known) and not (known == stamp and previous.get("key") == key):
        key = sha256(("preview-graph-1:" + key + ":" + stamp).encode()).hexdigest()[:16]
    row.update(previewGraph=stamp, key=key)
    return expanded


def run(desktop, catalog, caches, convert_all, only, workers, native=None, quick=False, alignment=None,
        bindings=None, publication=None):
    files = inventory([p.resolve(strict=True) for p in caches])
    names = {}
    if (desktop / "local-scsp.json").is_file():
        for card in load(desktop / "local-scsp.json").get("cards", []):
            filename = desktop / "External" / (card["id"] + ".json")
            if filename.is_file():
                key = Path(load(filename)["source"]).stem
                if re.fullmatch("idol_[0-9]{2,4}", key):
                    names[int(key.split("_")[1])] = card["name"]
    plans = list(plan(catalog, files, native, names))
    if not plans:
        raise ValueError("Empty clothing catalog")
    rows = [x[0] for x in plans]
    def chains(module):
        return set((bindings or {}).get(module, {}).get("accents", []))

    manifest = desktop / "local-wardrobe.json"
    previous_rows = {r["module"]: r for r in load(manifest)["outfits"] if r.get("status") == "ready"} if manifest.is_file() else {}
    for row, materials in plans:
        cloth = chains(row["module"])
        if cloth and any(cloth.intersection(chains(a)) for a in row["extras"]):
            row["align"] = True
            row["key"] = sha256(("rig-5:" + row["key"]).encode()).hexdigest()[:16]
        elif (alignment or set()).intersection([row["module"]] + row["extras"]):
            row["align"] = True
            prefix = "rig-4:" if (alignment or set()).intersection(row["extras"]) else "rig-3:"
            row["key"] = sha256((prefix + row["key"]).encode()).hexdigest()[:16]
        if row["status"] == "available":
            complete = preview_inputs(desktop, row, materials, native, files, previous_rows.get(row["module"], {}))
            materials.update(complete)
    refresh(desktop, rows, quick)
    previous = preserved_outfits(desktop, rows)
    todo = []
    wanted = set(only or [])
    matched = set()
    for row, materials in plans:
        keys = {row["module"], *(str(a["id"]) for a in row["aliases"])}
        matched.update(keys & wanted)
        if row["status"] == "available" and (convert_all or wanted & keys):
            todo.append((row, materials))
    if wanted - matched:
        raise ValueError(f"Unknown outfits: {sorted(wanted - matched)}")
    print(report(desktop, rows, previous, publication), "scheduled", len(todo), flush=True)
    if todo:
        for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            os.environ[var] = "1"
        with ProcessPoolExecutor(max_workers=workers, initializer=initialize, initargs=(desktop,)) as pool:
            active = {pool.submit(convert_one, desktop, row, data): row for row, data in todo}
            for number, future in enumerate(as_completed(active), start=1):
                row = active[future]
                try:
                    card = future.result()
                    if set(row["extras"]) - set(card.get("accessories", [])):
                        row["omitted"] = sorted(set(row["omitted"] + row["extras"]))
                    row.update(status="ready", card=card)
                    print(number, row["module"], card["id"], flush=True)
                except Exception as exc:
                    row.update(status="error", error=str(exc)[:500])
                    print("ERROR", number, row["module"], row["error"], flush=True)
                if number % 40 == 0:
                    report(desktop, rows, previous, publication)
    summary = report(desktop, rows, previous, publication)
    print(summary, flush=True)
    failed = any(row["status"] != "ready" and
                 ({row["module"], *(str(a["id"]) for a in row["aliases"])} & wanted) for row in rows)
    return 1 if failed or summary["errors"] or summary["retained"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
