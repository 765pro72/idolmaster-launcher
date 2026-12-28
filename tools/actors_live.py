"""Create versioned SCSP performance cards from the user's local plain cache.

Uses the separately installed official GakuActors desktop conversion tools.
The task runs in a private directory and never writes to the game or the
source cache. The generated card is visible only after both checks pass.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import contextmanager, redirect_stdout
from functools import lru_cache
import gc
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

if __name__ in ("__main__", "__mp_main__"):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import actors_wardrobe as wardrobe
import actors_contour as contour
import actors_repair as repair
import actors_stage as stage
from actors_import import load, digest, atomic_json, inspect

KIT_SHA = "31c7229576e8f3126439231d91806c60d9dc54a3d744a94f6070d8548b66b481"
VERSION = "scsp-direct-1"
TOE_TIP_DRESS = "m_dress_0143_16stwt_00"
BOOT_DRESS = "m_dress_2645_09plr5_00"
REQUIRED = ("SCSP.fbx", "SCSP.scsp", "SCSP.live", "SCSP.hair", "passed.json", "rig.log", "dynamics.json")
CARD = re.compile(r"rig_[0-9a-f]{1,16}")
MODULE = re.compile(r"m_(?:head|hair|acce|dress)_[a-z0-9_]{1,80}")


class RejectedSource(ValueError):
    """A verifier rejected this conversion before the publication step."""

    def __init__(self, message, reason):
        super().__init__(message)
        self.reason = reason


def check_kit(desktop):
    wardrobe.check_tools(desktop)
    parts = []
    for path in (desktop / "Import").rglob("*"):
        if not path.resolve().is_relative_to(desktop):
            raise ValueError("Unexpected link inside Import")
        if path.is_file() and path.suffix.lower() != ".pyc":
            parts.append(path.relative_to(desktop).as_posix() + " " + digest(path))
    if sha256("\n".join(sorted(parts)).encode()).hexdigest() != KIT_SHA:
        raise ValueError("需要原版 GakuActors 1.1.0 便携版 Import 目录，请检查文件完整性")


def init_worker(desktop):
    check_kit(desktop)
    wardrobe.initialize(desktop)
    import import_job
    if import_job.KIT.resolve() != desktop / "Import":
        raise ValueError("Unexpected Import folder")


def strand_aliases(segments, recognize):
    """Classify only confirmed hair renderers with actual tangent streams."""
    aliases = {}
    used = {key.casefold() for key in segments}
    for name in sorted(segments, key=str.casefold):
        if recognize(name):
            continue
        lower = name.casefold()
        group = ("sideHair" if lower.startswith(("side", "frontside", "fronthair_side"))
                 else "frontHair" if lower.startswith("front") else "backHair")
        i = 801
        while (group + "_" + str(i)).casefold() in used:
            i += 1
        alias = group + "_" + str(i)
        used.add(alias.casefold())
        aliases[lower] = alias
    return aliases


def _hair_label(name):
    # Some staff costumes omit the variant in their noise texture name.
    return re.sub(r"^([0-9]+_hair)_Rnoise$", r"\1_00_Rnoise", name)


def _hair_noise(output, bindings):
    """A shared bundle can contain another character's noise texture."""
    choices = [p for p in output if p.casefold().endswith("_rnoise.png")]
    if len(choices) < 2:
        return output
    names = {_hair_label(ref.read().m_Name).casefold() + ".png" for ref in bindings if ref}
    selected = [p for p in choices if p.casefold() in names]
    if not all(bindings) or len(names) != 1 or len(selected) != 1:
        raise ValueError("Ambiguous source hair noise texture")
    return {k: v for k, v in output.items() if k not in choices or k == selected[0]}


@lru_cache(maxsize=100)
def describe(module, files, extensions=False):
    """Obtain the prefab name, display maps and real hair segment names."""
    import UnityPy
    # All dependencies are in this card's explicitly supplied bundle graph.
    # Never walk the launcher's working directory looking for another CAB.
    env = UnityPy.load(*(wardrobe.read_asset(addr, root) for addr, root in files), path="")
    matches = [p for p in env.container if Path(p).stem.lower() == module and p.lower().endswith(".prefab")]
    if len(matches) != 1:
        raise ValueError("Expected one source prefab for " + module)
    if module.startswith(("m_hair_", "m_acce_")):
        env = repair.active_state(env, (module,), {})
    output = {}
    segments = set()
    strands = set()
    sources = set()
    albedos = set()
    noise_maps = []
    if module.startswith(("m_head_", "m_hair_")):
        for obj in env.objects:
            if obj.type.name == "SkinnedMeshRenderer" and module.startswith("m_hair_"):
                if matches[0] not in obj.assets_file.container:
                    continue
                skin = obj.read()
                mesh = skin.m_Mesh.read()
                mats = skin.m_Materials[:len(mesh.m_SubMeshes)]
                if (mats and all(m.read().m_Name.lower().startswith("m_hair_") for m in mats)
                        and mesh.m_VertexData.m_Channels[2].dimension == 4):
                    segments.add(mesh.m_Name)
                    strands.add((mesh.object_reader.assets_file.name, mesh.object_reader.path_id))
                    # A bloom overlay can have a second color atlas and an
                    # independent material. Its diffuse map is still read by
                    # source_job. Only the base strand controls the reflection.
                    for ref in mats:
                        mat = ref.read()
                        if "_bloom" in mat.m_Name.casefold():
                            continue
                        fields = {k: v.m_Texture for k, v in mat.m_SavedProperties.m_TexEnvs
                                  if v.m_Texture.path_id}
                        diffuse = fields.get("_MainTex") or fields.get("_BaseTex")
                        if diffuse and fields.get("_AngelRingTex"):
                            sources.add((mat.object_reader.assets_file.name, mat.object_reader.path_id))
                            albedos.add(diffuse.read().m_Name.lower() + ".png")
                            noise_maps.append(fields.get("_NoiseTex"))
            if obj.type.name != "Texture2D":
                continue
            texture = obj.read()
            label = _hair_label(texture.m_Name)
            if not re.fullmatch(r"Hair_RingMask|[a-zA-Z0-9_]+_eye_high|[a-zA-Z0-9_]+_hair_\w+_(?:col|Rnoise)",
                                label):
                continue
            stream = io.BytesIO()
            texture.image.save(stream, format="PNG")
            output[label + ".png"] = stream.getvalue()
    if module.startswith("m_head_"):
        output["eye_composite.png"] = wardrobe.eye_image(files)
    # Some four-series accessories are a second lock of hair rather
    # than an ornament. The glint lookup must cover their native UVs too.
    extras = {}
    if module.startswith("m_acce_4") or (extensions and module.startswith("m_acce_")):
        for obj in env.objects:
            if obj.type.name != "SkinnedMeshRenderer" or matches[0] not in obj.assets_file.container:
                continue
            skin = obj.read()
            mesh = skin.m_Mesh.read()
            mats = skin.m_Materials[:len(mesh.m_SubMeshes)]
            if (skin.m_Enabled and mats and all(m.read().m_Name.lower().startswith("m_hair_") for m in mats)
                    and mesh.m_VertexData.m_Channels[2].dimension == 4):
                extras[(mesh.object_reader.assets_file.name, mesh.object_reader.path_id)] = mesh.m_Name
    if len(albedos) == 1:
        output = {k: v for k, v in output.items() if not k.lower().endswith("_col.png") or k.lower() in albedos}
    if module.startswith("m_hair_"):
        output = _hair_noise(output, noise_maps)
    return Path(matches[0]).name, output, tuple(sorted(segments)), (strands, sources, extras)


