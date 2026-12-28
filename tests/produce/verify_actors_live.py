"""Read-only check of the installed SCSP LIVE library and optional stage test receipts.

Run with the GakuActors desktop Python. No game process, model export,
network connection or credentials are needed. A valid library on its own
does not constitute an in-game test.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import actors_live as live
from actors_import import load


def applied_and_restored(events, expected, stage=None):
    """Return IDs with a full change followed by a restore of the same actor."""
    accepted = set()
    pending = None
    for row in events:
        action = row["act"]
        if action == "restore":
            if pending:
                card, actor = pending
                if (row.get("actor") == actor and row.get("msg") == "已还原原生造型"):
                    accepted.add(card)
            pending = None
            continue
        pending = None
        card = row.get("card")
        if card not in expected:
            continue
        code, mask = expected[card]
        accepted.discard(card)
        if (action == "wear" and row.get("id") == code and row.get("slots") == mask
                and row.get("msg") == "已应用拼装造型"
                and type(row.get("actor")) is int and row["actor"]
                and type(row.get("scene")) is int and row["scene"]
                and (row.get("stage") or "").startswith("env_3d_live_")
                and (stage is None or stage == row["stage"])):
            pending = card, row["actor"]
    return accepted


def require(test, message):
    if not test:
        raise ValueError(message)


def check_one(library, row, assets, saved):
    revision = live.source_revision(row, assets)
    key = "rig_" + revision
    source = row["card"]["id"]
    require(revision and saved["original"] == source and saved["card"]["id"] == key,
            "stale source or recipe")
    meta = library / "External" / (key + ".json")
    require(meta.resolve() == meta, "linked model index")
    entry = load(meta)
    modules = row["modules"] + row["card"].get("accessories", [])
    require(entry["localModules"] == modules and entry["localOriginal"] == source,
            "source modules have changed")
    outfit = entry["outfit"]
    for slot, module in zip(("head", "hair", "dress"), modules[:3]):
        require(outfit[slot].casefold() == module + ".prefab", "unexpected " + slot)
    stage = entry["localLighting"]["stage"]
    require(stage["recipe"] == live.stage.REVISION, "stale surface processing")
    mask = entry["localSlots"]
    require(type(mask) is int and 0 <= mask <= 15, "invalid accessory mask")
    # Includes the model digest, both poses, full-motion replay, moving face
    # atlas and every texture alias. No stale success on missing files.
    checked = live.reuse(library, row, revision)
    require(checked == saved["card"], "catalog does not match the verified model")
    model = Path(entry["source"])
    require(model.resolve() == model, "linked model file")
    names = Counter(name.lower() for name in re.findall(
        rb'Model:\s*\d+,\s*"Model::([^"\r\n]+)",\s*"Mesh"', model.read_bytes()))
    for name in (b"face", b"mouthline", b"tongue", b"teeth"):
        require(names[name] == 1, "missing or duplicate " + name.decode())
    return key, mask, stage


def inspect(desktop, index, receipts=None, stage_name=None):
    desktop = desktop.resolve(strict=True)
    library = (desktop.parent / "LiveLibrary").resolve(strict=True)
    catalog = load(desktop / "local-wardrobe.json")["outfits"]
    rows = {v["module"]: v for v in catalog if v["status"] == "ready"}
    require(rows and len(rows) == sum(v["status"] == "ready" for v in catalog), "invalid wardrobe")
    require(index["recipe"] == live.VERSION and not index["errors"], "unresolved conversions")
    require(index["cards"].keys() == rows.keys(), "LIVE library does not cover the wardrobe")
    expected, mapping, totals = {}, {}, Counter()
    failures = {}
    for row, assets in live.read_inputs(desktop, rows):
        module = row["module"]
        try:
            key, mask, flags = check_one(library, row, assets, index["cards"][module])
            require(key not in expected, "duplicate performance card")
            expected[key] = module.split("_")[2], mask
            mapping[row["card"]["id"]] = key
            for name in ("animatedMakeup", "accessories", "costumeTeeth", "referenceRenderers",
                         "outfitStates", "collarEdges", "neckGapMm"):
                totals[name] += int(bool(flags.get(name)))
        except (ValueError, TypeError, KeyError, OSError) as exc:
            failures[module] = str(exc)[:220]
    if failures:
        raise ValueError(f"{len(failures)} rejected: {list(failures.items())[:12]}")
    roster = load(desktop / "local-scsp.json")["cards"]
    for item in roster:
        mapping[item["id"]] = index["cards"][item["costume"]]["card"]["id"]
    require(mapping == index["mapping"], "invalid costume or performer routing")
    result = dict(ready=len(expected), cast=len(roster), mappings=len(mapping), features=dict(totals))
    if receipts is not None:
        worn = applied_and_restored(receipts, expected, stage_name)
        missed = sorted(expected[k][0] for k in expected.keys() - worn)
        require(not missed, f"{len(missed)} missing confirmed full changes or restores: {missed[:24]}")
        result["fullChangesAndRestores"] = len(worn)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("desktop", type=Path)
    p.add_argument("--receipts", type=Path, help="Optional LiveQA JSONL from a real one-person LIVE")
    p.add_argument("--stage", help="Only count receipts from this stage")
    args = p.parse_args()
    if args.stage and args.receipts is None:
        p.error("--stage requires --receipts")
    root = args.desktop.resolve(strict=True)
    index = load(root.parent / "LiveLibrary" / "live-cards.json")
    events = None
    if args.receipts:
        events = [json.loads(line) for line in args.receipts.read_bytes().splitlines() if line.strip()]
    print(json.dumps(inspect(root, index, events, args.stage), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
