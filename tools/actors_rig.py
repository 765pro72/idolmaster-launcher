"""Geometry checks for SCSP garments whose renderer has a local rest pose.

Use the reference BodySkin attached to that same prefab. Only realign when
the materially weighted joints agree on the same rigid transformation.
Never fit a piece by bounding box, change the author's weights, or remap
a different character's bind poses.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import os
import re
import sys

from actors_import import atomic_json, load


def renderer_matrix(skin):
    """Accumulate a standalone accessory's TRS through its prefab root.

    A centimeters-to-meters correction and its counter-translation can sit
    on separate ancestors. Applying only the final TRS puts the piece at
    waist height. Leave a net identity completely untouched.
    """
    import numpy as np
    tr = skin.m_GameObject.read().m_Component[0].component.read()
    result = np.eye(4)
    for _ in range(32):
        p, s, q = tr.m_LocalPosition, tr.m_LocalScale, tr.m_LocalRotation
        x, y, z, w = q.x, q.y, q.z, q.w
        out = np.array([[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w), p.x],
                        [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w), p.y],
                        [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y), p.z],
                        [0., 0., 0., 1.]])
        out[:3, :3] *= [s.x, s.y, s.z]
        result = out @ result
        if not tr.m_Father.path_id:
            break
        tr = tr.m_Father.read()
    else:
        raise ValueError("Invalid accessory hierarchy")
    if np.max(abs(result - np.eye(4))) < .0001:
        return None
    if not np.isfinite(result).all() or np.linalg.norm(result[:3, 3]) > 3:
        raise ValueError("Nonfinite or out-of-range accessory origin")
    scale = np.linalg.svd(result[:3, :3], compute_uv=False)
    if scale.min() < .001 or scale.max() > 101:
        raise ValueError("Unsupported accessory scale")
    return result


def repair_unused(env, source=None):
    """Resolve null slots *only* in temporary files and *only* at zero weight."""
    from UnityPy.helpers.MeshHelper import MeshHandler
    from source_skin import resolve_skin
    import numpy as np
    dirty = {}
    for obj in env.objects:
        if obj.type.name != "SkinnedMeshRenderer":
            continue
        skin = obj.read()
        empty = [i for i, ref in enumerate(skin.m_Bones) if not ref.path_id]
        if not empty:
            continue
        mesh = skin.m_Mesh.read()
        if (mesh.m_Name.casefold().endswith("_shadow") and
                all(not any(v.m_Texture.path_id for _, v in ref.read().m_SavedProperties.m_TexEnvs)
                    for ref in skin.m_Materials)):
            continue  # skipped by the exporter before skinning
        h = MeshHandler(mesh)
        h.process()
        indices, weights = resolve_skin(h, len(skin.m_Bones), mesh.m_Name)
        if np.any(np.asarray(weights)[np.isin(indices, empty)] != 0):
            raise ValueError("Weighted missing joint on " + mesh.m_Name)
        placeholder = skin.m_GameObject.read().m_Component[0].component
        skin.m_Bones = [b if b.path_id else placeholder for b in skin.m_Bones]
        skin.save()
        bundle = obj.assets_file.parent
        dirty[bundle.name] = bundle
    if source is not None:
        for name, bundle in dirty.items():
            target = (source / name).resolve(strict=True)
            if not re.fullmatch("[A-Z2-7]{26}", name) or target.parent != source.resolve():
                raise ValueError("Unexpected staged file")
            target.write_bytes(bundle.save())
    return bool(dirty)


def binding(skin, mesh):
    joints = []
    for ref, bind in zip(skin.m_Bones, mesh.m_BindPose):
        node = ref.read()
        name = node.m_GameObject.read().m_Name
        parent = node.m_Father.read().m_GameObject.read().m_Name if node.m_Father.path_id else ""
        joints.append((name, parent, [[getattr(bind, f"e{i}{j}") for j in range(4)] for i in range(4)]))
    return joints


def anchors(env):
    for obj in env.objects:
        if obj.type.name != "SkinnedMeshRenderer":
            continue
        skin = obj.read()
        mesh = skin.m_Mesh.read()
        if (mesh.m_Name.lower() == "bodyskin" and skin.m_Materials and
                skin.m_Materials[0].read().m_Name == "Lit"):
            return {k: (k, p, m) for k, p, m in binding(skin, mesh)}
    return {}


def local_to_rig(joints, reference, indices, weights):
    import numpy as np
    if not reference:
        return None
    entries = []
    mass = np.bincount(np.asarray(indices).ravel().astype(int),
                       weights=np.asarray(weights).ravel(), minlength=len(joints))
    for i, (name, _, matrix) in enumerate(joints):
        if name not in reference or mass[i] < .001:
            continue
        entries.append((mass[i], np.linalg.solve(reference[name][2], matrix)))
    if not entries:
        return None
    best = max(entries, key=lambda t: t[0])[1]
    if np.max(abs(best - np.eye(4))) < .001:
        return None
    total = sum(v for v, _ in entries)
    agreement = sum(v for v, mat in entries if np.max(abs(mat - best)) <= .002)
    # Tiny weights on an unused helper can have a completely different
    # basis. Never let such a helper determine the visible rest position.
    if (total < 1 or agreement < total * .985 or not np.isfinite(best).all()
            or abs(np.linalg.det(best[:3, :3]) - 1) > .01
            or np.max(abs(best[:3, :3].T @ best[:3, :3] - np.eye(3))) > .01
            or np.linalg.norm(best[:3, 3]) > 3):
        return None
    return best


def audit_mesh(env):
    from UnityPy.helpers.MeshHelper import MeshHandler
    from source_skin import resolve_skin
    import numpy as np

    ref = anchors(env)
    if not ref:
        return []
    changed = []
    for obj in env.objects:
        if obj.type.name != "SkinnedMeshRenderer":
            continue
        skin = obj.read()
        if not skin.m_Materials or skin.m_Materials[0].read().m_Name == "Lit":
            continue
        mesh = skin.m_Mesh.read()
        joints = binding(skin, mesh)
        if not any(k in ref and np.max(abs(np.array(ref[k][2]) - m)) > .001 for k, _, m in joints):
            continue
        h = MeshHandler(mesh)
        h.process()
        indices, weights = resolve_skin(h, len(joints), mesh.m_Name)
        if local_to_rig(joints, ref, indices, weights) is not None:
            changed.append(mesh.m_Name)
    return sorted(set(changed))


def accents(env):
    # The exchange format keys bones by name, while the source scopes them
    # by prefab. Isolate duplicated cloth chains, not shared body/hair joints.
    return sorted({x.m_Name for obj in env.objects if obj.type.name == "GameObject"
                   for x in [obj.read()] if re.match(r"^(?:Ribbon|Bow|Hat)\w*_[LRC]_", x.m_Name)})


def audit_one(item):
    import UnityPy
    from actors_wardrobe import read_asset
    module, info, folder = item
    try:
        if module.startswith("m_acce_"):
            env = UnityPy.load(read_asset(info["prefab"], folder))
            changed = [o.read().m_GameObject.read().m_Name for o in env.objects
                       if o.type.name == "SkinnedMeshRenderer" and renderer_matrix(o.read()) is not None]
        else:
            env = UnityPy.load(*(read_asset(key, folder) for key in info["bundles"]))
            # A modified UnityPy object is visible to the next reader after
            # serialization. The conversion step reloads that staged bundle
            # and also validates all of its per-mesh transformations.
            changed = ["unused-slots"] if repair_unused(env) else audit_mesh(env)
        return module, dict(prefab=info["prefab"], transforms=changed, accents=accents(env))
    except Exception as exc:
        return module, dict(prefab=info["prefab"], error=str(exc)[:160])


def audit(desktop, root, native, workers, dest):
    from actors_wardrobe import initialize
    previous = load(dest) if dest.is_file() else {}
    old = {}
    todo = []
    for module, info in sorted(native.items()):
        if not module.startswith(("m_dress_", "m_acce_")) or info["missing"]:
            continue
        known = previous.get(module)
        if (known and known.get("prefab") == info["prefab"] and "transforms" in known and "accents" in known and
                (not module.startswith("m_acce_") or known.get("hierarchy") == 2)):
            old[module] = known
        else:
            todo.append((module, info, str(root)))
    if todo:
        os.environ["OPENBLAS_NUM_THREADS"] = "1"
        print("BIND", len(todo), flush=True)
        with ProcessPoolExecutor(max_workers=workers, initializer=initialize, initargs=(desktop,)) as pool:
            for i, (module, item) in enumerate(pool.map(audit_one, todo), 1):
                if module.startswith("m_acce_"):
                    item["hierarchy"] = 2
                old[module] = item
                if i % 100 == 0:
                    print("CHECKED", i, len(todo), flush=True)
                    atomic_json(dest, old)
                if "error" in item or item["transforms"]:
                    print(module, item, flush=True)
        atomic_json(dest, old)
    return {k for k, v in old.items() if v.get("transforms")}


if __name__ == "__main__":
    from actors_scan import cache_path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--workers", type=int, default=3, choices=range(1, 13))
    options = parser.parse_args()
    folder = options.desktop.parent / "ScspIndex"
    print("Aligned", len(audit(options.desktop.resolve(), cache_path(options.cache),
                               load(folder / "model-index.json"), options.workers, folder / "bindings.json")))