def garment_surfaces(parts, optics):
    """Restore outer highlight layers and explicit double-sided fabrics.

    An unlit layer sometimes omits its normals. Generate these using the
    original winding, before the FBX writer reverses each triangle. Never
    invert an existing normal field. Keep both fabric sides and both sets
    of UVs and skin weights if the renderer uses a single material.
    """
    import numpy as np
    lookup = {r[0].lower(): i for i, r in enumerate(parts)}
    joined = set()
    for i, (name, part, frame, textures, shapes) in enumerate(parts):
        if len(textures) != 1 or not textures[0].lower().startswith("dress_"):
            continue
        face = np.asarray(part["f"][0], dtype=int).reshape(-1, 3)
        if part["normals"] is None:
            vertices = np.asarray(part["v"], dtype=float)
            v = vertices[face]
            area = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])
            result = np.zeros_like(vertices)
            for column in face.T:
                np.add.at(result, column, area)
            lengths = np.linalg.norm(result, axis=1)
            good = lengths > 1.e-10
            if good.any():
                result[good] /= lengths[good, None]
                part["normals"] = result
                optics.setdefault("derivedNormals", []).append(name)
        if "_backface" not in name.lower():
            continue
        j = lookup.get(name.lower().replace("_backface", ""))
        if j is None or j in joined or i in joined:
            continue
        front_name, front, matrix, front_tex, blend = parts[j]
        if (textures != front_tex or not np.array_equal(frame, matrix) or front["normals"] is None or
                set(shapes) != set(blend) or len(front["b"]) != len(part["b"]) or
                any(a[:2] != b[:2] or not np.allclose(a[2], b[2], atol=1.e-6, rtol=0.)
                    for a, b in zip(front["b"], part["b"]))):
            continue
        keys = ["v", "normals", "uv", "i", "w"]
        if any(np.shape(part[k])[1:] != np.shape(front[k])[1:] for k in keys):
            continue
        p, q = np.asarray(front["v"]), np.asarray(part["v"])
        if max(abs(p.min(axis=0) - q.min(axis=0)).max(),
               abs(p.max(axis=0) - q.max(axis=0)).max()) > .001:
            continue
        # The material name also needs to match. Otherwise two layers
        # sharing a texture can have different light or alpha coefficients.
        if not optics.get("materialPairs", {}).get(name.lower()) == front_name.lower():
            continue
        merged = {k: np.concatenate((front[k], part[k])) for k in keys}
        merged["f"] = [np.concatenate((front["f"][0], face + len(p)))]
        merged["b"] = front["b"]
        merged_shapes = {k: np.concatenate((blend[k], shapes[k])) for k in blend}
        parts[j] = (front_name, merged, matrix, textures, merged_shapes)
        joined.add(i)
        optics.setdefault("doubleSided", []).append(front_name)
    return [r for i, r in enumerate(parts) if i not in joined]


