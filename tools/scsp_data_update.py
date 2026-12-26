"""Merge the public SCSP 2.21.0 data revision into a four-title installation.

Read-only by default. Never extracts a program or writes to a client, the
execution workspace, user data, or a game cache. Keep the installed JSONL UI
bridge. The existing launcher owns creation of the next local workspace.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import zipfile

PACKAGE = "components/scsp/"
SPEC = "gateway/local-launch/client.json"
ITEMS = "data/captured_fixtures/api_ProductService_GetHavingItemAll.response.bin"
PREVIOUS = "gateway/local-launch/backups/GetHavingItemAll.before-runway-default-filters.response.bin"
UPGRADE = "tools/scsp_template_upgrade.json"
NAMES = (PACKAGE + ITEMS, UPGRADE, PACKAGE + SPEC)
ZIP_DIGEST = "968141b91b4f28785cf97ab361e2cd7fc0fd791988872dfd586bab572033f039"


def digest(value):
    return sha256(value).hexdigest()


def checksum(path):
    with path.open("rb") as f:
        result = sha256()
        for block in iter(lambda: f.read(1024 * 1024), b""):
            result.update(block)
        return result.hexdigest()


def target(root, name):
    p = root / name
    if name not in NAMES or p.resolve(strict=True) != p or not p.is_file():
        raise ValueError("Unexpected data path: " + name)
    if p.stat().st_nlink != 1:
        raise ValueError("Refusing a shared data file: " + name)
    return p


def plan(root, archive):
    if checksum(archive) != ZIP_DIGEST:
        raise ValueError("This importer only accepts the reviewed December 20 package")
    folder = root / PACKAGE
    if not (folder / "SCSPBridge.exe").is_file() or not (root / "tools/scsp_bridge.py").is_file():
        raise ValueError("Select the four-title launcher, not a game directory")
    with zipfile.ZipFile(archive) as z:
        members = {i.filename.partition("/")[2]: i for i in z.infolist() if not i.is_dir()}
        # These are the only changes verified in this revision. Reject drift
        # instead of silently replacing host binaries or another distribution.
        compared = 0
        for name, info in members.items():
            if not name.startswith(("data/", "gateway/")) or name in (SPEC, ITEMS, PREVIOUS):
                continue
            old = folder / name
            if not old.resolve().is_relative_to(folder) or not old.is_file() or checksum(old) != digest(z.read(info)):
                raise ValueError("Unexpected component difference: " + name)
            compared += 1
        if compared != 277:
            raise ValueError("Incomplete component comparison")
        new_spec, after, before = (z.read(members[n]) for n in (SPEC, ITEMS, PREVIOUS))
    old_spec = json.loads(target(root, PACKAGE + SPEC).read_bytes())
    new = json.loads(new_spec)
    if (old_spec.get("client_version") not in ("2.18.0", "2.21.0") or new["client_version"] != "2.21.0"
            or new.get("client_update_mode") != "current-installed-client"):
        raise ValueError("Unsupported client generation")
    # This standalone program is different from the integrated UI bridge.
    # Compare its metadata only. No patched binaries or manifest edits.
    def common_options(settings):
        top = {k: v for k, v in settings.items() if k not in ("client_version", "immutable")}
        files = {k: v for k, v in settings["immutable"].items() if k != "启动本地服.exe"}
        return top, files
    if common_options(old_spec) != common_options(new):
        raise ValueError("The package changes additional client settings")
    if target(root, PACKAGE + ITEMS).read_bytes() not in (before, after):
        raise ValueError("The public template has local edits, preserved without changes")
    data = target(root, UPGRADE).read_bytes()
    upgrades = json.loads(data)
    if upgrades.get("format") != 1:
        raise ValueError("Unknown migration format")
    rule = dict(path=ITEMS, before_sha256=digest(before), after_sha256=digest(after))
    rules = [r for r in upgrades["files"] if r["path"] == ITEMS]
    if rules and rules != [rule]:
        raise ValueError("Resolve previous template revisions before updating")
    if not rules:
        upgrades["files"].append(rule)
        data = (json.dumps(upgrades, indent=2, ensure_ascii=False) + "\n").encode("utf8")
    return {PACKAGE + ITEMS: after, UPGRADE: data, PACKAGE + SPEC: new_spec}


def put(p, expected, content):
    with tempfile.NamedTemporaryFile(dir=p.parent, prefix=".staging-", delete=False) as f:
        tmp = Path(f.name)
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    try:
        if checksum(tmp) != digest(content) or checksum(p) != expected:
            raise ValueError("File changed during copy: " + p.name)
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)


def commit(root, backup, source, apply):
    saved = {}
    for key, content in source.items():
        before = target(root, key).read_bytes()
        if before != content:
            saved[key] = before
    if not apply or not saved:
        return list(saved)
    backup.mkdir(parents=True, exist_ok=False)
    changes = {}
    for key, before in saved.items():
        store = backup / key
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_bytes(before)
        if store.read_bytes() != before:
            raise IOError("Readback failed")
        changes[key] = dict(before=digest(before), after=digest(source[key]))
    (backup / "changes.json").write_text(json.dumps(
        dict(root=str(root), changes=changes), indent=2, ensure_ascii=False), encoding="utf8")
    completed = []
    try:
        for key in saved:
            put(target(root, key), changes[key]["before"], source[key])
            completed.append(key)
        for key in saved:
            if checksum(target(root, key)) != changes[key]["after"]:
                raise IOError("Installed revision differs: " + key)
    except BaseException:
        for key in reversed(completed):
            put(target(root, key), changes[key]["after"], saved[key])
        raise
    return completed


def restore(root, backup, apply):
    log = json.loads((backup / "changes.json").read_text("utf8"))
    if Path(log["root"]) != root:
        raise ValueError("Backup belongs to a different installation")
    changes = []
    for name, entry in log["changes"].items():
        if name not in NAMES:
            raise ValueError("Unknown backup entry")
        p = target(root, name)
        data = target(backup, name).read_bytes()
        current = checksum(p)
        if digest(data) != entry["before"] or current not in (entry["before"], entry["after"]):
            raise ValueError("Local file or backup changed: " + name)
        if current != entry["before"]:
            changes.append((p, current, data))
    if apply:
        completed = []
        try:
            for p, current, data in reversed(changes):
                active = p.read_bytes()
                if digest(active) != current:
                    raise ValueError("A file changed during restore: " + p.name)
                put(p, current, data)
                completed.append((p, digest(data), active))
                if checksum(p) != digest(data):
                    raise IOError("Restore readback failed: " + p.name)
        except BaseException:
            for p, expected, active in reversed(completed):
                put(p, expected, active)
            raise
    return [p.name for p, _, _ in changes]


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("launcher", type=Path)
    cli.add_argument("backup", type=Path)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--archive", type=Path)
    mode.add_argument("--restore", action="store_true")
    cli.add_argument("--apply", action="store_true")
    args = cli.parse_args()
    root = args.launcher.resolve(strict=True)
    backup = args.backup.resolve()
    if backup.is_relative_to(root) or root.is_relative_to(backup):
        raise ValueError("Use a separate backup directory")
    files = (restore(root, backup, args.apply) if args.restore
             else commit(root, backup, plan(root, args.archive), args.apply))
    print("Applied" if args.apply else "Plan", len(files), files)
