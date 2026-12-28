"""Conservative, source-only fixes for rejected SCSP performance cards.

Every retry starts from the original modules. The installed desktop tools
still perform the complete import, replay, pose and material checks. This
module never writes to a bundle, game directory or previously accepted card.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import math
import re


_ISSUES = (
    ("Static reflection", "cap"),
    ("Invalid head-relative center", "pivot"),
    ("Inconsistent source hairstyle", "crown"),
    ("Missing hair UV mesh", "emission"),
    ("Unmapped reflection UV", "extensions"),
    ("No weighted target CenterBackHair3_S", "nape"),
    ("Missing eye plane", "prefab"),
    ("Neck profile", "neck"),
    ("Missing jaw rim", "jaw"),
    ("normal orientation ambiguous", "panels"),
    ("Unbound chain SkirtRibbon", "trim"),
    ("No weighted target LeftBackSkirt1_S", "ruffle"),
    ("Cross-digit weight on ", "web"),
    ("lost limb or finger", "gloves"),
    ("coincident arm vertices separated", "sleeves"),
    ("skirt enters 40 mm thigh axis probe", "hem"),
)


def reason(message):
    return next((code for prefix, code in _ISSUES if prefix in message), None)


def log_cause(work):
    """Keep the actual verifier error ahead of long command lines and stdout."""
    for path in sorted(work.glob("*/verification/errors.log")):
        lines = path.read_text("utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            if line.strip():
                return line.strip()[:240]
    return ""


class _Selected:
    def __init__(self, original, objects):
        self._original, self.objects = original, objects

    def __getattr__(self, attr):
        return getattr(self._original, attr)


def _switch_exclusions(env, audit, modules=None):
    """Choose the prefab's first outfit state and retain all shared geometry.

    For a direct SCSP look, never concatenate mutually exclusive hairstyles,
    hats, shoes, wet/dry coats or colour variants. Leave unrelated, optional
    props and texture-only controls alone.
    """
    excluded = set()
    selected = set(modules or ())
    plan = {}
    for obj in env.objects:
        if obj.type.name != "MonoBehaviour":
            continue
        owner = obj.assets_file
        refs = {Path(p).stem.casefold() for p in owner.container if p.lower().endswith(".prefab")}
        if selected:
            if not refs & selected:
                continue
            # Skip unrelated scripts without resolving their dependencies.
            node = getattr(getattr(obj, "serialized_type", None), "node", None)
            if node and not any(t.m_Name == "switchUnitData" for t in node.m_Children):
                continue
        elif not any(p.startswith("m_dress_") for p in refs):
            continue
        script = obj.read().m_Script
        if not script.path_id or script.read().m_ClassName != "SwitchModel":
            continue
        data = obj.read_typetree()
        control = data.get("switchID", "")
        if not data.get("m_Enabled") or data.get("switchMaterialRenderer") or data.get("texture"):
            continue
        if selected:
            if control not in {"", "Shoes", "Swimsuit", "NightP_hair", "Utakat_Paleo", "HandsGlobes",
                               "VOYGER01", "VOYGER02", "VOYGER03", "219_OverLH"}:
                continue
        elif control != "VOYGER01":
            continue
        states = data["switchUnitData"]
        if len(states) < 2 or not states[0].get("listMesh") or not any(
                s.get("listMesh") for s in states[1:]):
            continue
        # A prefab may have an empty controller beside the populated one
        # (2675 has two Shoes controllers). A Unity null PPtr is (0, 0).
        # Do not skip missing assets or a partially resolved switch.
        if all(ref["m_FileID"] == ref["m_PathID"] == 0
               for state in states for ref in state["listMesh"]):
            continue
        ids = []
        names = set()
        for state in states:
            group = set()
            for ref in state["listMesh"]:
                if ref["m_FileID"] or ref["m_PathID"] not in owner.objects:
                    raise ValueError("Unresolved outfit switch reference")
                item = owner.objects[ref["m_PathID"]]
                if item.type.name != "GameObject":
                    raise ValueError("Unknown outfit switch type")
                if not control:
                    names.add(item.read().m_Name.casefold())
                group.add((owner.name, item.path_id))
            ids.append(group)
        if not control and not ("roomshoes" in names and names & {"shoes", "shose"}):
            continue
        inactive = set.union(*ids[1:]) - ids[0]
        if not inactive:
            continue
        excluded.update(inactive)
        info = {"name": control or "Shoes", "index": 0, "states": len(ids)}
        if selected:
            plan[min(refs & selected)] = dict(info, hidden=len(inactive))
        else:
            audit["switch"] = info
    if plan:
        audit["outfitStates"] = plan
    return excluded


def active_state(env, modules, audit):
    """Use the same renderer list for geometry, reflection and material passes."""
    excluded = _switch_exclusions(env, audit, modules)
    if not excluded:
        return env
    return _Selected(env, [o for o in env.objects if not (
        o.type.name == "SkinnedMeshRenderer"
        and (o.assets_file.name, o.read().m_GameObject.path_id) in excluded)])


def fold_toe_tips(parts):
    """Move strong terminal weights to their actual toes before rig fitting.

    The target has no terminal joint. Its fallback would send these weights
    to the ankle even though the terminal is a child of the moving toe.
    Only the affected costume calls this, leaving weak secondary rigs intact.
    """
    import numpy as np

    plans = []
    for _, part, *_ in parts:
        names = [b[0] for b in part["b"]]
        indices, weights = np.asarray(part["i"]), np.asarray(part["w"])
        for side in ("Left", "Right"):
            toe, tip = side + "Toe", side + "Toe_null"
            if tip not in names:
                continue
            index = names.index(tip)
            used = (indices == index) & (weights > 0)
            if not used.any() or weights[used].max() < .25:
                continue
            if names.count(tip) != 1 or names.count(toe) != 1 or part["b"][index][1] != toe:
                raise ValueError("Ambiguous terminal toe binding")
            plans.append((part, index, names.index(toe), np.flatnonzero(used.any(axis=1))))
    count = 0
    for part, src, dst, rows in plans:
        ii, ww = np.array(part["i"], copy=True), np.array(part["w"], copy=True)
        for row in rows:
            # A source vertex can already have a nonzero parent influence.
            # Coalesce the two before export so no repeated joint survives.
            influence = {}
            for joint, weight in zip(ii[row], ww[row]):
                if weight > 0:
                    key = dst if joint == src else int(joint)
                    influence[key] = influence.get(key, 0.) + float(weight)
            ii[row] = 0
            ww[row] = 0
            for j, (joint, weight) in enumerate(sorted(influence.items(), key=lambda p: -p[1])):
                ii[row, j], ww[row, j] = joint, weight
        part["i"], part["w"] = ii, ww
        count += len(rows)
    return count


def shoe_reference(env, active):
    """Read skinning only from the switched-off pair on the very same dress."""
    from UnityPy.helpers.MeshHelper import MeshHandler
    from source_skin import resolve_skin
    from actors_rig import binding

    visible = {(o.assets_file.name, o.path_id) for o in active.objects if o.type.name == "SkinnedMeshRenderer"}
    boots, indoor = [], []
    for obj in env.objects:
        if obj.type.name != "SkinnedMeshRenderer":
            continue
        skin = obj.read()
        key = obj.assets_file.name, obj.path_id
        label = skin.m_GameObject.read().m_Name.casefold()
        if label in ("shoes", "shose") and key in visible:
            boots.append(key[0])
        if label == "roomshoes" and key not in visible:
            indoor.append((key[0], skin))
    if len(boots) != 1 or len(indoor) != 1 or boots[0] != indoor[0][0]:
        raise ValueError("No unique matching shoe reference")
    skin = indoor[0][1]
    mesh = skin.m_Mesh.read()
    data = MeshHandler(mesh)
    data.process()
    bones = binding(skin, mesh)
    indices, weights = resolve_skin(data, len(bones), mesh.m_Name)
    return dict(b=bones, i=indices, w=weights, v=data.m_Vertices)


def bind_stage_shoes(parts, source):
    """Repair a rejected boot mesh whose soles are bound entirely to the shins.

    Use the alternate shoes to verify joint placement and spatial coverage.
    Rebuild the ankle and toe blend in rest space. Preserve the stage shoe
    geometry, UVs, materials, knee seam and weights above the blend.
    """
    import numpy as np

    candidates = [p for name, p, *_ in parts if name.casefold() in ("shoes", "shose")]
    if len(candidates) != 1 or not source:
        raise ValueError("Expected one pair of stage shoes")
    p = candidates[0]
    names = [x[0] for x in p["b"]]
    if (names != [x[0] for x in source["b"]]
            or not np.allclose([x[2] for x in p["b"]], [x[2] for x in source["b"]], atol=1.e-5, rtol=0)):
        raise ValueError("Incompatible shoe reference skeleton")
    v, ref = np.asarray(p["v"]), np.asarray(source["v"])
    weights, indices = np.asarray(p["w"]).copy(), np.asarray(p["i"]).copy()
    rw, ri = np.asarray(source["w"]), np.asarray(source["i"])
    if (not np.isfinite(v).all() or not np.isfinite(ref).all() or not np.isfinite(rw).all()
            or not np.isfinite(weights).all() or np.any(rw < 0) or np.any(weights < 0)):
        raise ValueError("Invalid shoe geometry or weights")
    changed = {}
    def smooth(t):
        t = np.clip(t, 0., 1.)
        return t * t * (3. - 2. * t)

    for side in ("Left", "Right"):
        labels = [side + suffix for suffix in ("Leg", "Foot", "Toe")]
        if any(names.count(label) != 1 for label in labels):
            raise ValueError("Ambiguous shoe joints")
        joints = [names.index(label) for label in labels]
        leg, foot, toe = joints
        ankle = np.linalg.inv(p["b"][foot][2])[:3, 3]
        knee = np.linalg.inv(p["b"][leg][2])[:3, 3]
        length = knee[1] - ankle[1]
        if length <= 0 or not np.isfinite(length):
            raise ValueError("Unexpected shoe axes")
        pivot = np.linalg.inv(p["b"][toe][2])[:3, 3]
        if not np.isfinite(pivot).all() or pivot[2] <= ankle[2]:
            raise ValueError("Unexpected toe direction")
        high = ankle[1] + length * .414
        rows = np.flatnonzero((v[:, 1] < high) & ((indices == leg) & (weights > .95)).any(axis=1))
        if (len(rows) < 32 or np.any(np.isin(indices, [foot, toe]) & (weights > .05))
                or np.any((weights[rows] > 0) & ~np.isin(indices[rows], joints))):
            raise ValueError("Not the missing ankle binding case")
        blend = np.stack([(rw * (ri == j)).sum(axis=1) for j in joints], axis=1)
        usable = (blend.sum(axis=1) > .999) & (ref[:, 1] < high + length * .1)
        ref_pos, ref_weights = ref[usable], blend[usable]
        if len(ref_pos) < 32 or ref_weights[:, 1].max() < .8 or ref_weights[:, 2].max() < .5:
            raise ValueError("No complete foot in the alternative shoe")
        # Nearest-surface skinning gives discontinuous gradients between the
        # tongue, ankle and boot shaft. Share one continuous field across UV
        # seams and layers. All distances scale with the bind-pose shin.
        for offset in range(0, len(rows), 128):
            batch = rows[offset:offset + 128]
            diff = (v[batch, None, :] - ref_pos) / length
            distance = np.einsum("ijk,ijk->ij", diff, diff)
            nearest = distance.min(axis=1, keepdims=True)
            if nearest.max() > .21 ** 2:
                raise ValueError("Stage shoes are outside reference coverage")
            y = (v[batch, 1] - ankle[1]) / length
            forward = (v[batch, 2] - ankle[2]) / length
            rise = .21 * np.clip(forward, 0., 1.)
            support = 1. - smooth((y + .22 - rise) / (.22 + .414 - rise))
            tip = .70 * smooth(.5 + (v[batch, 2] - pivot[2]) / (.38 * length))
            tip *= 1. - smooth((y + .02) / .35)
            mix = np.stack([1. - support, support * (1. - tip), support * tip], axis=1)
            order = np.argsort(-mix, axis=1)
            weights[batch] = 0
            indices[batch] = 0
            weights[batch, :3] = np.take_along_axis(mix, order, axis=1)
            indices[batch, :3] = np.asarray(joints)[order]
        sole = rows[v[rows, 1] < ankle[1] - length * .15]
        support = np.isin(indices[sole], [foot, toe])
        if len(sole) < 10 or np.mean((support * weights[sole]).sum(axis=1)) < .9:
            raise ValueError("Unstable sole after fitting")
        changed[side] = len(rows)
    p["i"], p["w"] = indices, weights
    return changed


def _reference_files(groups, modules):
    """Resolve bundles that also contain a complete reference outfit or hair rig.

    Each group holds the owning prefab names and all its rendered mesh keys.
    Never infer ownership merely from a shared texture or renderer name.
    """
    selected = set(modules)
    dresses = {s for s in selected if s.startswith("m_dress_")}
    if len(dresses) != 1:
        return set()

    def torso(keys):
        return any(k[0].startswith("bodyskin") or k[0] in ("body", "m_body") for k in keys)

    def complete_hair(keys):
        names = {item[0] for item in keys}
        return {"fronthair", "backhair"} <= names

    has_dress = False
    styles = {s for s in selected if s.startswith("m_hair_")}
    has_hair = len(styles) == 1 and any(
        refs & styles and complete_hair(keys) for refs, keys in groups.values())
    owned = []
    for refs, keys in groups.values():
        if refs & dresses and torso(keys):
            has_dress = True
            owned.append(Counter(keys))
        elif any(s.startswith(("m_hair_", "m_acce_")) for s in refs & selected):
            owned.append(Counter(keys))
    hidden = set()
    for origin, (refs, keys) in groups.items():
        if refs & selected or not keys:
            continue
        if (has_dress and refs and all(s.startswith("m_dress_") for s in refs) and torso(keys)):
            hidden.add(origin)
        elif (has_hair and refs and all(s.startswith("m_hair_") for s in refs) and complete_hair(keys)):
            # Some dependencies include an entire second prefab sharing a
            # material. A lone extra lock or an unlabelled rig is ambiguous.
            hidden.add(origin)
        elif not refs and Counter(keys) in owned:
            hidden.add(origin)
    return hidden


def _surface_key(mesh):
    """Geometry identity across unlabelled recolour references, ignoring their materials."""
    from hashlib import sha256
    import numpy as np
    from source_job import MeshHandler
    handler = MeshHandler(mesh)
    handler.process()
    xyz = np.asarray(handler.m_Vertices, dtype="<f4")
    digest = sha256(xyz.tobytes())
    for sub in handler.get_triangles():
        tri = np.asarray(sub, dtype="<i4").reshape(-1, 3)
        digest.update(len(tri).to_bytes(8, "little"))
        digest.update(tri.tobytes())
    return mesh.m_Name.split("(")[0].casefold(), len(xyz), digest.digest()


def selected_rigs(env, modules, audit):
    """Remove reference renderers on the job's private UnityPy view only."""
    objects = list(env.objects)
    groups = {}
    renderers = {}
    for obj in objects:
        if obj.type.name != "SkinnedMeshRenderer":
            continue
        owner = obj.assets_file
        if owner.name not in groups:
            refs = {Path(p).stem.casefold() for p in owner.container if p.lower().endswith(".prefab")}
            groups[owner.name] = (refs, [])
        renderers.setdefault(owner.name, []).append(obj)
    if all(refs and refs.intersection(modules) for refs, _ in groups.values()):
        return env
    for owner, instances in renderers.items():
        for obj in instances:
            skin = obj.read()
            mesh = skin.m_Mesh.read()
            mats = tuple(m.read().m_Name.casefold() for m in skin.m_Materials[:len(mesh.m_SubMeshes)])
            if mats and mats[0] != "lit":
                groups[owner][1].append(_surface_key(mesh))
    hidden = _reference_files(groups, modules)
    if not hidden:
        return env
    audit["referenceRenderers"] = sum(len(renderers[owner]) for owner in hidden)
    return _Selected(env, [o for o in objects if not (
        o.type.name == "SkinnedMeshRenderer" and o.assets_file.name in hidden)])


