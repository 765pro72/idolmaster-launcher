"""SCSP stage-only surface preparation.

Operate on private export copies. The static wardrobe, source bundles, import
toolkit and installed models are never modified here.
"""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil

REVISION = "stage-surfaces-4"
_ACCESSORY = re.compile(r"acce_([0-9])[0-9]{4}_[a-z0-9_]+", re.I)
_SKIN_DETAIL = re.compile(r"\d+_face_(?!00_)[0-9]+_col", re.I)
_CLASS = {"0": "headwear", "1": "glasses", "2": "earring", "4": "headwear", "9": "facewear"}


def skin_bones(part):
    import numpy as np
    used = np.unique(np.asarray(part["i"])[np.asarray(part["w"]) > 0])
    return {part["b"][int(i)][0] for i in used}


def _identical(first, second):
    import numpy as np
    _, a, x, u, s = first
    _, b, y, v, t = second
    return (list(u) == list(v) and s.keys() == t.keys() and np.array_equal(x, y)
            and all(np.array_equal(a[k], b[k]) for k in ("v", "uv"))
            and len(a["f"]) == len(b["f"])
            and all(np.array_equal(i, j) for i, j in zip(a["f"], b["f"]))
            and all(np.array_equal(s[k], t[k]) for k in s))


def _covers(face, cavity):
    """Compare source triangles and mouth motion, independent of winding and UV splits."""
    import numpy as np
    from collections import defaultdict
    def channels(row):
        return {k for k in row[4] if not k.casefold().startswith("eye_")}

    if (list(face[3]) != list(cavity[3]) or not np.array_equal(face[2], cavity[2])
            or len(face[3]) != 1 or channels(face) != channels(cavity)
            or not set("AIUEO") <= face[4].keys()
            or skin_bones(face[1]) != {"Head"} or skin_bones(cavity[1]) != {"MOUTH"}):
        return False

    keys = sorted(channels(cavity))
    def triangles(row):
        _, p, _, _, shapes = row
        points = np.asarray(p["v"]).astype("<f8")
        points[points == 0] = 0
        tokens = [v.tobytes() for v in points]
        return (tokens, np.column_stack([shapes[k] for k in keys]),
                np.asarray(p["f"][0], dtype=int).reshape(-1, 3))

    a, da, fa = triangles(face)
    b, db, fb = triangles(cavity)
    if not len(fb) or len(fb) >= len(fa):
        return False
    # The second cavity never drives an eye channel. Positions must match
    # exactly. Two heads have sub-2-micron rounding in their exported deltas.
    indices = defaultdict(list)
    for i, point in enumerate(a):
        indices[point].append(i)
    for pos, delta in zip(b, db):
        if not any(np.max(np.abs(da[i] - delta)) <= 2e-6 for i in indices[pos]):
            return False
    inside = Counter(tuple(sorted(b[i] for i in tri)) for tri in fb)
    outside = Counter(tuple(sorted(a[i] for i in tri)) for tri in fa)
    return not (inside - outside)


def _costume_teeth(stock, dressed):
    """Require a complete, same-actor dentition, measured in the open I pose."""
    import numpy as np
    if (len(stock[3]) != 1 or len(dressed[3]) != 1
            or not np.array_equal(stock[2], dressed[2])
            # Zero-displacement vowels are padded by the FBX writer later.
            or "I" not in stock[4] or not stock[4].keys() <= dressed[4].keys()
            or skin_bones(stock[1]) != {"MOUTH"} or skin_bones(dressed[1]) != {"MOUTH"}):
        return False
    match = re.fullmatch(r"(\d+)_face_00_col", stock[3][0], re.I)
    if not match or not re.fullmatch(r"acce_7\d{4}_\w+_" + match[1] + r"_col", dressed[3][0], re.I):
        return False
    def bounds(row):
        posed = np.asarray(row[1]["v"]) + row[4]["I"]
        return np.array([posed.min(axis=0), posed.max(axis=0)])

    ref, actual = bounds(stock), bounds(dressed)
    return ref[1, 0] - ref[0, 0] >= .03 and np.max(np.abs(ref - actual)) < .003


