"""Check registered native cards in small batches. No game access or game data changes."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import shutil
import sys
import tempfile
from collections import Counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from actors_import import load, atomic_json, inspect
from actors_wardrobe import check_tools, contained, BODY
from actors_sync import single_writer


def validate_batch(desktop, keys):
    with tempfile.TemporaryDirectory(prefix="outfit-index-") as tmp:
        folder = Path(tmp)
        (folder / "External").mkdir()
        shutil.copyfile(desktop / "ExternalReference.json", folder / "ExternalReference.json")
        for key in keys:
            name = key + ".json"
            path = contained(desktop / "External", name)
            source = Path(load(path)["source"]).resolve(strict=True)
            if not source.is_relative_to(desktop / "ExternalModels"):
                raise ValueError("Unregistered model path " + key)
            shutil.copyfile(path, folder / "External" / name)
        result = inspect(desktop, folder / "External")
        if set(result) != set(keys):
            raise ValueError("Mismatched index, missing " + str(set(keys) - set(result)))
        return result


def rebuild(desktop, workers):
    check_tools(desktop)
    folder = contained(desktop.parent, "ScspIndex")
    with single_writer(folder) as acquired:
        if not acquired:
            raise ValueError("衣橱正在同步，请在同步结束后再试")
        book = load(desktop / "local-wardrobe.json")
        roster = desktop / "local-scsp.json"
        items = load(roster)["cards"] if roster.is_file() else []
        for row in book["outfits"]:
            if row.get("status") == "ready":
                items.append(row["card"])
        keys = sorted({c["id"] for c in items})
        if not keys or not all(re.fullmatch(r"rig_[0-9a-f]{1,16}", k) for k in keys):
            raise ValueError("Missing or invalid cards")
        slots = {}
        groups = [keys[i:i+36] for i in range(0, len(keys), 36)]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for index in pool.map(lambda group: validate_batch(desktop, group), groups):
                for key, row in index.items():
                    if not row.get("canFace") or not row.get("canHair") or not row["mask"] & BODY:
                        raise ValueError("Missing actor components " + key)
                    slots[key] = row["mask"] & 15
                print(len(slots), "/", len(keys), flush=True)
        if len(slots) != len(keys):
            raise ValueError("Incomplete accessory index")
        for row in book["outfits"]:
            if row.get("status") == "ready":
                row["card"]["slots"] = slots[row["card"]["id"]]
        atomic_json(folder / "card-slots.json", slots)
        atomic_json(desktop / "local-wardrobe.json", book)
        print("Checked", len(slots), "cards", dict(Counter(slots.values())), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 7), default=2)
    args = parser.parse_args()
    rebuild(args.desktop.resolve(strict=True), args.workers)