def select_renderers(env, modules, fixes, audit):
    """Do not load an accessory's duplicate reference rig over the actual head."""
    if not ({"panels", "prefab"} & fixes):
        return env
    excluded = _switch_exclusions(env, audit) if "panels" in fixes else set()
    owned, candidates, hidden = {}, [], set()
    objects = list(env.objects)
    selected = set(modules)
    for obj in objects:
        if obj.type.name != "SkinnedMeshRenderer":
            continue
        skin = obj.read()
        if (obj.assets_file.name, skin.m_GameObject.path_id) in excluded:
            hidden.add((obj.assets_file.name, obj.path_id))
            continue
        refs = {Path(p).stem.lower() for p in obj.assets_file.container if p.lower().endswith(".prefab")}
        mesh = skin.m_Mesh.read()
        mats = tuple(m.read().m_Name.casefold() for m in skin.m_Materials[:len(mesh.m_SubMeshes)])
        if not mats or mats[0] == "lit":
            continue
        key = mesh.m_Name.split("(")[0].casefold(), mats
        if refs & selected:
            owned.setdefault(key, []).append(mesh)
        elif not refs:
            candidates.append((obj, key, mesh))
    # A repeated material on two different ribbons, badges or hair locks
    # is normal. Avoid decoding mesh buffers except for actual collisions.
    fingerprints = {}
    for obj, key, mesh in candidates:
        if key not in owned:
            continue
        if key not in fingerprints:
            fingerprints[key] = {_surface_key(m) for m in owned[key]}
        if _surface_key(mesh) in fingerprints[key]:
            hidden.add((obj.assets_file.name, obj.path_id))
    if not hidden:
        return env
    audit["excludedRenderers"] = len(hidden)
    return _Selected(env, [o for o in objects if (o.assets_file.name, o.path_id) not in hidden])


