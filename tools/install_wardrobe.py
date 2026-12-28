"""Install a tested UI and optional local data tables with rollback.

Existing launcher directory only. No game files, saved runs, desktop profile,
account settings or transport components are installed by this command.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

HERE = Path(__file__).resolve().parent
EXE = "学マス启动器.exe"
SCRIPTS = ("actors_sync", "actors_import", "actors_scan", "actors_rig", "actors_wardrobe",
           "actors_live", "actors_contour", "actors_repair", "actors_stage", "actors_profile", "actors_slots")
VIEWER = ("index.html", "stage.js", "three-LICENSE.txt", "WebView2-LICENSE.txt",
          "WebView2-NOTICE.txt", "Microsoft.Web.WebView2.Core.dll",
          "Microsoft.Web.WebView2.WinForms.dll", "ScspViewport.dll",
          "x64/WebView2Loader.dll", "x86/WebView2Loader.dll")
MASTER = ("Costume CostumeHead IdolCard IdolCardSkin Item MeishiBaseAsset MeishiIllustrationAsset "
          "Music PhotoBackground PhotoPose Produce ProduceCard ProduceDrink ProduceItem ProduceStory "
          "ShopItem Story SupportCard Badge").split()
INDEXES = {"produce_catalog.json", "live-cast-catalog.json", *("masterTrans/" + t + ".json" for t in MASTER)}
# Older archive manifests can include the runtime. New plans never replace it.
ALLOWED = {EXE, "mitm/produce_runtime.py", "mitm/public-master-index.json", "wardrobe/gakuactors-path.txt",
           *("wardrobe/" + s + ".py" for s in SCRIPTS), *("wardrobe/viewer/" + v for v in VIEWER),
           *("mitm/" + t for t in INDEXES)}


def at(root, rel):
    if rel not in ALLOWED:
        raise ValueError(f"Unexpected file {rel}")
    dst = root / rel
    if dst.resolve() != dst or (dst.exists() and not dst.is_file()):
        raise ValueError(f"Unsafe destination {rel}")
    return dst


def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def read(f):
    return f.read_bytes() if f.exists() else None


def store(dst, data):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(temp, dst)
    finally:
        temp.unlink(missing_ok=True)


def package(args, dest):
    if not (dest / EXE).is_file() or not (dest / "mitm/produce_runtime.py").is_file():
        raise ValueError("Choose an existing launcher installation")
    if args.launcher:
        if not args.actors or not args.viewer:
            raise ValueError("The launcher build needs --actors and --viewer")
        library = args.actors.resolve(strict=True)
        if not (library / "GakuActors.Desktop.exe").is_file() or not (library / "local-scsp.json").is_file():
            raise ValueError("Finish the local character import first")
        yield "wardrobe/gakuactors-path.txt", (str(library) + "\n").encode()
        for script in SCRIPTS:
            yield "wardrobe/" + script + ".py", (HERE / (script + ".py")).read_bytes()
        for path in VIEWER:
            yield "wardrobe/viewer/" + path, (args.viewer / path).read_bytes()
    if args.master:
        indexes = args.master / "public-master-index.json"
        metadata = json.loads(indexes.read_bytes())
        entries = metadata["outputs_sha256"]
        if set(entries) != INDEXES or not re.fullmatch("[0-9a-f]{40}", metadata["commit"]):
            raise ValueError("Incomplete master candidate")
        previous = digest(at(dest, "mitm/produce_catalog.json").read_bytes())
        if previous not in (metadata["before"], entries["produce_catalog.json"]):
            raise ValueError("Rebuild the candidate against the currently installed catalog")
        for rel, checksum in sorted(entries.items()):
            data = (args.master / rel).read_bytes()
            if digest(data) != checksum:
                raise ValueError(f"Invalid checksum for {rel}")
            yield "mitm/" + rel, data
        yield "mitm/public-master-index.json", indexes.read_bytes()
    if args.launcher:
        yield EXE, args.launcher.read_bytes()


def apply(dest, archive, rows, content, undo):
    # Validate every file before touching any. A rollback can also be rerun
    # after an interrupted copy. Never replace a file subsequently edited by hand.
    changes = []
    for rel, row in rows.items():
        path = at(dest, rel)
        before, after = row["before"], row["after"]
        if undo:
            before, after = after, before
        current = digest(read(path))
        if current == after:
            continue
        if current != before:
            raise ValueError("File has changed since preparation: " + rel)
        blob = read(at(archive, rel)) if undo else content[rel]
        if digest(blob) != after:
            raise ValueError("Backup or payload mismatch: " + rel)
        changes.append((path, before, blob))
    restored = []
    try:
        for path, before, blob in changes:
            old = read(path)
            if digest(old) != before:
                raise ValueError("File changed while installing " + path.name)
            if blob is None:
                path.unlink()
            else:
                store(path, blob)
            restored.append((path, old))
            if digest(read(path)) != digest(blob):
                raise OSError("Write verification failed: " + path.name)
    except BaseException:
        for path, old in reversed(restored):
            if old is None:
                path.unlink(missing_ok=True)
            else:
                store(path, old)
        raise
    print("Verified", len(changes), "file changes")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("destination", type=Path)
    cli.add_argument("backup", type=Path)
    cli.add_argument("--launcher", type=Path)
    cli.add_argument("--viewer", type=Path)
    cli.add_argument("--actors", type=Path)
    cli.add_argument("--master", type=Path)
    cli.add_argument("--restore", action="store_true")
    cli.add_argument("--apply", action="store_true", help="Write files. The default only checks the plan.")
    args = cli.parse_args()
    dest, archive = args.destination.resolve(strict=True), args.backup.resolve()
    if archive == dest or dest in archive.parents or archive in dest.parents:
        raise ValueError("Backup directory must be independent")
    manifest = archive / "installed.json"
    if args.restore:
        saved = json.loads(manifest.read_bytes())
        if Path(saved["root"]) != dest:
            raise ValueError("The backup belongs to a different installation")
        rows = saved["changes"]
        content = {}
    else:
        if archive.exists():
            raise FileExistsError("Use a new backup directory")
        content = dict(package(args, dest))
        if not content or not all(content.values()):
            raise ValueError("Empty package")
        rows = {}
        for rel, blob in content.items():
            old = read(at(dest, rel))
            if old != blob:
                rows[rel] = {"before": digest(old), "after": digest(blob)}
    print("Restore" if args.restore else "Install", len(rows), "entries")
    if not args.apply or not rows:
        return
    if not args.restore:
        archive.mkdir(parents=True, exist_ok=False)
        for rel, row in rows.items():
            old = read(at(dest, rel))
            if digest(old) != row["before"]:
                raise ValueError("Source changed during backup: " + rel)
            if old is not None:
                store(at(archive, rel), old)
                if digest(at(archive, rel).read_bytes()) != row["before"]:
                    raise IOError("Unverified backup: " + rel)
        store(manifest, json.dumps(dict(root=str(dest), changes=rows), indent=2, ensure_ascii=False).encode())
    apply(dest, archive, rows, content, args.restore)


if __name__ == "__main__":
    main()
