"""Convert a local, user-supplied SCSP GLB collection for GakuActors v1.1.0.

No models, textures or previews are included. Repeated imports leave existing
cards and their custom names alone. Blender is always run without auto-exec.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

CONVERTER_SHA = "c5ce7002eae571272ad9904995079fc6d57962e23ae9bdf0108ae5030889f416"
WORKER = Path(__file__).with_name("actors_blender.py")
BODY = 16


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def atomic_json(path, row):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, dir=path.parent) as handle:
        tmp = Path(handle.name)
        json.dump(row, handle, ensure_ascii=False, indent=2)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def tool(command, timeout=180):
    result = subprocess.run([str(x) for x in command], capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    out = result.stdout.decode("utf-8", "replace")
    if result.returncode != 0:
        raise RuntimeError((out + result.stderr.decode("utf-8", "replace"))[-1400:])
    return out


def convert(blender, source, folder, key):
    fbx = folder / (key + ".fbx")
    meta = folder / "source-info.json"
    identity = {"source_sha256": digest(source), "worker_sha256": digest(WORKER)}
    if folder.exists():
        data = load(meta)
        if (any(data.get(k) != v for k, v in identity.items()) or not fbx.is_file()
                or data.get("fbx_sha256") != digest(fbx)):
            raise ValueError("Model changed. Preserve the old model and choose another folder.")
        return fbx
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix="convert-") as tmp:
        staging = Path(tmp) / "model"
        out = staging / fbx.name
        log = tool([blender, "--background", "--factory-startup", "--disable-autoexec", "-noaudio",
                    "--python-exit-code", "1", "--python", WORKER, "--", source, out], timeout=1200)
        summary = next(line[12:] for line in log.splitlines() if line.startswith("SCSP_EXPORT "))
        details = json.loads(summary)
        if details["meshes"] != details["original_meshes"] or not details["textures"]:
            raise ValueError("Mesh or texture count mismatch")
        atomic_json(staging / meta.name, dict(identity, fbx_sha256=digest(out), **details))
        if folder.exists():
            raise FileExistsError(folder)
        os.rename(staging, folder)
    return fbx


def copy_preview(source, fbx):
    """Keep an embedded-only, animated copy next to its own checked export."""
    target = fbx.with_suffix(".glb")
    expected = load(fbx.parent / "source-info.json")["source_sha256"]
    if target.exists():
        if target.is_symlink() or digest(target) != expected:
            raise ValueError("A different preview already exists")
        return
    raw = source.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("Source changed after import")
    with target.open("xb") as stream:
        stream.write(raw)


def one(converter, library, path):
    result = json.loads(tool([converter, "--check", library, path]))
    if result.get("game") != "SCSP" or not result.get("bindCount") or not result.get("meshCount"):
        raise ValueError("Unexpected skeleton or no skinned meshes")
    return result


def register(converter, library, path, name, costume):
    # Index a new card only after the upstream reader validates the rig.
    check = one(converter, library, path)
    entry = json.loads(tool([converter, "--library", library, path]))
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", entry["id"]) or entry["id"] != check["id"]:
        raise ValueError("Unexpected actor ID")
    card = library / (entry["id"] + ".json")
    item = load(card)
    if Path(item["source"]).resolve() != path:
        raise ValueError("Registration pointed to a different model")
    if entry["result"] == "indexed":
        item.update(name=name, costume=costume)
        atomic_json(card, item)
    for attr in ("portrait", "full"):
        if not item.get(attr) or not Path(item[attr]).is_file() or Path(item[attr]).stat().st_size <= 8:
            raise ValueError("Missing card image: " + attr)
    return dict(id=entry["id"], name=item["name"], costume=item["costume"], meshes=entry["meshCount"],
                bindings=entry["bindCount"], morphs=entry["morphCount"])


def inspect(desktop, index):
    fit = desktop / "ModelPreview" / "GakuActors.Fit.exe"
    converter = desktop / "GakuActors.Convert.exe"
    results = json.loads(tool([fit if fit.is_file() else converter, "--outfit-index", index], timeout=360))
    return {r["id"]: r for r in results}


def publish_roster(desktop, report, partial=False):
    """Avoid replacing a known good roster with a partial export."""
    full = desktop / "local-scsp.json"
    last = load(full) if full.is_file() else {}
    cards = report["cards"]
    ids = {x["character"] for x in cards}
    if len(ids) != len(cards) or len({x["id"] for x in cards}) != len(cards):
        raise ValueError("Duplicated character or card in the roster")
    if not partial:
        missing = {x["character"] for x in last.get("cards", [])} - ids
        if missing:
            report["failures"].append(dict(model="roster", error="Missing existing performers: " +
                                           ", ".join(map(str, sorted(missing)))))
    if partial or report["failures"]:
        atomic_json(desktop / "local-scsp-partial.json", report)
        return False
    if report == last:
        return True
    if last:
        previous = full.read_bytes()
        if json.loads(previous) != last:
            raise ValueError("The roster changed during import")
        backup = desktop / ("local-scsp-" + sha256(previous).hexdigest()[:16] + ".bak")
        if not backup.exists():
            with backup.open("xb") as f:
                f.write(previous)
        if backup.read_bytes() != previous or full.read_bytes() != previous:
            raise ValueError("Roster backup could not be verified")
    atomic_json(full, report)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path)
    parser.add_argument("models", type=Path, help="Local folder containing idol_*.glb and optional roster.json")
    parser.add_argument("--blender", type=Path, required=True)
    parser.add_argument("--only", nargs="+", help="Optional roster IDs")
    args = parser.parse_args()
    desktop, models = args.desktop.resolve(strict=True), args.models.resolve(strict=True)
    converter = desktop / "GakuActors.Convert.exe"
    if digest(converter) != CONVERTER_SHA:
        raise ValueError("Unexpected converter: check the upstream release")
    blender = args.blender.resolve(strict=True)
    library = desktop / "External"
    library.mkdir(exist_ok=True)
    roster = models / "roster.json"
    names = {str(r["id"]).zfill(2): r for r in load(roster)["characters"]} if roster.exists() else {}
    results, errors = [], []
    for source in sorted(models.glob("idol_*.glb")):
        key = source.stem[5:]
        if args.only and key not in args.only:
            continue
        if (not re.fullmatch("[0-9]{2,4}", key) or source.is_symlink()
                or source.resolve().parent != models):
            raise ValueError("Invalid model filename or link")
        row = names.get(key, {})
        name = row.get("name") or source.stem
        costume = row.get("dressModule") or "SCSP"
        try:
            # Changing the worker or the GLB creates a new version, preserving
            # existing model paths that may already be used by saved looks.
            label = f"scsp_{key}_{digest(source)[:10]}_{digest(WORKER)[:10]}"
            fbx = convert(blender, source, desktop / "ExternalModels" / label, "idol_" + key)
            copy_preview(source, fbx)
            entry = register(converter, library, fbx, name, costume)
            entry["character"] = int(key)
            results.append(entry)
            print(key, name, entry["id"], flush=True)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, StopIteration) as exc:
            errors.append(dict(model=source.name, error=str(exc)))
            print("ERROR", source.name, exc, file=sys.stderr, flush=True)
    if not results and not errors:
        raise ValueError("No matching local models")
    outfits = inspect(desktop, library)
    for item in results:
        row = outfits.get(item["id"], {})
        item.update(body=bool(row.get("mask", 0) & BODY), face=bool(row.get("canFace")), hair=bool(row.get("canHair")))
        if not item["body"]:
            errors.append(dict(model=item["id"], error="No independently wearable body"))
    report = {"registered": len(results), "wearable": sum(x["body"] for x in results),
              "cards": results, "failures": errors}
    publish_roster(desktop, report, bool(args.only))
    print(f"{len(results)} cards, {report['wearable']} wearable, {len(errors)} issues")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