def bind_arm_seams(parts):
    """Bind coincident sleeve, skin and glove edge duplicates to one authored weight set.

    Only join corners in the same local frame, with matching skeleton joints.
    Skip unrelated ornaments, opposite hands and distinct fingers. Positions,
    UVs, normals and the number of vertices are never changed.
    """
    from collections import defaultdict
    import numpy as np
    joint = re.compile(r"(Left|Right)(?:Shoulder|Arm|ForeArm|Hand|Ring|Twist)")
    digit = re.compile(r"(Left|Right)Hand(Thumb|Index|Middle|Ring|Pinky)")
    table = defaultdict(list)
    meshes = []
    for name, part, basis, textures, _ in parts:
        if any(t.lower().startswith(("acce_", "hair_", "eye_")) for t in textures):
            continue
        names = [t[0] for t in part["b"]]
        tracked = [i for i, k in enumerate(names) if joint.match(k)]
        if not tracked or len(names) != len(set(names)):
            continue
        ids = np.asarray(part["i"], dtype=int)
        weights = np.asarray(part["w"], dtype=float)
        xyz = np.asarray(part["v"], dtype=float) @ basis[:3, :3].T + basis[:3, 3]
        if ids.shape != weights.shape or ids.ndim != 2 or len(ids) != len(xyz):
            raise ValueError("Inconsistent skin data")
        selected = np.flatnonzero(np.isin(ids[np.arange(len(ids)), np.argmax(weights, axis=1)], tracked))
        if not len(selected):
            continue
        source = len(meshes)
        matrices = {k: basis @ np.linalg.inv(m) for k, _, m in part["b"] if joint.match(k)}
        meshes.append((name, part, names, {k: i for i, k in enumerate(names)}, matrices, xyz, ids, weights))
        for i, p in zip(selected.tolist(), np.rint(xyz[selected] * 10000).astype(int).tolist()):
            table[tuple(p)].append((source, i))
    changed = 0
    for entries in table.values():
        if len(entries) < 2:
            continue
        donors = []
        for idx, vertex in entries:
            name, part, names, index, matrices, xyz, ids, weights = meshes[idx]
            row = tuple(sorted(((names[k], float(w)) for k, w in zip(ids[vertex], weights[vertex]) if w > 0),
                               key=lambda t: (-t[1], t[0])))
            if not row or not all(k in matrices for k, _ in row) or abs(sum(w for _, w in row) - 1) > 1e-4:
                break
            donors.append((name, row, idx, vertex))
        if len(donors) != len(entries) or len({v[1] for v in donors}) == 1:
            continue
        side = {joint.match(k)[1] for _, row, _, _ in donors for k, _ in row}
        fingers = {d[2] for _, row, _, _ in donors if (d := digit.match(row[0][0]))}
        if len(side) != 1 or len(fingers) > 1:
            continue
        # Prefer the authored exposed skin. For a split garment prefer a
        # vertex with the most retained influences, in a stable order.
        def priority(t):
            label = t[0].lower()
            return (not label.startswith("bodyskin"), label == "bodyskin", -len(t[1]), t[0], t[3])

        for _, donor, idx, vertex in sorted(donors, key=priority):
            basis, positions = meshes[idx][4:6]
            if any(len(donor) > meshes[j][6].shape[1] or
                   np.linalg.norm(positions[vertex] - meshes[j][5][v]) > .00010 or
                   any(k not in meshes[j][4] or
                       np.max(np.abs(basis[k] - meshes[j][4][k])) > 0.00015 for k, _ in donor)
                   for j, v in entries):
                continue
            for _, row, j, v in donors:
                if row == donor:
                    continue
                _, part, _, names, _, _, ids, weights = meshes[j]
                ids[v] = 0
                weights[v] = 0
                for i, (k, w) in enumerate(donor):
                    ids[v, i] = names[k]
                    weights[v, i] = w
                part["i"], part["w"] = ids, weights
                changed += 1
            break
    return changed