def oral_parts(parts, audit):
    """Keep the animated mouth, not an accessory prefab's coincident reference head."""
    by_name = {}
    for i, row in enumerate(parts):
        by_name.setdefault(row[0].casefold(), []).append(i)
    remove = set()
    teeth = by_name.get("teeth", [])
    if len(teeth) == 2:
        for i, j in (teeth, teeth[::-1]):
            if _costume_teeth(parts[i], parts[j]):
                remove.add(i)
                audit["costumeTeeth"] = parts[j][3][0]
                break
    for name in ("teeth", "tongue", "mouthline"):
        ids = by_name.get(name, [])
        if len(ids) != 2:
            continue
        primary = [j for j in ids if skin_bones(parts[j][1]) == {"MOUTH"}]
        ghost = [j for j in ids if skin_bones(parts[j][1]) == {"Head"}]
        if len(primary) == len(ghost) == 1 and _identical(parts[primary[0]], parts[ghost[0]]):
            remove.add(ghost[0])
    # The plugin indexes duplicate cavities before the body/head parts are
    # reordered. Remove one only when the animated face already owns it.
    faces = [parts[i] for i in by_name.get("face", []) if len(parts[i][3]) == 1
             and re.fullmatch(r"\d+_face_00_col", parts[i][3][0], re.I)]
    if len(faces) == 1:
        for i in by_name.get("mouth_inner", []):
            if _covers(faces[0], parts[i]):
                remove.add(i)
    if remove:
        audit["oralOverlaps"] = sorted(parts[i][0] for i in remove
                                       if not (parts[i][0] == "teeth" and "costumeTeeth" in audit))
    return [item for n, item in enumerate(parts) if n not in remove]


def attach(name, part, textures, shapes, audit, *, align=False):
    """Classify authored pieces using the texture slot and the actual weighted bones."""
    if not textures:
        return name, textures
    matches = [_ACCESSORY.fullmatch(t) for t in textures]
    if all(matches) and len({m[1] for m in matches}) == 1:
        slot = matches[0][1]
    elif all(_SKIN_DETAIL.fullmatch(t) for t in textures) and name.casefold() not in ("face", "teeth"):
        slot = "9"
    else:
        return name, textures

    bones = skin_bones(part)
    if not bones:
        return name, textures
    # The aligned export qualifies local Ribbon/Bow/Hat chains on the
    # second pass only. Keep the same route in both material reports.
    rigid = all(b in ("Head", "ATAMA", "head", "acce") or b.startswith("acce_")
                or (align and re.match(r"^(?:Ribbon|Bow|Hat)\w*_[LRC]_", b)) for b in bones)
    hair = any(b.casefold().startswith("hair") for b in bones)
    stem = name.casefold()
    token = str(int.from_bytes(sha256(("/".join([name, *textures])).casefold().encode()).digest()[:5], "big"))
    new, updated, kind = name, list(textures), ""
    if slot == "7" and stem == "teeth" and bones == {"MOUTH"} and shapes:
        # This is a separate, moving SCSP tooth accessory. The reserved
        # Acce_ prefix would otherwise exclude it from the face pass.
        updated = ["oral_" + t for t in textures]
        kind = "oral"
    elif hair and slot in ("0", "1", "2", "4"):
        updated = ["ornament_hair_" + t + "_bound" for t in textures]
        kind = "hair"
    elif slot in _CLASS and rigid and not shapes:
        # The native reader strips a final numeric suffix on semantic slot
        # names. Keep opacity surfaces on its separate cutout path.
        opacity = any(x in stem for x in ("opacity", "cutout", "_alpha"))
        # The slot reader permits the original acce bones only on encoded
        # accessory textures. Some face ornaments share a face atlas, and
        # the number 4 is reserved exclusively for the legacy ribbon label.
        if (slot == "4" and stem != "ribbon") or not all(matches):
            prefix = "Acce_0_" if slot == "4" else "Acce_9_"
            updated = [prefix + t + ("_cutout" if opacity else "") for t in textures]
        if slot == "4" and stem == "ribbon":
            return name, textures
        if all(matches) and slot != "4" and opacity:
            new = "opacity_" + token
        else:
            new = _CLASS[slot] + "_" + token
        kind = _CLASS[slot]
    elif slot in ("0", "1", "2", "3") and not hair:
        # Scarves, hand props and independent cloth chains retain their own
        # weights. The wearable path rigidly attaches every vertex to Head.
        new = "ornament_" + token + ("_cutout" if "opacity" in stem else "")
        updated = ["dress_attach_" + t for t in textures]
        kind = "skinned"
    else:
        return name, textures
    audit.setdefault("accessories", []).append(dict(mesh=name, label=new, route=kind, textures=list(textures)))
    return new, updated


