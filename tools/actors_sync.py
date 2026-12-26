"""Discover, refresh and convert the SCSP wardrobe from a local cache, without modifying it."""
from contextlib import contextmanager, redirect_stdout, redirect_stderr
import argparse
import json
import os
from pathlib import Path
import sys
import time
import traceback

# The upstream runtime uses isolated mode. Only add this installation's tools.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from actors_import import atomic_json, load
import actors_scan
import actors_rig
import actors_wardrobe


@contextmanager
def single_writer(folder):
    import msvcrt
    with (folder / "sync.lock").open("a+b") as handle:
        if not handle.tell():
            handle.write(b"1")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


class Reporter:
    def __init__(self, folder, out):
        self.folder, self.out = folder, out
        self.last = 0
        self.line = ""
        self.ready = self.errors = 0

    def write(self, message):
        self.out.write(message)
        self.line += message
        if "\n" in self.line:
            line, self.line = self.line.rsplit("\n", 1)
            tokens = line.split()
            if tokens and tokens[0] == "SCAN":
                self.status("scan", 0, int(tokens[-1]))
            elif tokens and tokens[0] == "Checking":
                self.live = True
            elif getattr(self, "live", False):
                return len(message)
            elif tokens and tokens[0] == "PROGRESS":
                self.status("scan", int(tokens[1]), int(tokens[2]))
            elif tokens and tokens[0] == "CACHE":
                self.status("index")
            elif tokens and tokens[0] == "BIND":
                self.status("bind", 0, int(tokens[1]))
            elif tokens and tokens[0] == "CHECKED":
                self.status("bind", int(tokens[1]), int(tokens[2]))
            elif "scheduled" in tokens:
                self.total = int(tokens[-1])
                self.status("convert", 0, self.total)
            elif tokens and tokens[0].isdecimal():
                self.ready += 1
                if time.monotonic() - self.last >= 1:
                    self.status("convert", int(tokens[0]), getattr(self, "total", 0))
            elif tokens and tokens[0] == "ERROR":
                self.errors += 1
        return len(message)

    def flush(self):
        self.out.flush()

    def status(self, state, done=0, total=0, message=""):
        now = time.monotonic()
        if state == "live" and done not in (0, total) and now - self.last < 0.6:
            return
        self.last = now
        atomic_json(self.folder / "progress.json",
                    dict(state=state, done=done, total=total, added=self.ready, errors=self.errors,
                         message=message, pid=os.getpid(), time=int(time.time())))


def sync(args):
    desktop = args.desktop.resolve(strict=True)
    actors_wardrobe.check_tools(desktop)
    folder = desktop.parent / "ScspIndex"
    folder.mkdir(exist_ok=True)
    with single_writer(folder) as acquired:
        if not acquired:
            return 3
        with (folder / "sync.log").open("w", encoding="utf8") as log:
            reporter = Reporter(folder, log)
            with redirect_stdout(reporter), redirect_stderr(log):
                try:
                    reporter.status("start")
                    file = folder / "settings.json"
                    settings = load(file) if file.exists() else {}
                    catalog = args.catalog or settings.get("catalog")
                    if catalog:
                        catalog = Path(catalog)
                        if (catalog / "catalog_ui.json").is_file():
                            catalog = catalog.resolve()
                        elif args.catalog:
                            raise FileNotFoundError("The selected catalog is missing")
                        else:
                            catalog = None
                    source = args.cache or (None if args.reset_path else settings.get("cache"))
                    cache = actors_scan.cache_path(source)
                    if desktop.is_relative_to(cache):
                        raise ValueError("The model library must be outside the input folder")
                    native = actors_scan.resolve(*actors_scan.scan(cache, folder, args.scan_workers))
                    if not any(k.startswith("m_dress_") and not r["missing"] for k, r in native.items()):
                        raise ValueError("No complete SCSP dress models. Existing cards preserved.")
                    atomic_json(folder / "model-index.json", native)
                    atomic_json(file, dict(cache=str(cache) if source else "", resolved=str(cache),
                                           catalog=str(catalog) if catalog else ""))
                    for name in ("External", "ExternalModels"):
                        actors_wardrobe.contained(desktop, name).mkdir(exist_ok=True)
                    corrected = actors_rig.audit(desktop, cache, native, args.workers, folder / "bindings.json")
                    result = actors_wardrobe.run(desktop, catalog, [cache], not args.index_only and not args.only,
                                                 args.only, args.workers, native=native, quick=not args.audit,
                                                 alignment=corrected, bindings=load(folder / "bindings.json"))
                    if not args.index_only and not args.only and not args.basic_only:
                        from actors_live import convert
                        problems = convert(desktop, [], False, min(3, args.workers),
                                           incremental=not args.audit,
                                           notify=lambda done, total: reporter.status("live", done, total))
                        if problems:
                            info = f"{problems} 套暂时仅供预览"
                            if result:
                                info += "，另有套装待更新"
                            reporter.status("partial", message=info)
                            return result
                    reporter.status("done" if not result else "partial")
                    return result
                except Exception as exc:
                    traceback.print_exc(file=log)
                    reporter.status("error", message=str(exc)[:240])
                    return 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path)
    parser.add_argument("--catalog", type=Path, help="Optional CatalogV1 labels and assembly choices")
    parser.add_argument("--cache", type=Path, help="SCSP folder or its D subfolder")
    parser.add_argument("--reset-path", action="store_true")
    parser.add_argument("--workers", type=int, choices=range(1, 13), default=3)
    parser.add_argument("--scan-workers", type=int, choices=range(1, 13), default=4)
    parser.add_argument("--audit", action="store_true", help="Re-read and verify even unchanged model files")
    parser.add_argument("--basic-only", action="store_true", help="Prepare previews without a LIVE check")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--index-only", action="store_true")
    modes.add_argument("--only", nargs="+")
    result = sync(parser.parse_args())
    return result


if __name__ == "__main__":
    raise SystemExit(main())