@contextmanager
def adapted(segments, align, reflection_inputs, optics, *, modules=(), fixes=frozenset()):
    """Keep source curves, rig and surface tests intact. Scope input naming to one worker job."""
    import import_job
    import facewear
    import scsp_materials
    import live_hair
    import live_surface
    import source_job
    import math
    import UnityPy
    audit = {}
    optics["stage"] = {"recipe": stage.REVISION}
    reference = {}
    shoes = {}
    if fixes:
        audit["steps"] = sorted(fixes)
        optics["sourceRepair"] = audit

    class NamedSegment:
        def __init__(self, obj, name):
            self.source, self.name = obj, name
            self.type, self.path_id = obj.type, obj.path_id

        def read(self):
            from copy import copy
            mesh = copy(self.source.read())
            mesh.m_Name = self.name
            return mesh

    class ModelAssets:
        def __init__(self, env):
            self.env = env

        @property
        def objects(self):
            strands, sources, supplemental = reflection_inputs
            for obj in self.env.objects:
                ptr = (obj.assets_file.name, obj.path_id)
                if obj.type.name == "Mesh" and ptr not in strands:
                    if ptr in supplemental:
                        # Unity can repeat a name in separate prefabs. Tag
                        # this distinct strand in the reflection stream only.
                        yield NamedSegment(obj, supplemental[ptr])
                    continue
                if (obj.type.name == "Material" and sources and ptr not in sources and
                        obj.read().m_Name.lower().startswith("m_hair_")):
                    continue
                yield obj

        def __getattr__(self, key):
            return getattr(self.env, key)

    decal = facewear.decal
    controller_center = live_hair.controller_center

    def decor(base, decorated):
        # Alternate face atlases keep the same lower-half UV island in
        # high-resolution variants. Match that sampling grid for the delta
        # operation, leaving the original and the high-res layer unchanged.
        if base.size != decorated.size:
            from PIL import Image
            a, b = base.size
            c, d = decorated.size
            if a != b or c != d or max(a, c) != 2 * min(a, c):
                raise ValueError("Incompatible facewear UV atlas")
            optics["faceSizes"] = [a, c]
            base = base.convert("RGBA").resize(decorated.size, Image.Resampling.BILINEAR)
        return decal(base, decorated)

    def local_center(bundles, mesh_ids, radius):
        try:
            center = controller_center(bundles, mesh_ids, radius)
        except (KeyError, ValueError) as ex:
            if ex.args != (0,) and "Expected one matching hair reflection controller" not in str(ex):
                raise
        else:
            def primary_pivot():
                paths = sorted(bundles.glob("*.bundle"))
                return repair.pivot_matrix(UnityPy.load(*map(str, paths)), mesh_ids)
            return repair.controller_space(center, fixes, audit, primary_pivot)
        # A few prefabs override the material sphere's radius. Re-read the
        # enabled controller belonging to the actual front mesh, never a
        # different character. The SDK still checks transform and bounds.
        paths = sorted(p for p in bundles.iterdir() if p.suffix == ".bundle")
        env = UnityPy.load(*map(str, paths))
        owners = {o.assets_file.name for o in env.objects if o.type.name == "SkinnedMeshRenderer"
                  and o.read().m_Mesh.path_id in mesh_ids}
        choices = []
        for o in env.objects:
            if o.type.name != "MonoBehaviour" or o.assets_file.name not in owners:
                continue
            script = o.read().m_Script
            if not script.path_id or script.read().m_ClassName != "AngelRingController":
                continue
            settings = o.read_typetree()
            if settings["m_Enabled"] and not settings["baseObject"]["m_FileID"]:
                choices.append((o.assets_file, settings))
        if len(choices) != 1 or not 0.5 * radius < choices[0][1]["sphereRadius"] < 2 * radius:
            raise ValueError("No unique SCSP reflection sphere for this hair")
        owner, data = choices[0]
        optics["controllerRadius"] = data["sphereRadius"]
        if data["baseObject"]["m_PathID"]:
            center = controller_center(bundles, mesh_ids, data["sphereRadius"])
            return repair.controller_space(center, fixes, audit, lambda: repair.pivot_matrix(env, mesh_ids))
        # The controller can be bound at instantiation. Only accept the
        # unique named pivot authored in this very same hair prefab.
        pivots = [obj.read() for obj in owner.objects.values() if obj.type.name == "Transform"
                  and obj.read().m_GameObject.read().m_Name.lower() == "hair_bonegp"]
        if len(pivots) != 1:
            raise ValueError("The hair prefab has no unique reflection pivot")
        optics["centerSource"] = "hair_boneGp"
        center = live_hair.transform_offset(pivots[0], data["offset"])
        return repair.controller_space(center, fixes, audit, lambda: repair.pivot_matrix(env, mesh_ids))

    original_load = UnityPy.load
    workspace = import_job.conversion_work

    @contextmanager
    def retain_error(root):
        with workspace(root) as temp:
            try:
                yield temp
            except Exception as ex:
                reports = [p.read_text("utf-8", errors="replace")[-650:]
                           for p in sorted(temp.glob("*/verification/*.log")) if p.stat().st_size]
                if reports:
                    summary = type(ex).__name__ + ": " + str(ex).splitlines()[0][:160] if str(ex) else type(ex).__name__
                    seams = []
                    for path in sorted(temp.glob("*/verification/*.jsonl")):
                        for line in path.read_text("utf8", errors="replace").splitlines()[:2]:
                            try:
                                pose = json.loads(line)
                                seams.append({"arm": pose.get("armSeam"), "skirt": pose.get("skirtAxis")})
                            except (ValueError, AttributeError):
                                continue
                    cause = repair.log_cause(temp)
                    details = " ".join([cause, summary, str(seams)[:430], *reports]).replace("\n", " ")
                    if reason := repair.reason(cause):
                        raise RejectedSource(details[:1400], reason) from ex
                    raise ValueError(details[:1400]) from ex
                raise

    def renderers(env):
        env = repair.selected_rigs(env, modules, optics["stage"])
        visible = repair.active_state(env, modules, optics["stage"])
        if "shoes" in fixes and not shoes:
            shoes.update(repair.shoe_reference(env, visible))
        env = visible
        if fixes:
            env = repair.select_renderers(env, modules, fixes, audit)
        return env

    def source_view(*args, **kwargs):
        if args and not kwargs and all(isinstance(x, str) and x.endswith(".bundle") for x in args):
            # Avoid holding Windows handles into the temporary job until GC.
            env = UnityPy.Environment(path="")
            for arg in args:
                p = Path(arg)
                env.load_file(p.read_bytes(), name=p.name)
            env = renderers(env)
            if "gloves" in fixes and not reference:
                from actors_rig import anchors
                reference.update(anchors(env))
            if "materialPairs" not in optics:
                mats = {}
                for obj in env.objects:
                    if obj.type.name != "SkinnedMeshRenderer":
                        continue
                    renderer = obj.read()
                    mesh = renderer.m_Mesh.read()
                    if len(mesh.m_SubMeshes) == 1 and renderer.m_Materials:
                        mat = renderer.m_Materials[0].read().object_reader
                        key = mesh.m_Name.split("(")[0].casefold()
                        mats.setdefault(key, set()).add((mat.assets_file.name, mat.path_id))
                optics["materialPairs"] = {
                    name: name.replace("_backface", "")
                    for name, ids in mats.items() if "_backface" in name and len(ids) == 1 and
                    mats.get(name.replace("_backface", "")) == ids}
            return env
        env = (original_load(*args, path="") if args and not kwargs
               and all(isinstance(x, bytes) for x in args) else original_load(*args, **kwargs))
        # Restrict the reflection pass to meshes used by this hairstyle.
        # Costume bundles may also contain an unused backHair reference.
        if scanning_hair and len(args) == 1 and isinstance(args[0], bytes) and not kwargs:
            return ModelAssets(env)
        return env

    slot = live_hair.hair_slot
    strand = scsp_materials.strand_name
    renderer = scsp_materials.renderer_name

    def mesh_label(name, materials):
        if fixes:
            adjusted = repair.label(name, materials, fixes)
            if adjusted:
                audit.setdefault("rendererAliases", {})[name.lower()] = adjusted.lower()
                return adjusted
        # These sections are sewn to the garment, not hair. Preserve their
        # original dress textures and bindings in both material passes.
        if (name.lower() in ("hair", "hair_bs_b") and materials and
                all("_dress_" in m.m_Name.lower() for m in materials)):
            return "costume_fringe" + name[4:]
        return renderer(name, materials)

    convert = source_job.convert
    unity_parts = source_job.unity_parts

    def compose(job, writer, out, game):
        if game != "SCSP":
            return unity_parts(job, writer, out, game)
        class Collector:
            def __init__(self):
                self.meshes = []

            def part(self, *data):
                self.meshes.append(data)

        stream = Collector()
        # export_aligned performs a second pass. Report the final physical
        # surfaces once, independently of how many passes the exporter ran.
        for flag in ("accessories", "collarEdges"):
            optics["stage"].pop(flag, None)
        unity_parts(job, stream, out, game)
        if "shoes" in fixes:
            audit["shoeVertices"] = repair.bind_stage_shoes(stream.meshes, shoes)
        if TOE_TIP_DRESS in modules:
            optics["stage"]["toeTipVertices"] = repair.fold_toe_tips(stream.meshes)
        count = bind_arm_seams(stream.meshes)
        if count:
            optics["sharedArmWeights"] = count
        records = garment_surfaces(stream.meshes, optics)
        if fixes:
            records = repair.prepare(records, fixes, audit, reference)
        records = stage.oral_parts(records, optics["stage"])
        contour.fit(records, optics["stage"])
        contour.primary_strand(records, optics["stage"])
        for record in records:
            writer.part(*record)

    original_part = source_job.Writer.part
    collect = scsp_materials.collect
    head_maps = {}

    def remap_key(key):
        if isinstance(key, bytes):
            return remap_key(key.decode("utf8")).encode("utf8")
        return head_maps.get(key.casefold(), key)

    def bindings(job, blends=None, parts=None, warnings=None):
        # SCSP stores material planes by renderer / texture. Mirror every
        # binding in the source map when assigning a hair attachment.
        groups = collect(job, blends, parts, warnings)
        if blends is not None:
            updated = {remap_key(key): value for key, value in blends.items()}
            if len(updated) != len(blends):
                raise ValueError("Duplicate source material key")
            blends.clear()
            blends.update(updated)
        return {plane: [remap_key(key) for key in keys] for plane, keys in groups.items()}
    reflection_center = live_hair.reflection_center
    extract = live_surface.extract_scsp
    aliases = strand_aliases(segments, slot)

    def label(value):
        return aliases.get(value.casefold(), value)

    def reflect(center, radius, meshes, controller):
        # Stale stage-space centers can be far off in X/Z as well as above
        # the hair. Resolve the actual prefab controller in local coordinates.
        top = max(row[5] for key in ("frontHair", "backHair") for row in meshes[key])
        if all(map(math.isfinite, center)) and (sum(x * x for x in center) >= 16 or center[1] < top - 4 * radius):
            center = controller()
            optics.setdefault("centerSource", "prefab")
        center = reflection_center(center, radius, meshes, controller)
        if fixes:
            center, adapted_radius = repair.reflection(center, radius, meshes, controller, fixes, audit)
            if radius != adapted_radius:
                optics["controllerRadius"] = adapted_radius
        return center

    scanning_hair = False

    def surface(bundles, dest, color, highlight=None):
        nonlocal scanning_hair
        scanning_hair = True
        try:
            value = extract_maps(bundles, dest, color, highlight)
        finally:
            scanning_hair = False
        if "controllerRadius" in optics:
            path = dest / "hair.json"
            data = load(path)
            for pair in data["m_SavedProperties"]["m_Floats"]:
                if pair[0] == "_Radius":
                    pair[1] = optics["controllerRadius"]
            atomic_json(path, data)
        return value

    def extract_maps(bundles, dest, color, highlight=None):
        pair = optics.get("eyeInfluence", {})
        if highlight is None or len(pair) != 2 or pair["M_eye_L"] == pair["M_eye_R"]:
            return extract(bundles, dest, color, highlight)
        # GakuActors has one fallback uniform. The two independent coefficients
        # stay encoded in the original per-eye SCSP planes. See NativeStaticFbx.
        if highlight.stem != optics["eyeHigh"] or not all(0 <= v <= 1 for v in pair.values()):
            raise ValueError("Inconsistent source eye references")
        extract(bundles, dest, color)
        fallback = sum(pair.values()) / 2
        (dest / "Influence.txt").write_text(str(fallback), encoding="ascii")
        optics["sharedFallback"] = fallback

    def source_part(writer, name, part, matrix, textures, shapes):
        before, original = name, textures
        name, textures = stage.attach(name, part, textures, shapes, optics["stage"], align=align)
        for old, new in zip(original, textures):
            if before != name or old != new:
                head_maps[(before + "/" + old).casefold()] = (name + "/" + new).casefold()
            if old != new:
                optics.setdefault("attachmentMaps", {})[new] = old
        # A few line-art meshes omit a vowel when it has no displacement.
        # The live fitter expects all five, otherwise its open-A placeholders
        # survive in closed-mouth channels. Preserve every authored delta.
        if name.casefold() == "mouth_inner":
            # Keep authored, sub-millimetre oral deltas as source poses.
            # This mesh spans both sides and must not generate a wink driver.
            shapes = {("Source_" + k if k.lower().startswith("eye_") else k): v
                      for k, v in shapes.items()}
        if name.casefold() == "faceline" and "A" in shapes:
            import numpy as np
            shapes = dict(shapes)
            for vowel in "IUEO":
                if vowel not in shapes:
                    shapes[vowel] = np.zeros_like(shapes["A"])
                    optics.setdefault("neutralOutline", []).append(vowel)
        return original_part(writer, name, part, matrix, textures, shapes)

    def aligned(job, out, game, face=None):
        result = convert(job, out, game, face)
        if align:
            wardrobe.export_aligned(job, out, renderers=renderers)
        for label, tex in optics.get("attachmentMaps", {}).items():
            src = out / (tex + ".png")
            dst = out / (label + ".png")
            if (not src.is_file() or src.parent != out or dst.parent != out or dst.exists()
                    or not re.fullmatch("[A-Za-z0-9_-]+", tex)):
                raise ValueError("Unexpected attachment texture")
            shutil.copyfile(src, dst)
        return result

    previous = {k: os.environ.get(k) for k in ("TMP", "TEMP")}
    try:
        live_hair.hair_slot = lambda s: slot(label(s))
        scsp_materials.strand_name = lambda s: strand(label(s))
        scsp_materials.renderer_name = mesh_label
        source_job.unity_parts = compose
        source_job.Writer.part = source_part
        live_hair.reflection_center = reflect
        facewear.decal = decor
        live_hair.controller_center = local_center
        live_surface.extract_scsp = surface
        import_job.conversion_work = retain_error
        UnityPy.load = source_view
        source_job.convert = aligned
        scsp_materials.collect = bindings
        yield aliases
    finally:
        source_job.unity_parts = unity_parts
        source_job.Writer.part = original_part
        live_hair.reflection_center = reflection_center
        facewear.decal = decal
        live_hair.controller_center = controller_center
        live_surface.extract_scsp = extract
        import_job.conversion_work = workspace
        UnityPy.load = original_load
        live_hair.hair_slot = slot
        scsp_materials.strand_name = strand
        scsp_materials.renderer_name = renderer
        scsp_materials.collect = collect
        source_job.convert = convert
        for k, value in previous.items():
            if value is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = value


