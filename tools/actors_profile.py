"""Reversible, file-only GakuLoader + translation + wardrobe profile.

No launcher settings, game cache, accounts, save data or original translations
are edited. Changes to a managed install are preserved alongside its backup.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

if __name__ in ("__main__", "__mp_main__"):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from actors_import import digest, load, atomic_json, inspect

HOST = "e8cc49ee6b5566b6df8518929dda5fd955a0d5ae9bc56b1e54fc4467b06ab3e1"
ACTORS = "6feacd74336ac229dd4b09557876e3ce151d9be4820206c87aaaf646b8255e5b"
LOCALIFY = "0f1e3c06631df026b709c152e992afd0796e97862deda02cbbe50c335ec8f4e4"
PROFILE = "415bb2be16f09fa0ab51b03c85c5248bcd60a34649b10855621f7ef8d5ac5f71"
TOP = ("deps", "GakuLoader", "LICENSE", "LICENSES", "manifests", "THIRD_PARTY_NOTICES.md",
       "WebView2Loader.dll", "GakuActors")
STATE = "stage-pass-profile.json"
DATA = "GakuLoader/UserData/gakumas.localify/overrides/local-files/"
BACKUPS = "StagePass-Backups"


def check_closed():
    result = subprocess.run(["tasklist.exe", "/FI", "IMAGENAME eq gakumas.exe", "/NH", "/FO", "CSV"],
                            capture_output=True, timeout=20, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if b'"gakumas.exe"' in result.stdout.lower():
        raise ValueError("请先关闭学园游戏，当前未切换组件")


def plain(root, path):
    value = root / path
    if (not value.resolve().is_relative_to(root) or value.is_symlink()
            or getattr(value, "is_junction", lambda: False)()):
        raise ValueError("遇到目录链接，停止切换 " + value.name)
    return value


def safe_tree(root):
    if not root.is_dir():
        return
    for path, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            plain(root, Path(path) / name)


def game_folder(desktop):
    registered = (desktop / "game-root.txt").read_text("utf-8-sig").strip()
    if not re.match(r"^[A-Za-z]:[\\/]", registered):
        raise ValueError("请先指定本地游戏目录")
    game = Path(registered).resolve(strict=True)
    if not (plain(game, "gakumas.exe").is_file() and plain(game, "gakumas_Data").is_dir()):
        raise ValueError("找不到已配置的学园游戏")
    return game


def copy_profile(hosted, dest):
    manifest = load(plain(hosted, "profile-checksums.json"))
    files = manifest["files"]
    core = {k: v for k, v in files.items() if not k.startswith("GakuLoader/UserData/")}
    if sha256(json.dumps(core, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode()).hexdigest() != PROFILE:
        raise ValueError("换装包版本或内容发生变化，请重新检查")
    if not manifest["translations"] or len(files) != len(core) + manifest["translations"]:
        raise ValueError("请检查兼容包的汉化清单")
    for name, expected in files.items():
        p = Path(name)
        if (p.is_absolute() or p.drive or ".." in p.parts or ":" in name or
                (name not in core and (not name.startswith(DATA) or p.suffix.lower() not in
                                  ("", ".txt", ".json", ".ttf", ".otf", ".png", ".assetbundle")))):
            raise ValueError("兼容包内容不符合预期")
        source = plain(hosted, p)
        target = plain(dest, p)
        target.parent.mkdir(exist_ok=True, parents=True)
        if target.exists():
            raise ValueError("重复的兼容包文件")
        shutil.copy2(source, target)
        if digest(target) != expected:
            raise ValueError("校验失败 " + p.name)
    return manifest["translations"]


def seed_library(desktop, dest):
    from actors_live import check_kit
    check_kit(desktop)
    for child in ("External", "Import"):
        (dest / child).mkdir(parents=True)
    for name in ("ExternalReference.json", "Import/scspdress.bundle", "Import/target.json"):
        shutil.copy2(plain(desktop, name), dest / name)


def check_current(game):
    if digest(plain(game, "version.dll")) != HOST or digest(plain(game, "GakuLoader/plugins/GakuActors.dll")) != ACTORS:
        raise ValueError("当前入口已经变化，请检查游戏更新或换装组件")
    if not plain(game, "GakuActors/External").is_dir():
        raise ValueError("衣橱尚未接入，请在游戏关闭时启用换装")


def accessory_slots(desktop, manifest):
    # Ask the same Fit indexer as the desktop. A filename alone does not
    # establish that a given material is separable or weighted to the head.
    from actors_wardrobe import check_tools
    check_tools(desktop)
    with tempfile.TemporaryDirectory(prefix="stage-outfit-") as tmp:
        root = Path(tmp)
        out = root / "External"
        out.mkdir()
        shutil.copyfile(plain(desktop, "ExternalReference.json"), root / "ExternalReference.json")
        shutil.copyfile(manifest, out / manifest.name)
        data = inspect(desktop, out).get(manifest.stem)
        if not data or not data.get("canFace") or not data.get("canHair") or not data.get("mask", 0) & 16:
            raise ValueError("这套造型不支持整套替换")
        return data["mask"] & 15


def publish(desktop, game, key, with_slots=False):
    """Register one card in the active profile without overwriting another card."""
    if not re.fullmatch(r"rig_[a-f0-9]{1,16}", key or ""):
        raise ValueError("无法识别所选造型")
    check_current(game)
    for library in (plain(desktop.parent, "LiveLibrary"), desktop):
        manifest = plain(library, "External/" + key + ".json")
        if not manifest.exists():
            continue
        card = load(manifest)
        source = Path(card["source"]).resolve(strict=True)
        models = plain(library, "ExternalModels")
        if not source.is_relative_to(models) or source.name != "SCSP.fbx" or card["game"] != "SCSP":
            raise ValueError("无法定位此搭配的 SCSP 模型")
        if library != desktop:
            from actors_live import verify
            verify(source.parent, card)
        slots = accessory_slots(desktop, manifest) if with_slots else None
        destination = plain(game, "GakuActors/External/" + key + ".json")
        if destination.exists():
            if load(destination) != card:
                raise ValueError("同名搭配已发生变化，旧文件保留")
            return slots
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                         dir=destination.parent, suffix=".tmp") as f:
            tmp = Path(f.name)
            json.dump(card, f, ensure_ascii=False, indent=2)
        try:
            tmp.rename(destination)
        finally:
            tmp.unlink(missing_ok=True)
        return slots
    raise FileNotFoundError("没有匹配的演出卡，请先同步衣橱")


@contextmanager
def transaction():
    """Same-volume renames with reverse-order rollback on a recoverable error."""
    moved = []

    def move(src, dst):
        if os.path.lexists(dst):
            raise FileExistsError("已有文件，未覆盖 " + dst.name)
        src.rename(dst)
        moved.append((src, dst))
    try:
        yield move
    except BaseException:
        for src, dst in reversed(moved):
            if not os.path.lexists(src) and os.path.lexists(dst):
                dst.rename(src)
        raise


def enable(desktop, game):
    check_closed()
    hosted = plain(desktop.parent, "Hosted-Profile")
    entry = plain(game, "version.dll")
    if (game / STATE).is_file():
        check_current(game)
        return "已启用汉化和换装"
    if not entry.exists() or digest(entry) != LOCALIFY:
        raise ValueError("未识别到适配的独立汉化入口，未覆盖文件")
    for name in TOP:
        if os.path.lexists(plain(game, name)):
            raise FileExistsError("发现现有安装，未覆盖 " + name)
    backup_root = plain(game.parent, BACKUPS)
    tag = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
    backup = plain(backup_root, tag)
    stage = backup / "stage"
    stage.mkdir(parents=True)
    count = copy_profile(hosted, stage)
    seed_library(desktop, stage / "GakuActors")
    if digest(stage / "version.dll") != HOST:
        raise ValueError("宿主文件校验失败")
    original = backup / "version.dll"
    shutil.copy2(entry, original)
    if digest(original) != LOCALIFY:
        raise ValueError("原汉化备份校验失败")
    metadata = {"game": str(game), "backup": tag, "translations": count, "original": LOCALIFY}
    atomic_json(backup / STATE, metadata)
    atomic_json(stage / STATE, metadata)
    check_closed()
    with transaction() as move:
        for name in TOP:
            move(stage / name, game / name)
        if digest(entry) != LOCALIFY:
            raise ValueError("汉化入口发生变化")
        move(entry, backup / "original-entry.dll")
        move(stage / STATE, game / STATE)
        move(stage / "version.dll", entry)
        check_current(game)
    return "汉化和换装已启用，下一次本地启动生效"


def restore(game):
    check_closed()
    check_current(game)
    stamp = plain(game, STATE)
    data = load(stamp)
    if data.get("game") != str(game) or not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{8}", data.get("backup", "")):
        raise ValueError("无法核对原始备份")
    backup = plain(plain(game.parent, BACKUPS), data["backup"])
    if load(plain(backup, STATE)) != data:
        raise ValueError("备份记录与当前安装不符")
    original = plain(backup, "original-entry.dll")
    if digest(original) != LOCALIFY or digest(plain(backup, "version.dll")) != LOCALIFY:
        raise ValueError("原汉化备份校验失败")
    for name in TOP:
        path = plain(game, name)
        if not path.exists():
            raise ValueError("当前安装缺少文件 " + name)
        safe_tree(path)
    archive = backup / ("after-" + uuid.uuid4().hex[:8])
    archive.mkdir()
    check_closed()
    with transaction() as move:
        move(game / "version.dll", archive / "version.dll")
        for name in TOP:
            move(game / name, archive / name)
        move(stamp, archive / STATE)
        move(original, game / "version.dll")
        if digest(game / "version.dll") != LOCALIFY:
            raise ValueError("还原校验失败")
    return "已恢复原汉化，衣橱和预设已保留"


def convert_selected(desktop, key):
    """Resolve the currently selected native outfit, including roster aliases."""
    from contextlib import redirect_stdout
    import io
    from actors_live import CARD, convert
    if not CARD.fullmatch(key or ""):
        raise ValueError("请先选择一套可用的造型")
    catalog = load(plain(desktop, "local-wardrobe.json"))["outfits"]
    modules = {row["module"] for row in catalog if row.get("status") == "ready"
               and row.get("card", {}).get("id") == key}
    roster = plain(desktop, "local-scsp.json")
    if roster.is_file():
        modules.update(row["costume"] for row in load(roster)["cards"] if row["id"] == key)
    if len(modules) != 1:
        raise ValueError("请先同步衣橱，再选择对应的服装")
    with redirect_stdout(io.StringIO()):
        issues = convert(desktop, list(modules), False, 1)
    if issues:
        raise ValueError("未通过演出检查，已保留基础搭配。详情见 LiveLibrary 中的检查记录")
    return "演出卡已就绪"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path)
    parser.add_argument("action", choices=("enable", "restore", "publish", "prepare", "convert"))
    parser.add_argument("--card")
    args = parser.parse_args()
    desktop = args.desktop.resolve(strict=True)
    try:
        if args.action == "convert":
            print(convert_selected(desktop, args.card))
            return 0
        game = game_folder(desktop)
        if args.action == "prepare":
            print(publish(desktop, game, args.card, with_slots=True))
        elif args.action == "publish":
            publish(desktop, game, args.card)
            print("造型已准备")
        elif args.action == "enable":
            print(enable(desktop, game))
        else:
            print(restore(game))
    except Exception as exc:
        print(str(exc)[:320])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