def label(name, materials, fixes):
    if not materials:
        return None
    labels = [mat.m_Name.casefold() for mat in materials]
    # An emissive pass has its own atlas, not the main strand reflection map.
    # Keep all geometry, controls and skinning. Use the same label for .scsp.
    if "emission" in fixes and all(m.startswith("m_hair_") and "_bloom" in m for m in labels):
        return "emission_" + re.sub("hair", "strand", name, flags=re.I)
    if ("neck" in fixes and name.casefold() in {"body_bs_b", "skin_bs_b"}
            and all("_skin_" in m for m in labels)):
        return "bodyskin_" + name
    return None


def pivot_matrix(env, mesh_ids):
    """Find the hair root in the bind pose of the selected front meshes."""
    import numpy as np
    found = []
    for obj in env.objects:
        if obj.type.name != "SkinnedMeshRenderer":
            continue
        skin = obj.read()
        if skin.m_Mesh.path_id not in mesh_ids:
            continue
        for bone, m in zip(skin.m_Bones, skin.m_Mesh.read().m_BindPose):
            if bone.read().m_GameObject.read().m_Name == "HAIR":
                found.append(np.linalg.inv([[getattr(m, f"e{i}{j}") for j in range(4)] for i in range(4)]))
    if not found or not all(np.allclose(x, found[0], atol=.0001, rtol=0) for x in found):
        raise ValueError("No common hair bind pivot")
    return found[0]