@lru_cache(maxsize=36)
def eye_lighting(items):
    import scsp_materials
    import UnityPy
    env = UnityPy.load(*(wardrobe.read_asset(*item) for item in items), path="")
    names, numbers = set(), {}
    for obj in env.objects:
        if obj.type.name != "Material":
            continue
        mat = obj.read()
        if mat.m_Name not in ("M_eye_L", "M_eye_R"):
            continue
        props = mat.m_SavedProperties
        textures = {key: value.m_Texture for key, value in props.m_TexEnvs if value.m_Texture.path_id}
        if not {5, 6} <= scsp_materials.eye_planes(textures, props).keys():
            raise ValueError("No original eye planes for " + mat.m_Name)
        ptr = textures["_HighLightTex"]
        names.add((ptr.path_id, ptr.read().m_Name))
        numbers[mat.m_Name] = dict(props.m_Floats)["_HighlightLightInfluence"]
    if len(names) != 1 or len(numbers) != 2:
        raise ValueError("Incomplete or distinct highlight references")
    return dict(eyeInfluence=numbers, eyeHigh=next(iter(names))[1])


def assemble(desktop, job, row, materials, revision, *, fixes=frozenset()):
    import import_job
    source, media = job / "source", job / "media"
    source.mkdir(parents=True)
    media.mkdir()
    parts = {}
    segments = ()
    reflection_inputs = None
    extensions = {}
    for module in row["modules"] + row["card"].get("accessories", []):
        if not MODULE.fullmatch(module):
            raise ValueError("Unexpected module key")
        items = tuple((addr, str(root)) for addr, root in materials[module])
        prefab, textures, names, extra = describe(module, items, "extensions" in fixes)
        slot, _ = import_job.wardrobe.identify(prefab)
        if slot in parts:
            if slot != "headwear" or import_job.wardrobe.identify(parts[slot])[1] != import_job.wardrobe.identify(prefab)[1]:
                raise ValueError("Multiple source parts assigned to " + slot)
            # The local costume can have two complementary head ornaments.
            # Stage both sources with a single desktop slot. Prefer the part
            # with the dress number as the label used by the upstream editor.
            if prefab.startswith("m_acce_0" + row["module"].split("_")[2] + "_"):
                parts[slot] = prefab
        else:
            parts[slot] = prefab
        if slot == "hair":
            segments = names
            reflection_inputs = extra
        extensions.update(extra[2])
        for key, data in textures.items():
            (media / key).write_bytes(data)
        wardrobe.stage(source, items)
    if not segments or not {"dress", "head", "hair"} <= parts.keys():
        raise ValueError("Incomplete original SCSP set")
    if row.get("align"):
        from actors_rig import repair_unused
        import UnityPy
        env = UnityPy.Environment(path="")
        for path in source.iterdir():
            env.load_file(path.read_bytes(), name=path.name)
        repair_unused(env, source)
        del env
    for path in source.iterdir():
        path.rename(path.with_suffix(".bundle"))
    thumbnail = wardrobe.contained(desktop, "External/Previews/" + row["card"]["id"] + "_full.png")
    shutil.copyfile(thumbnail, media / "preview.png")
    atomic_json(job / "model.json", {"row": {"game": "SCSP", "name": row["performer"],
                                             "dress": row["costume"], "key": "scsp_fit_" + revision}})
    strands, sources, _ = reflection_inputs
    from live_hair import hair_slot
    further = {}
    for pointer, name in sorted(extensions.items()):
        family = hair_slot(name)
        if family and pointer not in strands:
            further[pointer] = family + "_" + str(900 + len(further))
    return parts, segments, (strands, sources, further)


