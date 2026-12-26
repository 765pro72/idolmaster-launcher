"""Compose an isolated GakuLoader profile with both upstream plugins.

This tool only stages unmodified releases in a fresh folder. It never writes
to a game install, tries to chain-load the old DLL or copies account settings.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import os
import shutil
import stat
import tempfile
import zipfile

from actors_bundle import SHA256 as ACTORS

LOADER = "6dc140296b29630180e6e4dc11938a53c44229044467a163340564d492026d87"
LOCALIFY = "03bfef9a978e1c7417bb95470ddf71a27f961df5c0ebf9150ce04acf3d8670cf"


def checksum(path):
    with path.open("rb") as f:
        return sha256_stream(f)


def sha256_stream(handle):
    sha = sha256()
    for block in iter(lambda: handle.read(1024 * 1024), b""):
        sha.update(block)
    return sha.hexdigest()


def component(root, path, expected, package):
    if checksum(path) != expected:
        raise ValueError(f"Wrong package digest for {package}")
    with zipfile.ZipFile(path) as archive:
        if package != "actors":
            manifest = json.loads(archive.read("gakuloader-plugin.json").decode("utf8"))
            if (manifest["id"] != package or manifest["compatibility"]["abiVersion"] != 1
                    or manifest.get("conflicts")):
                raise ValueError("Incompatible upstream component")
        for entry in archive.infolist():
            name = entry.filename.replace("\\", "/")
            parts = PurePosixPath(name).parts
            if (not parts or name.startswith("/") or ".." in parts or ":" in name
                    or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError("Unexpected path in release")
            if entry.is_dir() or (package == "actors" and parts[0] != "GakuLoader"):
                continue
            out = root.joinpath(*parts)
            if name == "gakuloader-plugin.json":
                out = root / "manifests" / (package + ".json")
            out.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, out.open("xb") as target:
                shutil.copyfileobj(source, target)


def stage(loader, localify, actors, legacy, destination):
    legacy = legacy.resolve(strict=True)
    destination = destination.resolve()
    if destination.exists() or destination.is_relative_to(legacy.parent):
        raise ValueError("Choose a new folder outside the game")
    loc = legacy / "local-files"
    if not loc.is_dir() or loc.is_symlink() or not loc.resolve().is_relative_to(legacy):
        raise ValueError("Missing original localization directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        temp = Path(folder) / "profile"
        for name, file, digest in [("gakuloader.core", loader, LOADER),
                                   ("gakumas.localify", localify, LOCALIFY), ("actors", actors, ACTORS)]:
            component(temp, file, digest, name)
        data = temp / "GakuLoader" / "UserData" / "gakumas.localify" / "overrides" / "local-files"
        count = 0
        for source in loc.rglob("*"):
            if source.is_symlink() or not source.resolve().is_relative_to(loc):
                raise ValueError("Unexpected external localization file")
            if source.is_dir():
                continue
            if source.suffix.lower() not in ("", ".txt", ".json", ".otf", ".ttf", ".png", ".assetbundle"):
                raise ValueError(f"Unrecognized localization file: {source.name}")
            to = data / source.relative_to(loc)
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, to)
            if checksum(source) != checksum(to):
                raise ValueError("Unstable translation files")
            count += 1
        if not count:
            raise ValueError("No translation files")
        settings = temp / "GakuLoader" / "Configs" / "gakumas.localify" / "localization.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        enabled = {"enabled": True, "replaceFont": True}
        if (legacy / "localizationConfig.json").is_file():
            original = json.loads((legacy / "localizationConfig.json").read_text("utf-8-sig"))
            for key in enabled:
                if isinstance(original.get(key), bool):
                    enabled[key] = original[key]
        settings.write_text(json.dumps(enabled, indent=2), encoding="utf-8")
        for plugin in ("GakuLocalify.dll", "GakuActors.dll"):
            if not (temp / "GakuLoader" / "plugins" / plugin).is_file():
                raise ValueError("Missing upstream plugin " + plugin)
        inventory = {f.relative_to(temp).as_posix(): checksum(f) for f in temp.rglob("*") if f.is_file()}
        receipt = {"translations": count, "files": inventory}
        (temp / "profile-checksums.json").write_text(json.dumps(receipt, indent=2), encoding="utf8")
        if destination.exists():
            raise FileExistsError(destination)
        os.rename(temp, destination)
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("loader", "localify", "actors", "legacy", "destination"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print("Verified local translation files:", stage(**vars(args)))