def controller_space(center, fixes, audit, get_pivot):
    """Transform a local controller offset once, including radius overrides."""
    if "pivot" in fixes and sum(v * v for v in center) < .16:
        point = tuple(map(float, (get_pivot() @ [*center, 1.])[:3]))
        if not all(math.isfinite(x) for x in point):
            raise ValueError("Invalid SCSP hair bind point")
        audit["centerSource"] = "hairBind"
        return point
    return center


def reflection(center, radius, meshes, controller, fixes, audit):
    """Adapt the lighting sphere only. Never replace strands or their UVs."""
    import numpy as np
    if not {"cap", "pivot", "crown"} & fixes:
        return center, radius
    points = np.concatenate([np.asarray(meshes[k], dtype=float)[:, 4:7] for k in ("frontHair", "backHair")])
    if not np.isfinite(points).all() or not .02 < radius < .4:
        raise ValueError("Invalid SCSP crown geometry")
    top = float(points[:, 1].max())
    x, y, z = map(float, center)
    if "pivot" in fixes:
        x, y, z = map(float, controller())
        audit.setdefault("centerSource", "prefab")
        if not top - 1.8 * radius <= y <= top:
            raise ValueError("Reflection pivot outside the hair prefab")
    if "cap" in fixes and top - radius * .85 < y <= top + radius * .25:
        # The upper hair under a hood is actually cropped. Anchor the band
        # to the remaining surface, leaving the hat's own material alone.
        y = top - radius * .85
        audit["centerSource"] = "croppedCrown"
    if "crown" in fixes:
        # Leave a small lighting envelope for hair deflected by the shoulder
        # fit. Sample only the upper crown, not a long ponytail or its ribbon.
        crown = points[points[:, 1] >= y]
        if len(crown) >= 16:
            span = float(np.quantile(np.linalg.norm(crown - (x, y, z), axis=1), .99))
            if .85 * radius <= span <= 1.25 * radius:
                radius = min(1.1 * radius, max(radius, span) + .004)
    audit["reflection"] = {"center": [x, y, z], "radius": float(radius)}
    return (x, y, z), radius


