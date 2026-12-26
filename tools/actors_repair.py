"""Conservative, source-only fixes for rejected SCSP performance cards.

Every retry starts from the original modules. The installed desktop tools
still perform the complete import, replay, pose and material checks. This
module never writes to a bundle, game directory or previously accepted card.
"""
from __future__ import annotations

from pathlib import Path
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


def _switch_exclusions(env, audit):
    """Use the first authored VOYGER01 state for a static, unassigned costume."""
    excluded = set()
    for obj in env.objects:
        if obj.type.name != "MonoBehaviour":
            continue
        owner = obj.assets_file
        if not any(Path(p).stem.lower().startswith("m_dress_") for p in owner.container):
            continue
        script = obj.read().m_Script
        if not script.path_id or script.read().m_ClassName != "SwitchModel":
            continue
        data = obj.read_typetree()
        if not data.get("m_Enabled") or data.get("switchID") != "VOYGER01":
            continue
        states = data["switchUnitData"]
        if len(states) < 2 or not all(s.get("listMesh") for s in states):
            continue
        ids = []
        for state in states:
            group = set()
            for ref in state["listMesh"]:
                if ref["m_FileID"] or ref["m_PathID"] not in owner.objects:
                    raise ValueError("Unresolved outfit switch reference")
                item = owner.objects[ref["m_PathID"]]
                if item.type.name != "GameObject":
                    raise ValueError("Unknown outfit switch type")
                group.add((owner.name, item.path_id))
            ids.append(group)
        excluded.update(set.union(*ids[1:]) - ids[0])
        audit["switch"] = {"name": data["switchID"], "index": 0, "states": len(ids)}
    return excluded


def select_renderers(env, modules, fixes, audit):
    """Do not load an accessory's duplicate reference rig over the actual head."""
    if not ({"panels", "prefab"} & fixes):
        return env
    excluded = _switch_exclusions(env, audit) if "panels" in fixes else set()
    owned, candidates, hidden = set(), [], set()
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
            owned.add(key)
        elif not refs:
            candidates.append((obj, key))
    for obj, key in candidates:
        if key in owned:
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