def verify(source, card):
    if not (card.get("conversion") == 2 and card.get("importMode") == "direct"
            and card.get("game") == "SCSP" and all(card.get(k) for k in
                ("liveFace", "liveEyeGpu", "liveSurfaceGpu", "hairSurface", "irisTrack"))):
        raise ValueError("Missing SCSP performance profile")
    if not all((source / name).is_file() and (source / name).stat().st_size for name in REQUIRED):
        raise ValueError("Incomplete performance card")
    stage.check_files(source, card.get("localLighting", {}))
    passed = load(source / "passed.json")
    dynamics = load(source / "dynamics.json")
    if (len(passed["poses"]) < 2 or len(dynamics) != 1 or dynamics[0]["poses"] < 2
            or passed["models"][0]["sha256"] != digest(source / "SCSP.fbx")):
        raise ValueError("Model does not match the pose report")
    report = (source / "rig.log").read_text("utf8")
    nums = {k: int(v) for k, v in re.findall(r"\b(replay|closed|missed|morphs|gpuCorners|reflection)=(\d+)", report)}
    if (nums.get("missed") != 0 or not nums.get("closed") or not nums.get("replay")
            or not nums.get("gpuCorners") or not nums.get("reflection")
            or not nums.get("morphs") or nums["morphs"] != card.get("morphCount")):
        raise ValueError("Review motion and reflection report: " + report[:240])
    return dict(nums, poses=dynamics[0]["poses"])


def revision_of(row, materials):
    modules = row["modules"] + row["card"].get("accessories", [])
    identity = [VERSION, stage.REVISION, row["key"], row["module"], bool(row.get("align")),
                [[k, sorted(addr for addr, _ in materials[k])] for k in modules]]
    if re.search(r"_4[0-9]{4}$", row["modules"][1]):
        identity.append("hair-accessories-1")
    if any(module.startswith("m_acce_7") for module in modules):
        identity.append("animated-dentition-1")
    if row.get("align"):
        identity.append("facial-outline-1")
    if TOE_TIP_DRESS in modules:
        identity.append("toe-parent-1")
    if BOOT_DRESS in modules:
        identity.append("boot-flex-2")
    return sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()[:16]


def reuse(library, row, revision):
    path = library / "External" / ("rig_" + revision + ".json")
    if not path.is_file():
        return None
    card = load(path)
    folder = library / "ExternalModels" / revision
    if (card.get("localRecipe") != VERSION or card.get("localModule") != row["module"]
            or card.get("localOriginal") != row["card"]["id"]
            or card.get("localModules") != row["modules"] + row["card"].get("accessories", [])
            or card.get("localLighting", {}).get("stage", {}).get("recipe") != stage.REVISION
            or Path(card["source"]) != folder / "SCSP.fbx" or not folder.resolve().is_relative_to(library)):
        raise ValueError("Unexpected existing card " + path.name)
    stats = verify(folder, card)
    if "localSlots" in card:
        stats["slots"] = int(card["localSlots"]) & 15
    if detail := card.get("localLighting", {}).get("sourceRepair"):
        stats["repaired"] = detail["steps"]
    return dict(id=path.stem, **stats)