def _join_jaw(parts):
    """Snap only sub-2.5 mm points to the corresponding underside of the jaw."""
    import numpy as np
    faces = [part for name, part, *_ in parts if name.casefold() == "face"]
    if len(faces) != 1:
        return 0
    fp = faces[0]
    v, normal = np.asarray(fp["v"]), np.asarray(fp["normals"])
    face = v[(normal[:, 1] < -.55) & (v[:, 2] >= 0)]
    if not len(face):
        return 0
    joined = 0
    for name, p, *_ in parts:
        if not name.lower().startswith(("body", "skin")):
            continue
        vertices = np.asarray(p["v"], dtype=float)
        ids = np.flatnonzero((vertices[:, 1] > face[:, 1].min() - .003) & (vertices[:, 2] >= -.0001))
        for a in range(0, len(ids), 512):
            rows = ids[a:a + 512]
            dist = np.linalg.norm(vertices[rows, None] - face[None], axis=2)
            near = dist.min(axis=1) < .0025
            vertices[rows[near]] = face[dist.argmin(axis=1)[near]]
            joined += int(near.sum())
        p["v"] = vertices
    return joined


def _collapse(p, aliases):
    """Merge bone influences into their actual parent, conserving weight."""
    import numpy as np
    names = [b[0] for b in p["b"]]
    dest = np.asarray([names.index(aliases[x]) if x in aliases else i for i, x in enumerate(names)])
    ids = dest[np.asarray(p["i"], dtype=int)]
    weights = np.array(p["w"], dtype=float, copy=True)
    for j in range(1, ids.shape[1]):
        for k in range(j):
            same = ids[:, j] == ids[:, k]
            weights[same, k] += weights[same, j]
            weights[same, j] = 0.
    order = np.argsort(-weights, axis=1, kind="stable")
    p["i"] = np.take_along_axis(ids, order, axis=1)
    p["w"] = np.take_along_axis(weights, order, axis=1)


def _chains(parts, fixes, audit):
    import numpy as np
    if not {"ruffle", "nape", "trim"} & fixes:
        return
    names = {}
    if "nape" in fixes:
        # A short lock left of the nape has no motion on the central long
        # ponytail driver. Retain its source pivot and use the short left chain.
        for name, p, *_ in parts:
            if name.casefold() != "backhair3":
                continue
            for i, (bone, _, _) in enumerate(p["b"]):
                if bone != "HAIR_Back_L_A0":
                    continue
                rows = ((np.asarray(p["i"]) == i) & (np.asarray(p["w"]) > 0)).any(axis=1)
                v = np.asarray(p["v"])[rows]
                if len(v) and v[:, 0].max() < 0 and v[:, 2].max() < 0 and np.ptp(v[:, 1]) < .05:
                    names[bone] = "LeftBackDHair1_S"
    if "trim" in fixes:
        # Skirt ribbons are sewn to a moving skirt panel. Route them through
        # the panel solver instead of the cape/waist ribbon solver.
        for _, p, *_ in parts:
            for bone, _, _ in p["b"]:
                if bone.casefold().startswith("skirtribbon"):
                    names[bone] = "SkirtTrim" + bone[len("SkirtRibbon"):]
    for _, p, *_ in parts:
        if "ruffle" in fixes:
            # SCSP also uses skirt_* on blouse ruffles parented to Spine2.
            parents = {x: y for x, y, _ in p["b"]}
            collapse = {}
            for bone in parents:
                key = bone
                for _ in range(16):
                    if not key.lower().startswith("skirt_"):
                        break
                    key = parents.get(key, "")
                if bone != key and key == "Spine2" and key in parents:
                    collapse[bone] = key
            if collapse:
                _collapse(p, collapse)
                audit["bodiceParent"] = "Spine2"
        if names:
            ids = {b[0] for b in p["b"]}
            if ids.intersection(names.values()):
                raise ValueError("Ambiguous secondary bone label")
            p["b"] = [(names.get(x, x), names.get(y, y), b) for x, y, b in p["b"]]
    if names:
        audit["secondary"] = names


def _panels(parts):
    """Separate a one-material full-height dress at the spine for normal fitting.

    Keep the identical set of triangles, common vertices, winding, texture
    and renderer name. Both material slots bind to the same original plane.
    """
    import numpy as np
    for i, (name, p, mat, tex, shapes) in enumerate(parts):
        if name.casefold() != "dress" or len(tex) != 1 or len(p["f"]) != 1:
            continue
        spine = [np.linalg.inv(m)[1, 3] for bone, _, m in p["b"] if bone == "Spine1"]
        if len(spine) != 1:
            continue
        faces = np.asarray(p["f"][0], dtype=int).reshape(-1, 3)
        below = np.asarray(p["v"])[faces, 1].mean(axis=1) < spine[0]
        if min(int(below.sum()), int((~below).sum())) < 400:
            continue
        p["f"] = [faces[below], faces[~below]]
        parts[i] = (name, p, mat, [tex[0], tex[0]], shapes)
        return True
    return False


def prepare(parts, fixes, audit, reference=None):
    if "jaw" in fixes:
        audit["jawVertices"] = _join_jaw(parts)
    if "panels" in fixes and _panels(parts):
        audit["dressPanels"] = 2
    _chains(parts, fixes, audit)
    if "gloves" in fixes:
        _gloves(parts, reference or {}, audit)
    if "web" in fixes:
        audit["gloveWeb"] = _web(parts)
    if {"sleeves", "web"} & fixes:
        audit["handSeams"] = _seams(parts, "palm" in fixes)
    if "hem" in fixes:
        _lining(parts, audit)
    return parts


_FINGER = re.compile(r"(Left|Right)Hand(Thumb|Index|Middle|Ring|Pinky)([123])$")


