"""Incremental, read-only lookup of model locations in an SCSP Unity cache.

Only ordinary UnityFS files are understood. Keys, game processes, account
files and downloads are not involved. The index stores names and references,
never the binary assets. Old catalogs may label outfits but are optional.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import json
import os
import re
import sqlite3
import struct
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from actors_import import atomic_json

ADDRESS = re.compile(r"[A-Z2-7]{26}")
CAB = re.compile(rb"(?i)CAB-[0-9a-f]{32}")
PREFAB = re.compile(rb"(?i)(m_(?:dress|head|hair|acce)_[a-z0-9_]{1,64})\.prefab\0")
MAX_METADATA = 1024 * 1024
VERSION = 1


def cache_path(value=None):
    if value:
        selected = Path(value).expanduser()
    else:
        selected = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "AppData/LocalLow/BNE/imasscprism"
    for option in (selected / "D", selected / "imasscprism" / "D", selected):
        if option.is_dir() and any(len(p.name) == 2 and p.is_dir() for p in option.iterdir()):
            return option.resolve(strict=True)
    raise FileNotFoundError("Choose the SCSP imasscprism folder or its D subfolder")


def unpack(data, kind, size):
    if not 0 < size <= MAX_METADATA:
        raise ValueError("Unexpected block length")
    if kind in (2, 3):
        import lz4.block
        data = lz4.block.decompress(data, uncompressed_size=size)
    elif kind != 0:
        raise ValueError("Unsupported compression type")
    if len(data) != size:
        raise ValueError("Block length mismatch")
    return data


def headers(stream):
    """Read the UnityFS file directory and serialized object metadata only."""
    first = stream.read(4096)
    start = 4 if first.startswith(b"\xba\x01\0\0UnityFS\0") else 0
    data = first[start:]
    if not data.startswith(b"UnityFS\0"):
        return None
    version = struct.unpack_from(">I", data, 8)[0]
    if version not in (7, 8):
        return None
    end = data.index(b"\0", data.index(b"\0", 12) + 1) + 1
    total, size, expanded, flags = struct.unpack_from(">Q3I", data, end)
    if flags & 0x80 or size > MAX_METADATA or total < size:
        return None
    off = (end + 20 + 15) & ~15
    if off + size <= len(data):
        packed = data[off:off + size]
    else:
        stream.seek(start + off)
        packed = stream.read(size)
    info = unpack(packed, flags & 63, expanded)
    count = struct.unpack_from(">I", info, 16)[0]
    directory = 20 + count * 10
    if not count or directory + 24 > len(info):
        return None
    primary = CAB.match(info, directory + 24)
    if not primary:
        return None
    cab = primary.group().lower().decode()
    obj_size = struct.unpack_from(">Q", info, directory + 12)[0]
    # Prefabs and their references live in the serialized object, never the
    # streamed texture data. Do not decompress large, unrelated asset data.
    if not obj_size:
        return cab, "", []
    # The object of a combined mesh can be several MiB long. Its external
    # references are in the short SerializedFile header before vertex data.
    large = obj_size > MAX_METADATA
    off += size
    if flags & 0x200:
        off = (off + 15) & ~15
    stream.seek(start + off)
    meta = bytearray()
    for i in range(count):
        length, n, mode = struct.unpack_from(">IIH", info, 20 + i * 10)
        if n > MAX_METADATA or not n:
            raise ValueError("Invalid block length")
        meta += unpack(stream.read(n), mode & 63, length)
        if large and len(meta) >= 48:
            version = struct.unpack_from(">I", meta, 8)[0]
            if not 9 <= version <= 24:
                break
            data_offset = (struct.unpack_from(">Q", meta, 32)[0] if version >= 22
                           else struct.unpack_from(">I", meta, 12)[0])
            obj_size = min(obj_size, data_offset, MAX_METADATA)
            large = False
        if len(meta) >= obj_size:
            break
    meta = meta[:obj_size]
    refs = sorted({m.group().lower().decode() for m in CAB.finditer(meta)} - {cab})
    names = []
    for m in PREFAB.finditer(meta):
        # AssetBundle.m_Name is a length-prefixed string. Exclude references
        # embedded in text and asset paths belonging to other prefabs.
        if m.start() >= 4 and struct.unpack_from("<I", meta, m.start() - 4)[0] == len(m.group()) - 1:
            names.append(m.group(1).lower().decode())
    return cab, names[0] if names else "", refs


def item_metadata(item):
    key, size, changed, path = item
    try:
        with open(path, "rb") as stream:
            meta = headers(stream)
        cab, module, refs = meta or ("", "", [])
        return key, size, changed, cab, module, json.dumps(refs)
    except (OSError, ValueError, EOFError, RuntimeError, struct.error, OverflowError):
        return None


def inventory(root):
    for folder in root.iterdir():
        if not re.fullmatch("[A-Z2-7]{2}", folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        if not folder.resolve().is_relative_to(root):
            continue
        with os.scandir(folder) as entries:
            for item in entries:
                if item.name[:2] != folder.name or not ADDRESS.fullmatch(item.name):
                    continue
                if not item.is_file(follow_symlinks=False):
                    continue
                try:
                    stat = item.stat(follow_symlinks=False)
                except OSError:
                    continue
                yield item.name, stat.st_size, stat.st_mtime_ns, item.path


def scan(root, dest, workers=6):
    import lz4.block
    dest.mkdir(parents=True, exist_ok=True)
    if dest.resolve().is_relative_to(root.resolve()):
        raise ValueError("Store the index outside the SCSP data directory")
    name = hashlib.sha256(os.fsencode(str(root))).hexdigest()[:16]
    db = sqlite3.connect(dest / ("index-v%d-%s.db" % (VERSION, name)), timeout=60)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS metadata (address TEXT PRIMARY KEY, size INTEGER, "
                   "changed INTEGER, cab TEXT, module TEXT, refs TEXT)")
        old = {k: (size, t) for k, size, t in db.execute("SELECT address, size, changed FROM metadata")}
        current = set()
        pending = []
        for item in inventory(root):
            key, size, t = item[:3]
            current.add(key)
            if old.get(key) != (size, t):
                pending.append(item)
        if not current:
            raise ValueError("No SCSP cache files. The previous wardrobe has been kept.")
        print("SCAN", len(current), "changed", len(pending), flush=True)
        done = bad = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i in range(0, len(pending), 1000):
                block = pending[i:i+1000]
                rows = [v for v in pool.map(item_metadata, block) if v]
                with db:
                    if len(rows) != len(block):
                        # Do not associate the previous CAB with a changed,
                        # unreadable file. Unindexed paths retry on next sync.
                        parsed = {v[0] for v in rows}
                        db.executemany("DELETE FROM metadata WHERE address=?",
                                       ((v[0],) for v in block if v[0] not in parsed))
                    db.executemany("INSERT OR REPLACE INTO metadata VALUES (?,?,?,?,?,?)", rows)
                bad += len(block) - len(rows)
                done += len(block)
                if done % 5000 == 0 or done == len(pending):
                    print("PROGRESS", done, len(pending), "unreadable", bad, flush=True)
        with db:
            db.executemany("DELETE FROM metadata WHERE address=?", ((k,) for k in old.keys() - current))
        files = {}
        modules = {}
        for address, stamp, cab, module, refs in db.execute(
                "SELECT address, changed, cab, module, refs FROM metadata WHERE cab != '' ORDER BY changed, address"):
            files[cab] = [address, json.loads(refs)]
            if module:
                modules[module] = cab
        # Index v1 initially omitted references of large combined meshes.
        # Revisit only the model graph when updating one of those old indexes.
        revision = db.execute("PRAGMA user_version").fetchone()[0]
        if old and revision < 2:
            touched = set()
            lookup = {v[0]: key for key, v in files.items()}
            while True:
                reachable = {a for v in resolve(files, modules).values() for a in v["bundles"]}
                batch = [(a, *old[a], root / a[:2] / a) for a in reachable - touched
                         if a in old and not files[lookup[a]][1]]
                if not batch:
                    break
                print("UPGRADE", len(batch), flush=True)
                touched.update(a[0] for a in batch)
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for i in range(0, len(batch), 1000):
                        changed = [v for v in pool.map(item_metadata, batch[i:i+1000]) if v and v[5] != "[]"]
                        with db:
                            for address, _, _, cab, _, refs in changed:
                                db.execute("UPDATE metadata SET refs=? WHERE address=?", (refs, address))
                                files[cab] = [address, json.loads(refs)]
        db.execute("PRAGMA user_version = 2")
        print("CACHE", len(files), "modules", len(modules), "reused", len(current) - len(pending), flush=True)
        return files, modules
    finally:
        db.close()


def resolve(files, modules):
    rows = {}
    for name, root in modules.items():
        pending = [root]
        seen = set()
        missing, blobs = [], []
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            if key not in files:
                missing.append(key)
                continue
            address, refs = files[key]
            blobs.append(address)
            pending.extend(refs)
        rows[name] = dict(prefab=files[root][0], bundles=sorted(blobs), missing=sorted(missing))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 13), default=6)
    args = parser.parse_args()
    root = cache_path(args.cache)
    results = resolve(*scan(root, args.output, args.workers))
    if not any(m.startswith("m_dress_") for m in results):
        raise ValueError("No readable dress models. Existing index left untouched.")
    atomic_json(args.output / "model-index.json", results)
    for kind in ("m_head_", "m_hair_", "m_dress_", "m_acce_"):
        matches = [v for k, v in results.items() if k.startswith(kind)]
        print(kind, len(matches), "complete", sum(not v["missing"] for v in matches))


if __name__ == "__main__":
    main()
