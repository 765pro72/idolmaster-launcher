"""Exercise the profile against a disposable tree, never a game installation."""
import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import actors_profile as profile


def rejected(call):
    try:
        call()
    except (OSError, ValueError):
        return
    raise AssertionError("Expected the operation to reject invalid inputs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path)
    parser.add_argument("original", type=Path, help="Backup copy of the standalone localization entry")
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    desktop = args.desktop.resolve(strict=True)
    root = args.work.resolve(strict=True)
    if profile.digest(args.original) != profile.LOCALIFY:
        raise ValueError("Unrecognized original localization version")
    with tempfile.TemporaryDirectory(dir=root, prefix="wardrobe-test-") as temp:
        game = Path(temp) / "fixture"
        game.mkdir()
        entry = game / "version.dll"
        shutil.copy2(args.original, entry)
        foreign = game / "GakuActors"
        clone = game / "unrelated.txt"
        clone.write_bytes(b"preserve")
        with patch.object(profile, "check_closed") as closed:
            foreign.mkdir()
            rejected(lambda: profile.enable(desktop, game))
            foreign.rmdir()
            assert profile.digest(entry) == profile.LOCALIFY
            profile.enable(desktop, game)
            profile.check_current(game)
            assert (game / profile.STATE).is_file()
            rejected(lambda: profile.publish(desktop, game, "../other"))
            index = profile.load(desktop.parent / "LiveLibrary/live-cards.json")
            key = index["cards"]["m_dress_0004_01sc01_00"]["card"]["id"]
            profile.publish(desktop, game, key)
            profile.publish(desktop, game, key)
            card = foreign / "External" / (key + ".json")
            assert profile.load(card)["importMode"] == "direct"
            card.write_text('{"localChange":true}', encoding="utf-8")
            rejected(lambda: profile.publish(desktop, game, key))
            assert profile.load(card).get("localChange")
            profile.restore(game)
            assert profile.digest(entry) == profile.LOCALIFY
            assert clone.read_bytes() == b"preserve"
            assert not foreign.exists() and not (game / profile.STATE).exists()
            assert list((game.parent / profile.BACKUPS).glob("*/after-*/GakuActors/External/" + key + ".json"))
            assert closed.call_count >= 5
            try:
                with profile.transaction() as move:
                    move(entry, game / "original.copy")
                    move(game / "original.copy", clone)
            except FileExistsError:
                pass
            assert profile.digest(entry) == profile.LOCALIFY and clone.read_bytes() == b"preserve"
    print("PASS: pinned host, duplicate/foreign files, checked card, preservation, restore, rollback")


if __name__ == "__main__":
    main()