def _seams(parts, anchor_web=False):
    """Weld physical seams only. UV splits, normals and separate meshes stay intact."""
    import numpy as np
    from collections import defaultdict

    groups = defaultdict(list)
    for name, p, basis, _, _ in parts:
        bones = {x: i for i, (x, _, _) in enumerate(p["b"])}
        if not any(_FINGER.match(x) for x in bones) or len(bones) != len(p["b"]):
            continue
        if not np.allclose(basis, np.eye(4), atol=1.e-6, rtol=0):
            continue
        for attr, dtype in (("v", float), ("i", int), ("w", float)):
            p[attr] = np.asarray(p[attr], dtype=dtype)
        v = p["v"]
        rows = np.flatnonzero((np.abs(v[:, 0]) > .53) & (v[:, 1] > 1.))
        cells = np.copysign(np.floor(np.abs(v[rows]) * 10000 + .5), v[rows]).astype(int)
        for i, cell in zip(rows, cells):
            weights = tuple((p["b"][j][0], w) for j, w in zip(p["i"][i], p["w"][i]) if w > 0)
            if any(_FINGER.match(x) for x, _ in weights):
                groups[tuple(cell)].append((name, p, i, weights, bones))

    def priority(item):
        name, _, i, weights, _ = item
        return "bodyskin" not in name.lower(), -max(w for _, w in weights), i

    count = 0
    for group in groups.values():
        if len(group) < 2:
            continue
        xyz = np.array([p["v"][i] for _, p, i, _, _ in group])
        if np.linalg.norm(np.ptp(xyz, axis=0)) > .00016:
            continue
        if len({(n, w) for n, _, _, w, _ in group}) == 1 and np.all(xyz == xyz[0]):
            continue
        # Do not merge two fingertips just because they touch. Adjacent
        # roots can share a web, while distal influences must agree.
        digits = {_FINGER.match(x).groups() for _, _, _, row, _ in group for x, _ in row if _FINGER.match(x)}
        if len({side for side, _, _ in digits}) != 1:
            continue
        if len({digit for _, digit, joint in digits if joint == "3"}) > 1:
            continue
        support = [{_FINGER.match(x)[2] for x, _ in row if _FINGER.match(x)}
                   for _, _, _, row, _ in group]
        if not set.intersection(*support):
            continue
        _, source, _, donor, lookup = min(group, key=priority)
        if anchor_web and len({row[0] for row in group}) > 1:
            # A shared index/middle web can otherwise be bent independently
            # by the per-mesh grip solver, even after the vertices coincide.
            roots = {_FINGER.match(x)[2] for x, w in donor
                     if w >= .25 and _FINGER.match(x) and x.endswith("1")}
            if roots == {"Index", "Middle"}:
                palm = next(iter(digits))[0] + "Hand"
                blend = dict(donor)
                blend[palm] = blend.get(palm, 0.) + 1.3
                top = sorted(blend.items(), key=lambda e: -e[1])[:4]
                total = sum(w for _, w in top)
                if palm in lookup:
                    donor = tuple((k, w / total) for k, w in top)
        if any(len(donor) > p["w"].shape[1] or any(
                k not in names or not np.allclose(source["b"][lookup[k]][2], p["b"][names[k]][2],
                                                  atol=.0002, rtol=0)
                for k, _ in donor) for _, p, _, _, names in group):
            continue
        point = xyz.mean(axis=0)
        for _, p, i, _, names in group:
            p["v"][i] = point
            p["w"][i] = 0
            p["i"][i] = 0
            for j, (bone, w) in enumerate(donor):
                p["w"][i, j], p["i"][i, j] = w, names[bone]
        count += 1
    return count


def _rim(p, shapes, inside, distance):
    """Trim buried lining triangles, interpolating all source attributes on the same edges."""
    import numpy as np
    v = np.asarray(p["v"], dtype=float)
    offsets = distance(v)
    vertices = {}

    def intersect(a, b):
        if inside[a]:
            a, b = b, a
        if offsets[a] <= 0:
            return a
        if (a, b) in vertices:
            return vertices[a, b][0]
        lo, hi = 0., 1.
        for _ in range(16):
            t = (lo + hi) * .5
            if distance(v[a] + (v[b] - v[a]) * t) < 0:
                hi = t
            else:
                lo = t
        if lo < .0001:
            return a
        slot = len(v) + len(vertices)
        vertices[a, b] = slot, lo
        return slot

    batches = []
    for sub in p["f"]:
        triangles = np.asarray(sub, dtype=int).reshape(-1, 3)
        mask = inside[triangles]
        intact = triangles[~mask.any(axis=1)]
        border = triangles[mask.any(axis=1) & ~mask.all(axis=1)]
        new = []
        for tri in border:
            polygon = []
            for a, b in zip(tri, np.roll(tri, -1)):
                if not inside[a]:
                    polygon.append(a)
                if inside[a] != inside[b]:
                    polygon.append(intersect(a, b))
            for i in range(1, len(polygon) - 1):
                face = (polygon[0], polygon[i], polygon[i + 1])
                if len(set(face)) == 3:
                    new.append(face)
        batch = np.vstack((intact, np.asarray(new, dtype=int).reshape(-1, 3)))
        if not len(batch) and len(triangles):
            raise ValueError("No exterior triangles left in skirt material")
        batches.append(batch)

    def interpolate(values):
        data = np.asarray(values, dtype=float)
        if not vertices:
            return data
        added = [data[a] + (data[b] - data[a]) * t for (a, b), (_, t) in vertices.items()]
        return np.concatenate((data, np.asarray(added)))

    used = np.unique(np.concatenate(batches))
    for attr in ("v", "normals", "uv"):
        if p.get(attr) is not None:
            p[attr] = interpolate(p[attr])[used]
    for key, val in shapes.items():
        shapes[key] = interpolate(val)[used]
    ids, wt = np.asarray(p["i"], dtype=int), np.asarray(p["w"], dtype=float)
    p["w"] = np.vstack((wt, np.zeros((len(vertices), wt.shape[1]))))
    p["i"] = np.vstack((ids, np.zeros((len(vertices), ids.shape[1]), dtype=int)))
    for (a, b), (j, t) in vertices.items():
        skin = {}
        for i, factor in ((a, 1. - t), (b, t)):
            for key, amount in zip(ids[i], wt[i]):
                skin[key] = skin.get(key, 0.) + amount * factor
        _assign(p, j, skin)
    p["i"], p["w"] = p["i"][used], p["w"][used]
    p["f"] = [np.searchsorted(used, batch) for batch in batches]
    return len(vertices)


