"""Keep the selected SCSP head and the outfit connected during LIVE assembly.

The game assembles even a single full look from independently fitted sections.
A high collar can expose two neck boundaries to the fitter. Work only on the
conversion's private mesh copies. Keep the original texture, UVs and animation.
"""
from __future__ import annotations

import re


def _loops(part, center, limit=.055):
    """Walk oriented boundary edges, joining coincident UV splits by position."""
    import numpy as np

    v = np.asarray(part["v"], dtype=float)
    tris = np.vstack([np.asarray(f, dtype=int).reshape(-1, 3) for f in part["f"]])
    near = np.all(abs(v - center) < limit + .02, axis=1)
    tris = tris[near[tris].any(axis=1)]
    if not len(tris):
        return
    _, pick, point = np.unique(np.rint(v * 1.e5).astype(int), axis=0, return_inverse=True, return_index=True)
    point = point.ravel()
    edges = np.stack((tris.ravel(), np.roll(tris, -1, axis=1).ravel()), axis=1)
    pairs = point[edges]
    _, first, count = np.unique(np.sort(pairs, axis=1), axis=0, return_index=True, return_counts=True)
    forward, duplicate = {}, set()
    for a, b in pairs[first[count == 1]].tolist():
        if a in forward:
            duplicate.add(a)
        forward[a] = b
    visited = set()
    for start in forward:
        chain, cur = [], start
        while cur not in visited and cur in forward and cur not in duplicate and len(chain) < 64:
            visited.add(cur)
            chain.append(cur)
            cur = forward[cur]
            if cur != start:
                continue
            ix = pick[chain]
            points = v[ix] - center
            if (len(ix) >= 6 and np.abs(points).max() < limit and points[:, 0].min() < -.012
                    and points[:, 0].max() > .012 and points[:, 2].min() < -.009 and points[:, 2].max() > .009):
                yield ix, point
            break


def _seal(part, shapes, ids):
    """Close the internal edge underneath a collar, retaining the outside wall."""
    import numpy as np

    if len(part["f"]) != 1:
        raise ValueError("Ambiguous neck material")
    for attr in ("v", "normals", "uv", "i", "w"):
        if part.get(attr) is not None:
            part[attr] = np.asarray(part[attr], dtype=int if attr == "i" else float)
    v = part["v"]
    mid = v[ids].mean(axis=0)
    mid[1] = v[ids, 1].min() - .003
    j = len(v)
    triangles = np.column_stack((np.roll(ids, -1), ids, np.full(len(ids), j)))
    part["f"][0] = np.vstack((np.asarray(part["f"][0]).reshape(-1, 3), triangles))
    part["v"] = np.vstack((v, mid))
    if part.get("normals") is not None:
        normal = np.cross(v[triangles[:, 0]] - mid, v[triangles[:, 1]] - mid).sum(axis=0)
        part["normals"] = np.vstack((part["normals"], normal / max(1.e-12, np.linalg.norm(normal))))
    part["uv"] = np.vstack((part["uv"], part["uv"][ids].mean(axis=0)))
    # Copy a real lower seam weight, keeping the closure attached on bends.
    anchor = ids[np.argmin(np.abs(v[ids, 0] - mid[0]))]
    for attr in ("i", "w"):
        part[attr] = np.vstack((part[attr], part[attr][anchor]))
    for key, val in shapes.items():
        shapes[key] = np.vstack((val, np.asarray(val)[ids].mean(axis=0)))


def _isolate_uniform(part, center):
    """ADEC background figures have a non-animated face painted into the dress atlas."""
    import numpy as np

    v = np.asarray(part["v"], dtype=float)
    faces = np.asarray(part["f"][0], dtype=int).reshape(-1, 3)
    # Keep whole connected pieces that reach the shoulders. Do not slice the
    # costume with a horizontal plane or accidentally cut the upper neck off.
    groups = np.arange(len(v))
    edges = np.column_stack((faces.ravel(), np.roll(faces, -1, axis=1).ravel()))
    while True:
        parent = groups.copy()
        np.minimum.at(parent, edges[:, 0], groups[edges[:, 1]])
        np.minimum.at(parent, edges[:, 1], groups[edges[:, 0]])
        parent = parent[parent]
        if np.array_equal(parent, groups):
            break
        groups = parent
    low = np.full(len(v), np.inf)
    np.minimum.at(low, groups, v[:, 1])
    keep = low[groups] < center[1] - .029
    if (keep.all() or keep.sum() < len(v) * .3 or v[keep, 1].max() > center[1] + .035
            or v[~keep, 1].max() < center[1] + .12):
        raise ValueError("Unrecognized integrated background model")
    faces = faces[keep[faces].all(axis=1)]
    used = np.unique(faces)
    part["f"] = [np.searchsorted(used, faces)]
    for attr in ("v", "normals", "uv", "i", "w"):
        if part.get(attr) is not None:
            part[attr] = np.asarray(part[attr])[used].copy()


