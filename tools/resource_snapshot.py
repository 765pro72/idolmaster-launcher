"""Back up recent Octo cache folders before a local rehearsal. Never write to the game."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import sys


def reject_links(p):
    if p.is_symlink() or getattr(p, "is_junction", lambda: False)() or (
        getattr(p.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Linked path: " + str(p))


def signature(path):
    with path.open("rb") as stream:
        h = sha256()
        while part := stream.read(1024 * 1024):
            h.update(part)
    return h.hexdigest()


def boundary(bootstrap):
    meta = json.loads(bootstrap.read_text("utf-8-sig"))
    stamp = datetime.fromisoformat(meta["published_at"].replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.timestamp() <= 0:
        raise ValueError("Unusable publication date")
    return stamp


def recent(root, stamp):
    def visit(folder):
        with os.scandir(folder) as entries:
            siblings = {}
            for item in entries:
                props = item.stat(follow_symlinks=False)
                if item.is_symlink() or getattr(props, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ValueError("Reparse point inside cache")
                path = Path(item.path)
                if item.is_dir(follow_symlinks=False):
                    yield from visit(path)
                elif item.is_file(follow_symlinks=False):
                    siblings[path] = props
            if any(s.st_mtime >= stamp.timestamp() or getattr(s, "st_birthtime", 0) >= stamp.timestamp()
                   for s in siblings.values()):
                yield from siblings.items()
    yield from visit(root)


def snapshot(game, bootstrap, dest, max_gib=20):
    stamp = boundary(bootstrap)
    root = game.resolve(strict=True)
    for name in ("octo", "v1"):
        root = root / name
        reject_links(root)
    if dest.exists() or dest.resolve().is_relative_to(game.resolve()) or not root.is_dir():
        raise ValueError("Use a fresh folder outside the game")
    todo = list(recent(root, stamp))
    total = sum(p.st_size for _, p in todo)
    print(len(todo), "files,", total, "bytes since", stamp.isoformat(), flush=True)
    if not total or total > max_gib * 1024**3 or shutil.disk_usage(dest.parent).free < total + 3 * 1024**3:
        raise OSError("Empty selection or backup exceeds budget")
    dest.mkdir()
    manifest = {"created": datetime.now(timezone.utc).isoformat(), "game": str(game.resolve()),
                "boundary": stamp.isoformat(), "bytes": total, "files": {}}
    for i, (path, old) in enumerate(todo):
        reject_links(path)
        rel = path.relative_to(root)
        target = dest / "files" / rel
        target.parent.mkdir(exist_ok=True, parents=True)
        with path.open("rb") as source, target.open("xb") as output:
            shutil.copyfileobj(source, output, 1024 * 1024)
        shutil.copystat(path, target)
        sha = signature(target)
        if signature(path) != sha or old.st_mtime_ns != path.stat().st_mtime_ns or old.st_size != target.stat().st_size:
            raise ValueError("Cache changed during backup: " + str(rel))
        manifest["files"][rel.as_posix()] = [old.st_size, sha]
        if (i+1) % 1000 == 0:
            print(i+1, "checked", flush=True)
    with (dest / "checked.json").open("x", encoding="utf-8") as out:
        json.dump(manifest, out, indent=1)
    print("Verified", len(todo), total)


def compare(game, dest):
    saved = json.loads((dest / "checked.json").read_text("utf-8"))
    if str(game.resolve(strict=True)) != saved["game"]:
        raise ValueError("Different game directory")
    root = game / "octo" / "v1"
    differences = []
    for name, (size, expected) in saved["files"].items():
        rel = Path(name)
        if rel.is_absolute() or rel.drive or ".." in rel.parts or ":" in name:
            raise ValueError("Unexpected backup path")
        backup, src = dest / "files" / rel, root / rel
        if not backup.resolve().is_relative_to(dest.resolve()) or signature(backup) != expected:
            raise ValueError("Invalid backup: " + name)
        if not src.resolve().is_relative_to(root.resolve()):
            raise ValueError("Unexpected game path")
        if not src.is_file() or src.stat().st_size != size or signature(src) != expected:
            differences.append(name)
    payloads = [f for f in differences if Path(f).name != ".meta"]
    print(len(saved["files"]), "checked,", len(differences), "changed, including", len(payloads), "payloads")
    for path in payloads[:30]:
        print(path)
    return int(bool(payloads))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("game", type=Path)
    cli.add_argument("backup", type=Path)
    opts = cli.add_mutually_exclusive_group(required=True)
    opts.add_argument("--bootstrap", type=Path)
    opts.add_argument("--compare", action="store_true")
    cli.add_argument("--max-gib", type=int, default=20)
    args = cli.parse_args()
    if args.compare:
        sys.exit(compare(args.game, args.backup))
    snapshot(args.game, args.bootstrap, args.backup, args.max_gib)