def _lining(parts, audit):
    """Fit SCSP's closed inner skirt surfaces to the source thigh axes."""
    import numpy as np
    joints = {name: np.linalg.inv(m)[:3, 3] for _, p, *_ in parts for name, _, m in p["b"]
              if name in ("LeftUpLeg", "RightUpLeg", "LeftLeg", "RightLeg")}
    if len(joints) != 4:
        return
    # Work in the common lateral bind pose. Refuse to mirror a nonstandard leg.
    hip, knee = joints["RightUpLeg"], joints["RightLeg"]
    for left, right in ((joints["LeftUpLeg"], hip), (joints["LeftLeg"], knee)):
        if np.linalg.norm(left - right * [-1., 1., 1.]) > .002:
            return
    axis = knee - hip
    if not (.06 < hip[0] < .11 and -.45 < axis[1] < -.25):
        return

    def projection(v):
        t = (v[..., 1] - hip[1]) / axis[1]
        x = np.abs(v[..., 0]) - (hip[0] + t * axis[0])
        z = v[..., 2] - hip[2] - t * axis[2]
        return t, x, z, np.hypot(x, z)

    def distance(v):
        t, _, _, d = projection(v)
        return np.maximum.reduce((d - .051, -.32 * t, .32 * (t - 1.07)))

    for name, p, _, _, shapes in parts:
        cloth = np.array([bool(re.search("skirt|apron", x, re.I)) for x, _, _ in p["b"]])
        if not cloth.any():
            continue
        fabric = (cloth[np.asarray(p["i"], dtype=int)] * np.asarray(p["w"])).sum(axis=1)
        v = np.asarray(p["v"], dtype=float)
        inside = (distance(v) < 0) & (fabric > .25)
        if not inside.any():
            continue
        t, x, z, dist = projection(v)
        # Fitted knee cuffs need a little ease, not an opening. Leave their
        # seams connected and never move a vertex more than eight millimetres.
        if t[inside].min() > .8 and dist[inside].min() >= .036:
            adjust = inside & (dist < .044)
            delta = (.044 - dist[adjust]) / dist[adjust]
            v[adjust, 0] += np.sign(v[adjust, 0]) * x[adjust] * delta
            v[adjust, 2] += z[adjust] * delta
            p["v"] = v
            audit.setdefault("kneeEase", {})[name] = int(adjust.sum())
            continue
        if inside.mean() > .2:
            raise ValueError("Unusually large garment intersection")
        edges = _rim(p, shapes, inside, distance)
        audit.setdefault("lining", {})[name] = {"interior": int(inside.sum()), "border": edges}


def _forearm(p, direct, roll, hand):
    """Distribute twist along the forearm instead of rotating the whole elbow."""
    import numpy as np
    start = np.linalg.inv(p["b"][direct][2])[:3, 3]
    end = np.linalg.inv(p["b"][hand][2])[:3, 3]
    axis = end - start
    if not .08 < np.linalg.norm(axis) < .4:
        return 0
    mask = (p["i"] == roll) & (p["w"] > 0)
    hits = np.flatnonzero(mask.any(axis=1))
    for i in hits:
        share = np.clip((end - p["v"][i]) @ axis / (axis @ axis), .12, .88)
        w = {j: m for j, m in zip(p["i"][i], p["w"][i]) if m > 0}
        w[direct] = w[roll] * share
        w[roll] -= w[direct]
        _assign(p, i, w)
    return len(hits)


def _thumb(p, joints):
    """Taper a wide mitten's existing thumb influence over its three joints."""
    import numpy as np
    root, mid, tip = joints
    rows = np.flatnonzero(((p["i"] == root) & (p["w"] > 0)).any(axis=1))
    span = np.abs(p["v"][rows, 0])
    if len(rows) < 3 or np.ptp(span) < 1.e-5:
        return 0
    for i, t in zip(rows, (span - span.min()) / np.ptp(span)):
        w = {j: m for j, m in zip(p["i"][i], p["w"][i]) if m > 0}
        move = w[root] * .45 * t
        w[root] -= move
        w[mid] = move * (1. - t)
        w[tip] = move * t
        _assign(p, i, w)
    return len(rows)