def build(desktop, library, row, materials):
    if not CARD.fullmatch(row["card"]["id"]):
        raise ValueError("Unexpected base card id")
    revision = source_revision(row, materials)
    if not revision:
        raise FileNotFoundError("Incomplete SCSP model dependencies")
    previous = reuse(library, row, revision)
    if previous:
        return previous
    fixes = set()
    while True:
        try:
            return _publish(desktop, library, row, materials, revision, frozenset(fixes))
        except RejectedSource as ex:
            # Re-run from pristine sources only for a known verifier finding.
            # Never retry an I/O, integrity or mismatched library failure.
            code = ex.reason
            if code == "sleeves" and code in fixes:
                code = "palm"
            if not code or code in fixes or len(fixes) >= 5:
                raise
            fixes.add(code)


def _publish(desktop, library, row, materials, revision, fixes):
    import import_job

    if shutil.disk_usage(library).free < 4 * 1024**3:
        raise OSError("Less than 4 GiB of free space")
    with tempfile.TemporaryDirectory(prefix="convert-", dir=library / "Work") as scratch:
        work = Path(scratch)
        job = work / "job"
        index = work / "External"
        shutil.copyfile(desktop / "ExternalReference.json", work / "ExternalReference.json")
        parts, segments, reflection_inputs = assemble(desktop, job, row, materials, revision, fixes=fixes)
        gc.collect()
        optics = eye_lighting(tuple(materials[row["modules"][0]])).copy()
        modules = row["modules"] + row["card"].get("accessories", [])
        with adapted(segments, row.get("align"), reflection_inputs, optics,
                     modules=modules, fixes=fixes), redirect_stdout(io.StringIO()):
            result = import_job.publish(index, job, parts)
        card = load(index / (result["id"] + ".json"))
        directory = Path(card["source"]).parent.resolve(strict=True)
        if directory.parent != work / "ExternalModels":
            raise ValueError("Unexpected package output location")
        stage.bind_makeup(Path(card["source"]), parts, optics["stage"])
        card["localLighting"] = optics
        stats = verify(directory, card)
        if fixes:
            stats["repaired"] = sorted(fixes)
        check = inspect(desktop, index)[result["id"]]
        stats["slots"] = int(check["mask"]) & 15
        if (not (check["mask"] & wardrobe.BODY) and check["canFace"] and check["canHair"]
                and "shoes" not in fixes and any(state.get("name") == "Shoes"
                for state in optics["stage"].get("outfitStates", {}).values())):
            raise RejectedSource("Check the switched shoe bindings", "shoes")
        if not (check["mask"] & wardrobe.BODY and check["canFace"] and check["canHair"]):
            raise ValueError("The source does not support full-body attachment")
        target = library / "ExternalModels" / revision
        if target.exists():
            raise FileExistsError("Model directory without its card " + revision)
        key = "rig_" + revision
        for field in ("source", "portrait", "full"):
            card[field] = str(target / Path(card[field]).name)
        card.update(localRecipe=VERSION, localModule=row["module"], localOriginal=row["card"]["id"],
                    costume=row["costume"], name=row["performer"], localLighting=optics,
                    localSlots=stats["slots"], localModules=row["modules"] + row["card"].get("accessories", []))
        # Publish the JSON last. Readers never see a half-written bundle.
        directory.rename(target)
        try:
            atomic_json(library / "External" / (key + ".json"), card)
        except BaseException:
            target.rename(directory)
            raise
        return dict(id=key, **stats)


def work_item(desktop, library, row, materials):
    try:
        return {"module": row["module"], "original": row["card"]["id"],
                "card": build(desktop, library, row, materials)}
    except Exception as ex:
        detail = getattr(ex, "stderr", b"") or getattr(ex, "output", b"")
        if isinstance(detail, bytes):
            detail = detail.decode("utf8", "replace")
        return {"module": row["module"], "error": (type(ex).__name__ + ": " + str(ex))[:900],
                "detail": str(detail)[-640:]}
    finally:
        gc.collect()


def read_inputs(desktop, selected):
    folder = desktop.parent / "ScspIndex"
    settings = load(folder / "settings.json")
    cache = Path(settings["resolved"]).resolve(strict=True)
    native = load(folder / "model-index.json")
    for row in selected.values():
        if not re.fullmatch(r"[0-9a-f]{16}", row["key"]):
            raise ValueError("Unexpected wardrobe recipe id")
        for suffix in ("", "_base"):
            info = desktop / "ExternalModels" / ("wardrobe_" + row["key"] + suffix) / "wardrobe-info.json"
            if info.is_file():
                stamp = load(info)
                if stamp.get("card", {}).get("id") == row["card"]["id"] and stamp.get("restoredArmParents"):
                    row = dict(row, align=True)
        # CatalogV1 often omits the script containing AngelRingController.
        # Resolve the complete original graph using this scan's CAB identities.
        materials = {}
        for module in row["modules"] + row["card"].get("accessories", []):
            node = native.get(module)
            if node and not node["missing"]:
                materials[module] = [(addr, str(cache)) for addr in node["bundles"]]
        yield row, materials


def save_manifest(library, results, roster, errors, publication=None):
    cards = {module: item for module, item in results.items() if "card" in item}
    mapping = {item["original"]: item["card"]["id"] for item in cards.values()}
    for entry in roster:
        item = cards.get(entry["costume"])
        if item:
            mapping[entry["id"]] = item["card"]["id"]
    dest = library / "live-cards.json"
    payload = dict(recipe=VERSION, cards=cards, mapping=mapping, errors=errors)
    if publication is not None:
        publication["live"] = payload
        return
    if not dest.is_file() or load(dest) != payload:
        atomic_json(dest, payload)


def source_revision(row, materials):
    required = row["modules"] + row["card"].get("accessories", [])
    if any(not materials.get(m) for m in required):
        return ""
    return revision_of(row, materials)


