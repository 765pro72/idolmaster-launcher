"""Stage the verified upstream desktop beside an existing launcher without replacing game files."""
import argparse
from hashlib import sha256
from pathlib import Path, PurePosixPath
import os
import shutil
import stat
import tempfile
import zipfile

RELEASE = "v1.1.0"
SHA256 = "c74c0caa9d023b4b8c5c9ba802085742df3a0ac1fae24c0ceeb3379f43c5fe08"
FILES = ("GakuActors.Desktop.exe", "GakuActors.Convert.exe", "ExternalReference.json", "game-root.txt")


def stage(archive, folder, game):
    game = game.resolve(strict=True)
    folder = folder.resolve()
    if not (game / "gakumas.exe").is_file():
        raise ValueError("Select the directory containing gakumas.exe")
    if game == folder or game in folder.parents:
        raise ValueError("Select a new staging folder outside the game")
    if folder.exists():
        raise FileExistsError("Use a new folder. Existing actors and looks are never replaced.")
    folder.parent.mkdir(exist_ok=True, parents=True)
    with archive.open("rb") as stream:
        if sha256(stream.read()).hexdigest() != SHA256:
            raise ValueError("Not the verified GakuActors " + RELEASE + " archive")
        stream.seek(0)
        with zipfile.ZipFile(stream) as bundle:
            stage_dir = Path(tempfile.mkdtemp(dir=folder.parent, prefix="actors-stage-"))
            try:
                seen = set()
                for entry in bundle.infolist():
                    name = entry.filename.replace("\\", "/")
                    parts = PurePosixPath(name).parts
                    if (not parts or parts[0] not in {"GakuActors", "GakuLoader"}
                            or ".." in parts or ":" in name or stat.S_ISLNK(entry.external_attr >> 16)
                            or name.casefold() in seen):
                        raise ValueError("Unexpected member in archive")
                    seen.add(name.casefold())
                    dest = stage_dir.joinpath(*parts)
                    if entry.is_dir():
                        dest.mkdir(parents=True, exist_ok=True)
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(entry) as src, dest.open("xb") as out:
                        shutil.copyfileobj(src, out)
                app = stage_dir / "GakuActors"
                if not all((app / file).is_file() for file in FILES):
                    raise ValueError("Incomplete desktop")
                (app / "game-root.txt").write_text(str(game) + "\n", encoding="utf-8")
                if folder.exists():
                    raise FileExistsError(folder)
                os.rename(stage_dir, folder)
            finally:
                if stage_dir.exists():
                    shutil.rmtree(stage_dir)
    return folder / "GakuActors"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("game", type=Path)
    args = parser.parse_args()
    print(stage(args.archive, args.destination, args.game))