def _covered_hand(p, side, digits, reference):
    """Drive the closed surface as cloth over the fingers, not as five exposed tips."""
    import numpy as np

    names = [b[0] for b in p["b"]]
    palm = side + "Hand"
    sign = -1 if side == "Left" else 1
    wrist = np.linalg.inv(p["b"][names.index(palm)][2])[:3, 3]
    donors = [i for i, x in enumerate(names) if re.match(r"(?:sleeve|handtop)_" + side[0] + "_", x, re.I)]
    donors.append(names.index(palm))
    hit = np.isin(p["i"], donors) & (p["w"] > 0)
    rows = np.flatnonzero(hit.any(axis=1) & (p["v"][:, 0] * sign > abs(wrist[0]) + .015))
    if len(rows) < 15:
        return None
    # Some costumes omit the unused finger clusters but ship the complete
    # reference skeleton in the same local dependency graph.
    if any(x not in names for x in digits):
        if not all(x in reference for x in [palm, *digits]):
            return None
        ref_wrist = np.linalg.inv(reference[palm][2])[:3, 3]
        if np.linalg.norm(ref_wrist - wrist) > .002:
            raise ValueError("Incompatible sleeve reference wrist")
        p["b"] = list(p["b"])
        for x in digits:
            if x not in names:
                p["b"].append(reference[x])
                names.append(x)
    joints = [names.index(x) for x in digits]
    offsets = np.array([np.linalg.inv(p["b"][j][2])[:3, 3] for j in joints]) - wrist
    offsets[:, 0] *= sign
    xyz = p["v"][rows] - wrist
    xyz[:, 0] *= sign
    reach = xyz[:, 0].max()
    if not .055 < reach < .30:
        return None
    closed = reach < .112
    if closed:
        # An authored closed grip wraps below the knuckles. Fit contact
        # points to this fist, keeping the rigid palm as its main influence.
        for d in range(5):
            section = offsets[3 * d:3 * d + 3]
            section[:, 0] = [.058, .072, .060] if d else [.018, .031, .045]
            section[:, 1] = [-.003, -.025, -.046] if d else [-.012, -.032, -.045]
            section[:, 2] = section[0, 2] * .85 if d else .034
    else:
        # The thumb lies against the inside of the cuff, not outside its envelope.
        offsets[:, 0] *= reach / .151
        offsets[:3, 2] *= np.clip(np.quantile(xyz[:, 2], .98) / max(.001, offsets[2, 2]), 0., 1.)
        offsets[:3, 0] *= 1.21
    distance = np.sum(((xyz[:, None] - offsets[None]) / [.024, .032, .013]) ** 2, axis=2)
    for local, i in enumerate(rows):
        closest = np.argsort(distance[local])[:3]
        mix = np.exp(-(distance[local, closest] - distance[local, closest].min()) * .7)
        mix /= mix.sum()
        share = (.12 if closed else .17) * np.clip((xyz[local, 0] - .015) / .04, 0, 1)
        mass = p["w"][i, hit[i]].sum() * share
        w = {j: m * (1. - share if j in donors else 1.)
             for j, m in zip(p["i"][i], p["w"][i]) if m > 0}
        w.update({joints[j]: value * mass for j, value in zip(closest, mix)})
        _assign(p, i, w)
    return "closedGrip" if closed else "longCuff"


def _gloves(parts, reference, audit):
    import numpy as np
    active = set()
    for _, p, *_ in parts:
        active.update(p["b"][i][0] for i in np.unique(np.asarray(p["i"])[np.asarray(p["w"]) > 0]))
    for side in ("Left", "Right"):
        palm, arm = side + "Hand", side + "ForeArm"
        roll = arm + "_rot"
        digits = [palm + d + str(i) for d in ("Thumb", "Index", "Middle", "Ring", "Pinky") for i in range(1, 4)]
        missing = set(digits) - active
        for _, p, *_ in parts:
            names = [x for x, _, _ in p["b"]]
            if palm not in names:
                continue
            for attr, dtype in (("v", float), ("i", int), ("w", float)):
                p[attr] = np.asarray(p[attr], dtype=dtype)
            if arm not in active and arm in names and roll in names:
                if _forearm(p, names.index(arm), names.index(roll), names.index(palm)):
                    audit[side] = "forearmTwist"
            if len(missing) == len(digits):
                mode = _covered_hand(p, side, digits, reference)
                if mode:
                    audit[side] = mode
            elif missing == set(digits[1:3]) and all(x in names for x in digits[:3]):
                if _thumb(p, [names.index(x) for x in digits[:3]]):
                    audit[side] = "mitten"


def _assign(p, i, weights):
    """Keep the strongest four influences, with unit mass."""
    selected = sorted(((w, j) for j, w in weights.items() if w > 1.e-7), reverse=True)[:4]
    if not selected:
        raise ValueError("Empty garment skin")
    p["w"][i] = 0.
    p["i"][i] = 0
    total = sum(w for w, _ in selected)
    for k, (w, j) in enumerate(selected):
        p["w"][i, k], p["i"][i, k] = w / total, j


def _web(parts):
    """A fingerless glove bridges the base of the ring and little finger."""
    import numpy as np
    count = 0
    for _, p, *_ in parts:
        names = [x for x, _, _ in p["b"]]
        for side in ("Left", "Right"):
            palm = side + "Hand"
            if not all(palm + suffix in names for suffix in ("", "Pinky1", "Ring1")):
                continue
            p["w"], p["i"] = np.asarray(p["w"], dtype=float), np.asarray(p["i"], dtype=int)
            pinky, ring = names.index(palm + "Pinky1"), names.index(palm + "Ring1")
            lead = p["i"][np.arange(len(p["i"])), p["w"].argmax(axis=1)]
            faces = np.concatenate(p["f"])
            shared = faces[(lead[faces] == pinky).any(axis=1) & (lead[faces] == ring).any(axis=1)]
            for i in np.unique(shared):
                if lead[i] in (pinky, ring):
                    skin = {j: w * .65 for j, w in zip(p["i"][i], p["w"][i]) if w > 0}
                    joint = names.index(palm)
                    skin[joint] = skin.get(joint, 0.) + .35
                    _assign(p, i, skin)
                    count += 1
    return count