def current_result(library, previous, row, revision):
    """Fast sync only. Full file and pose verification still runs before wearing."""
    if not previous or not revision or previous.get("original") != row["card"]["id"]:
        return False
    card = previous.get("card", {})
    if card.get("id") != "rig_" + revision or card.get("missed") != 0 or card.get("poses", 0) < 2:
        return False
    folder = library / "ExternalModels" / revision
    files = [library / "External" / ("rig_" + revision + ".json"), *(folder / name for name in REQUIRED)]
    try:
        return all(path.is_file() and path.stat().st_size > 0 for path in files)
    except OSError:
        return False


def pending_result(library, previous, row):
    """Keep a verified matching performance card during a partial cache update."""
    if not previous or previous.get("module") != row["module"]:
        return False
    key = previous.get("card", {}).get("id", "")
    if not re.fullmatch(r"rig_[a-f0-9]{16}", key) or not current_result(library, previous, row, key[4:]):
        return False
    try:
        verified = reuse(library, row, key[4:])
        return bool(verified and verified.get("slots") == previous["card"].get("slots")
                    and verified.items() <= previous["card"].items())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return False


def convert(desktop, only, roster_only, workers, *, incremental=False, notify=None, publication=None):
    from actors_sync import single_writer

    check_kit(desktop)
    roster_file = desktop / "local-scsp.json"
    roster = load(roster_file)["cards"] if roster_file.is_file() else []
    default = {e["costume"] for e in roster}
    library = wardrobe.contained(desktop.parent, "LiveLibrary")
    for path in ("Work", "External", "ExternalModels"):
        wardrobe.contained(library, path).mkdir(parents=True, exist_ok=True)
    with single_writer(library) as acquired:
        if not acquired:
            raise RuntimeError("已有一项演出卡转换正在运行")
        reference = library / "ExternalReference.json"
        if not reference.exists():
            shutil.copyfile(desktop / reference.name, reference)
        if digest(reference) != wardrobe.REFERENCE_SHA:
            raise ValueError("Mismatched external reference")
        preview = publication["preview"] if publication is not None else load(desktop / "local-wardrobe.json")
        all_rows = {item["module"]: item for item in preview["outfits"]
                    if item["status"] == "ready" and item.get("card")}
        selected = {k: v for k, v in all_rows.items() if (not only or k in only) and (not roster_only or k in default)}
        if not selected or set(only) - selected.keys():
            raise ValueError("No verified outfit for one or more selected modules")
        manifest = library / "live-cards.json"
        results, errors = {}, {}
        if manifest.is_file():
            data = load(manifest)
            if data.get("recipe") == VERSION:
                results = {k: v for k, v in data["cards"].items() if k in all_rows and
                           v["original"] == all_rows[k]["card"]["id"]}
                errors = {k: v for k, v in data["errors"].items() if k in all_rows}
        started = time.monotonic()
        jobs, revisions = [], {}
        # A newly fixed adapter can retry prior failures. A normal launcher
        # restart must not re-run every rejected job or re-export valid models.
        # Keep the stamp independent of Git's Windows newline settings.
        adapter = sha256(b"\0".join(p.read_text(encoding="utf8").encode("utf8") for p in (
            Path(__file__), Path(wardrobe.__file__), Path(repair.__file__), Path(contour.__file__),
            Path(stage.__file__), Path(__file__).with_name("actors_rig.py")))).hexdigest()
        for row, mats in read_inputs(desktop, selected):
            key = row["module"]
            version = source_revision(row, mats)
            revisions[key] = version
            if row.get("retained") or not version:
                retained = pending_result(library, results.get(key), row)
                if not retained:
                    results.pop(key, None)
                errors[key] = dict(module=key, error="Waiting for SCSP model dependencies",
                                   original=row["card"]["id"], revision=version, adapter=adapter,
                                   retry=True, retained=retained)
                continue
            if incremental and current_result(library, results.get(key), row, version):
                errors.pop(key, None)
                continue
            failure = errors.get(key, {})
            if (incremental and failure.get("adapter") == adapter
                    and failure.get("revision") == version and version and not failure.get("retry")):
                continue
            jobs.append((row, mats))
        jobs.sort(key=lambda pair: pair[0]["module"] not in default)
        print("Checking", len(jobs), "SCSP performance cards", flush=True)
        if notify:
            notify(0, len(jobs))
        if not jobs:
            save_manifest(library, results, roster, errors, publication)
            if publication is not None:
                from actors_sync import publish_pair
                publish_pair(desktop, library, publication)
            return len(set(selected).intersection(errors))
        for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
            os.environ[name] = "1"
        with ProcessPoolExecutor(max_workers=workers, initializer=init_worker, initargs=(desktop,)) as pool:
            pending = [pool.submit(work_item, desktop, library, row, mats) for row, mats in jobs]
            for i, future in enumerate(as_completed(pending), 1):
                value = future.result()
                module = value["module"]
                if "card" in value:
                    results[module] = value
                    errors.pop(module, None)
                else:
                    value.update(revision=revisions[module], adapter=adapter,
                                 retry=value["error"].startswith(("OSError:", "PermissionError:", "FileNotFoundError:")))
                    if value["retry"] and pending_result(library, results.get(module), selected[module]):
                        value["retained"] = True
                    else:
                        results.pop(module, None)
                    errors[module] = value
                    print("CHECK", module, value["error"][:410], value["detail"][-180:], flush=True)
                if notify:
                    notify(i, len(pending))
                if i <= 4 or i % 10 == 0 or i == len(pending):
                    save_manifest(library, results, roster, errors, publication)
                    print(i, "/", len(pending), "ready", len(results), "review", len(errors),
                          "elapsed", round(time.monotonic() - started), "s", flush=True)
        if publication is not None:
            from actors_sync import publish_pair
            publish_pair(desktop, library, publication)
        return len(set(selected).intersection(errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path)
    parser.add_argument("--only", nargs="+", default=[])
    parser.add_argument("--roster", action="store_true")
    parser.add_argument("--workers", type=int, default=2, choices=range(1, 9))
    parser.add_argument("--incremental", action="store_true")
    args = parser.parse_args()
    return int(bool(convert(args.desktop.resolve(strict=True), args.only, args.roster, args.workers,
                            incremental=args.incremental)))


if __name__ == "__main__":
    sys.exit(main())