def bind_makeup(model, parts, audit):
    """Use the matching full expression atlas for a same-character direct LIVE card.

    The native attachment slot is a rigid overlay designed for a different
    carrier. Keep that sidecar and the base pixels outside the active lookup
    path for rollback. This helper is called only inside the staging tree.
    """
    from PIL import Image
    model = Path(model)
    layer = model.with_suffix(".facewear")
    if not layer.exists():
        return False
    match = re.fullmatch(r"m_head_(\d+)\.prefab", parts.get("head", ""), re.I)
    if not match or not parts.get("acce9") or layer.is_symlink() or layer.resolve().parent != model.parent.resolve():
        raise ValueError("Unmatched direct face atlas")
    actor = match[1]
    meta = json.loads((layer / "manifest.json").read_bytes())
    if (meta.get("prefab") != parts["acce9"] or not re.fullmatch(
            re.escape(actor) + r"_face_(?!00_)\w+_col", meta.get("texture", ""), re.I)):
        raise ValueError("Facewear owner differs from the animated head")
    name = actor + "_face_00_col.png"
    plain, painted = model.parent / name, layer / name
    for path in (plain, painted):
        if path.is_symlink() or not 0 < path.stat().st_size <= 32 * 1024 * 1024:
            raise ValueError("Unexpected face atlas")
        with Image.open(path) as im:
            if im.format != "PNG" or im.width != im.height or not 32 <= im.width <= 4096:
                raise ValueError("Invalid face atlas dimensions")
            im.verify()
    original = model.with_suffix(".source-facewear")
    if original.exists() or (layer / "unpainted.png").exists():
        raise ValueError("Face atlas already staged")
    layer.rename(original)
    plain.rename(original / "unpainted.png")
    shutil.copyfile(original / name, plain)
    audit["animatedMakeup"] = dict(texture=meta["texture"], file=name,
                                    sha256=sha256(plain.read_bytes()).hexdigest())
    return True


def check_files(folder, lighting):
    """Validate the moving atlas and material aliases before reusing a LIVE card."""
    folder = Path(folder)
    stage = lighting.get("stage")
    if stage is None:
        return  # Existing cards do not use this recipe.
    if (folder / "SCSP.facewear").exists():
        raise ValueError("Stage card contains a second, rigid face layer")

    def checksum(parent, name):
        if not re.fullmatch(r"[a-zA-Z0-9_-]+\.png", name):
            raise ValueError("Invalid stage texture name")
        path = parent / name
        if (path.is_symlink() or not 0 < path.stat().st_size <= 32 * 1024 * 1024
                or path.resolve().parent != parent.resolve()):
            raise ValueError("Invalid stage texture")
        return sha256(path.read_bytes()).hexdigest()

    original = folder / "SCSP.source-facewear"
    layer = stage.get("animatedMakeup")
    if layer or original.exists():
        if (not layer or not original.is_dir() or original.resolve().parent != folder.resolve()
                or not re.fullmatch(r"\d+_face_00_col\.png", layer["file"])
                or checksum(folder, layer["file"]) != layer["sha256"]
                or checksum(original, layer["file"]) != layer["sha256"]
                or not (original / "unpainted.png").is_file()):
            raise ValueError("Missing or changed animated makeup")
    for alias, authored in lighting.get("attachmentMaps", {}).items():
        if checksum(folder, alias + ".png") != checksum(folder, authored + ".png"):
            raise ValueError("Accessory texture differs from its source")