def _bridge(part, ids, point, target):
    """Subdivide the low-poly neck's existing upper edges to the selected face rim."""
    import numpy as np

    v = np.asarray(part["v"], dtype=float).copy()
    dist = np.linalg.norm(v[ids, None] - target[None], axis=2)
    best = dist.argmin(axis=1)
    if len(set(best)) != len(ids) or dist.min(axis=1).max() > .012:
        raise ValueError("Incompatible low-poly neck")
    n = len(target)
    direction = 1 if ((np.roll(best, -1) - best) % n).sum() == n else -1
    if ((direction * (np.roll(best, -1) - best)) % n).sum() != n:
        raise ValueError("Non-monotone face boundary")
    head = next(i for i, row in enumerate(part["b"]) if row[0] == "Head")
    links = {}
    for i, j in enumerate(ids):
        a, b = best[i], best[(i + 1) % len(best)]
        links[point[j], point[ids[(i + 1) % len(ids)]]] = (a, (direction * (b - a)) % n)
        rows = point == point[j]
        v[rows] = target[a]
        part["i"][rows], part["w"][rows] = 0, 0.
        part["i"][rows, 0], part["w"][rows, 0] = head, 1.
    triangles, add = [], []
    for face in part["f"][0]:
        for x, y, z in (face, np.roll(face, 1), np.roll(face, 2)):
            seg = links.get((point[x], point[y]))
            if seg is None:
                continue
            a, steps = seg
            last = x
            for j in range(1, steps):
                index = len(v) + len(add)
                add.append((x, y, j / steps, (a + j * direction) % n))
                triangles.append((last, index, z))
                last = index
            triangles.append((last, y, z))
            break
        else:
            triangles.append(face)
    if len(add) + len(ids) != n:
        raise ValueError("Incomplete uniform neckline")
    part["f"] = [np.asarray(triangles, dtype=int)]
    part["v"] = np.vstack((v, [target[k] for _, _, _, k in add]))
    for attr in ("uv", "normals"):
        if part.get(attr) is not None:
            old = part[attr]
            part[attr] = np.vstack((old, [old[x] * (1 - t) + old[y] * t for x, y, t, _ in add]))
    for attr in ("i", "w"):
        part[attr] = np.vstack((part[attr], part[attr][[x for x, *_ in add]]))


def fit(parts, audit):
    import numpy as np

    faces = [p for name, p, *_ in parts if name.casefold() == "face"]
    if len(faces) != 1:
        return
    face = faces[0]
    bind = next((m for name, _, m in face["b"] if name == "Head"), None)
    if bind is None:
        return
    center = np.linalg.inv(bind)[:3, 3]
    rims = [np.asarray(face["v"])[idx] for idx, _ in _loops(face, center) if len(idx) == 14]
    if len(rims) != 1:
        return
    target = rims[0]
    for name, p, basis, textures, shapes in parts:
        if not np.allclose(basis, np.eye(4), atol=1.e-6, rtol=0):
            continue
        if (name.lower() == "body" and len(textures) == 1 and not shapes and len(p["f"]) == 1
                and re.fullmatch(r"dress_\d{4}_adec\d{2}_00_col", textures[0], re.I)
                and any(x == "HAIR" for x, _, _ in p["b"])):
            _isolate_uniform(p, center)
            coarse = [(ix, point) for ix, point in _loops(p, center) if len(ix) == 6]
            if len(coarse) != 1:
                raise ValueError("Missing low-poly neck")
            _bridge(p, *coarse[0], target)
            audit["uniform"] = "mannequin"
            continue
        if not name.casefold().startswith("bodyskin") or not any("bodyskin" in t.lower() for t in textures):
            continue
        neck = [j for j, (b, _, _) in enumerate(p["b"]) if b in ("Head", "Neck")]
        if not neck:
            continue
        v = np.asarray(p["v"], dtype=float)
        weights = (np.asarray(p["w"]) * np.isin(p["i"], neck)).sum(axis=1)
        # Align the existing upper edge before appending any lower vertices.
        for ix, point in sorted(_loops(p, center), key=lambda pair: len(pair[0]) != len(target)):
            if len(ix) == len(target):
                dist = np.linalg.norm(v[ix, None] - target[None], axis=2)
                best = dist.argmin(axis=1)
                gap = dist.min(axis=1).max()
                if len(set(best)) == len(ix) and .00012 < gap < .0025:
                    for i, j in zip(ix, best):
                        v[point == point[i]] = target[j]
                    p["v"] = v
                    audit["neckGapMm"] = round(float(gap * 1000), 4)
                continue
            # Use only compact, neck-weighted lower rings hidden by clothing.
            # A wide shoulder opening, separate decoration or jaw is left alone.
            local = v[ix] - center
            if (len(ix) >= 16 and weights[ix].min() >= .55 and local[:, 1].min() > -.042
                    and v[ix, 1].mean() < target[:, 1].mean() - .004
                    and np.abs(local[:, 0]).max() < .042 and np.abs(local[:, 2]).max() < .047):
                _seal(p, shapes, ix)
                audit.setdefault("collarEdges", []).append(len(ix))


def primary_strand(parts, audit):
    """CPU reflection chooses the first hair texture. Keep ornaments after the main strands."""
    index = next((i for i, (name, _, _, tex, _) in enumerate(parts)
                  if name.casefold().startswith(("fronthair", "backhair", "sidehair"))
                  and tex and re.match(r"\d+_hair_", tex[0], re.I)), None)
    if index is None or index == 0:
        return
    for i, (name, _, _, textures, _) in enumerate(parts[:index]):
        if name.lower().startswith("emission_") or any(
                t.lower().startswith(("acce_4", "ornament_hair_")) for t in textures):
            parts.insert(i, parts.pop(index))
            audit["firstStrand"] = parts[i][0]
            return
