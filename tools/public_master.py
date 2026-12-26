"""Build offline gameplay indexes from a public Gakumasu YAML snapshot.

The public revision and the game's installed manifest have different meanings.
This never creates a server response, overwrites a player save or stamps an
official manifest. The output is a candidate tree; test it before publishing.
"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import yaml


INDEXES = """IdolCard IdolCardSkin Costume CostumeHead Music SupportCard Item ProduceStory
ProduceCard Produce MeishiBaseAsset PhotoPose PhotoBackground Badge MeishiIllustrationAsset
ProduceItem ProduceDrink ShopItem Story""".split()
PLANS = {"Common": 1, "Plan1": 2, "Plan2": 3, "Plan3": 4, "Plan4": 5, "Unknown": 0}
RARITIES = {"Unknown": 0, "N": 1, "R": 2, "Sr": 3, "Ssr": 4, "Legend": 100}
STAGES = {"AuditionMid1": 16, "AuditionMid2": 17, "AuditionFinal": 18}
AXES = ("Vocal", "Dance", "Visual")
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n",
                    encoding="utf-8", newline="\n")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def enum(value):
    return value.split("_", 1)[1]


def unique(rows, key="id"):
    result = {}
    for row in rows:
        ident = row[key]
        if not ident or ident in result:
            raise ValueError(f"Invalid or duplicate identifier {ident!r}")
        result[ident] = row
    return result


def check_source(root):
    # Git is only used for provenance. Never run a script from the data checkout.
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True, encoding="utf-8").strip()
    if git("status", "--porcelain", "--", "*.yaml"):
        raise ValueError("The snapshot contains local changes")
    revision, date, version = git("log", "-1", "--format=%H %cs %s").split(" ", 2)
    if not re.fullmatch("[a-f0-9]{40}", revision) or not re.fullmatch("[a-f0-9]{64}", version):
        raise ValueError("Unknown public snapshot revision")
    names = git("ls-tree", "--name-only", "HEAD").splitlines()
    if not names or any(not re.fullmatch(r"[A-Za-z0-9_]+\.yaml", n) for n in names):
        raise ValueError("Expected a table-only checkout")
    if any((root / name).is_symlink() or not (root / name).is_file() for name in names):
        raise ValueError("Missing or linked table")
    return {"source": "https://github.com/vertesan/gakumasu-diff", "commit": revision,
            "published": date, "public_master": version, "table_count": len(names)}


class Source:
    def __init__(self, root):
        self.root = root
        self.used = {}

    def rows(self, table):
        path = self.root / (table + ".yaml")
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 128 * 1024 * 1024:
            raise ValueError(f"Invalid table {table}")
        self.used[table] = digest(path)
        # Split only top-level records. Avoid constructing a second copy of the
        # entire node graph when reading the largest 30+ MiB tables.
        block = []
        with path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                if line.startswith("- ") and block:
                    yield self.decode(block, table)
                    block = []
                block.append(line)
        if block:
            yield self.decode(block, table)

    @staticmethod
    def decode(block, table):
        rows = yaml.load("".join(block), Loader=LOADER)
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError(f"Unexpected row in {table}")
        return rows[0]


def route_tables(source, catalog):
    settings = unique(source.rows("ProduceSetting"))
    groups = unique(source.rows("ProduceGroup"))
    routes = {}
    for row in source.rows("Produce"):
        setting = settings[row["produceSettingId"]]
        ident = row["id"]
        if ident not in catalog["route_settings"] or catalog["route_settings"][ident]["steps"] != row["steps"]:
            raise ValueError(f"Review new route or schedule length for {ident}")
        routes[ident] = dict(label=row["name"], steps=row["steps"],
            parameter_cap=row["idolCardParameterGrowthLimit"], split_pair=row["splitPairProduceId"] or None,
            continue_limit=setting["continueCount"], refresh=setting["refreshStaminaRecoveryPermil"],
            audition_refresh=setting["beforeAuditionRefreshStaminaRecoveryPermil"],
            skip_refresh=setting["stepSkipStaminaRecoveryPermil"], rest_limit=row["maxRefreshCount"],
            drink_limit=setting["produceDrinkPossessLimit"], drink_max=setting["produceDrinkPossessMaxLimit"],
            group=next(k for k, g in groups.items() if ident in g["produceIds"]))
        if not all(0 <= routes[ident][k] <= 1000 for k in ("refresh", "audition_refresh", "skip_refresh")):
            raise ValueError(f"Invalid stamina configuration for {ident}")
    if routes.keys() != catalog["route_settings"].keys():
        raise ValueError("Missing scenario")
    catalog["route_settings"] = routes
    excluded = defaultdict(list)
    for row in source.rows("ProduceGroupCharacter"):
        if row["isExcluded"]:
            for route in groups[row["produceGroupId"]]["produceIds"]:
                excluded[route].append(row["characterId"])
    catalog["excluded_characters"] = dict(excluded)
    catalog["self_lessons"] = {r["id"]: [r["stamina"], r["parameter"]] for r in
        source.rows("ProduceStepSelfLesson") if r["progressLevel"] == 1}
    axes = {k: n for n, k in enumerate(("Unknown", *AXES))}
    catalog["open_lessons"] = {r["id"]: [r["stamina"], axes[enum(r["subParameterType"])],
        r["mainParameter"], r["subParameter"], r["star"]] for r in source.rows("ProduceStepOpenLesson")}


def card_tables(source, catalog):
    cards = defaultdict(list)
    customization = {}
    pools = defaultdict(list)
    interval = {}
    base = {}
    card_categories = {}
    card_effects = {}
    unique_cards = set()
    for row in source.rows("ProduceCard"):
        name, level = row["id"], row["upgradeCount"]
        if level in cards[name]:
            raise ValueError(f"Duplicate skill level {name}:{level}")
        cards[name].append(level)
        if row["maxCustomizeCount"]:
            customization[f"{name}:{level}"] = [row["maxCustomizeCount"], row["produceCardCustomizeIds"]]
        flags = ("isInitial", "isRestrict", "libraryHidden", "isInitialDeckProduceCard", "isConversion",
                 "isRefine", "isLimited", "originIdolCardId", "originSupportCardId",
                 "originCharacterId", "originPrimaStellaIdolCardId")
        if not level and not any(row[k] for k in flags):
            base[name] = (PLANS[enum(row["planType"])], RARITIES[enum(row["rarity"])])
            card_categories[name] = enum(row["category"])
            card_effects[name] = sorted({tag.split("-")[2] for tag in row["effectGroupIds"]
                                         if tag.startswith("effect_group-visible-exam_")})
            if row["noDeckDuplication"]:
                unique_cards.add(name)
    for key in sorted(cards):
        cards[key].sort()
        plan, rarity = base.get(key, (0, 0))
        if plan in (1, 2, 3, 4):
            if rarity in (2, 3):
                pools[str(plan)].append(key)
            if rarity in (2, 3, 4) and 1 in cards[key]:
                interval[key] = [plan, rarity]
    if any(len(pools[str(plan)]) < 3 for plan in (2, 3, 4)):
        raise ValueError("Empty reward pool")
    catalog.update(card_levels=dict(cards), interval_cards=interval, lesson_reward_cards=dict(pools),
                   card_categories=card_categories, card_effects=card_effects,
                   unique_cards=sorted(unique_cards), custom_cards=customization,
                   custom_prices={f"{r['id']}:{r['customizeCount']}": r["producePoint"]
                                  for r in source.rows("ProduceCardCustomize")})
    drinks = defaultdict(list)
    rarities = {}
    for row in sorted(source.rows("ProduceDrink"), key=lambda r: r["id"]):
        plan = PLANS[enum(row["planType"])]
        if plan in (1, 2, 3, 4) and not row["libraryHidden"] and not row["originSupportCardId"]:
            drinks[str(plan)].append(row["id"])
            rarities[row["id"]] = RARITIES[enum(row["rarity"])]
    catalog.update(event_reward_drinks=dict(drinks), drink_rarity=rarities)


def idol_tables(source, catalog):
    growth, stamina, limits, signatures = (defaultdict(list) for _ in range(4))
    item_upgrades = {}
    items = {r["id"]: (r["isUpgraded"], r["isExamEffect"]) for r in source.rows("ProduceItem")}
    def attributes(row, suffix=""):
        return [row["produce" + axis + suffix] for axis in AXES]
    def ranked(table):
        for row in source.rows(table):
            yield row["id"], int(row["rank"].split("__")[-1]), {enum(e) for e in row["effectTypes"]}, row
    for key, rank, effects, row in ranked("IdolCardPotential"):
        if "InitialProduceItemChange" in effects:
            if key in item_upgrades:
                raise ValueError("Ambiguous P-item promotion for " + key)
            item_upgrades[key] = rank
        rates = attributes(row, "GrowthRatePermil")
        if any(rates):
            growth[key].append([rank, rates])
        if "ProduceStamina" in effects:
            stamina[key].append([rank, row["effectValue"]])
    for key, rank, effects, row in ranked("IdolCardLevelLimitStatusUp"):
        values = attributes(row)
        if "ProduceCardUpgrade" in effects:
            signatures[key].append(rank)
        hp = row["effectValue"] if "ProduceStamina" in effects else 0
        if hp or any(values):
            limits[key].append([rank, values, hp])
    decks = unique(source.rows("ExamInitialDeck"))
    idols, bonuses = {}, {}
    for row in source.rows("IdolCard"):
        key = row["id"]
        potential, limit = row["idolCardPotentialId"], row["idolCardLevelLimitStatusUpId"]
        normal, upgraded = row["beforeProduceItemId"], row["afterProduceItemId"]
        if (normal == upgraded or items.get(normal) != (False, True)
                or items.get(upgraded) != (True, True) or potential not in item_upgrades):
            raise ValueError(f"Unresolved starting P-item for {key}")
        if row.get("beforeLevelLimitProduceItemId") or row.get("afterLevelLimitProduceItemId"):
            raise ValueError(f"Additional level-limit item rules required for {key}")
        bonuses[key] = dict(attributes=attributes(row), base=attributes(row, "GrowthRatePermil"),
            initial_item=[normal, upgraded, item_upgrades[potential]],
            potential=sorted(growth[potential]), potential_stamina=sorted(stamina[potential]),
            limit_bonuses=sorted(limits[limit]), signature_ranks=sorted(signatures[limit]))
        style = row["examInitialDeckId"].removeprefix("initial_deck-")
        special = "card_play_aggressive" if style == "aggressive" else style
        starters = {}
        for group in ("produce_default", "produce_006", "produce_007"):
            name = style if group == "produce_default" else special
            base = decks[f"initial_deck-{group}-{name}"]
            ids = base["produceCardIds"]
            levels = base["produceCardUpgradeCounts"] or [0] * len(ids)
            if len(ids) != len(levels) or not ids:
                raise ValueError(f"Invalid initial deck for {key}")
            deck = [[row["produceCardId"], 0, 2]] + [[c, u, 1] for c, u in zip(ids, levels)]
            if any(level not in catalog["card_levels"].get(name, ()) for name, level, _ in deck):
                raise ValueError(f"Missing card level for {key} {group}")
            starters[group] = deck
        plan = PLANS[enum(row["planType"])]
        if plan not in (2, 3, 4) or row["produceStamina"] < 1:
            raise ValueError(f"Unknown plan or invalid stamina for {key}")
        idols[key] = dict(character=row["characterId"], plan=plan, skin=row["originalIdolCardSkinId"],
            stamina=row["produceStamina"], lesson_style=special, opening_decks=starters,
            deck=starters["produce_007"], audition_difficulty_id=row["produceStepAuditionDifficultyId"])
    if not catalog["idols"].keys() <= idols.keys():
        raise ValueError("Snapshot would drop existing idols")
    catalog.update(idols=idols, idol_growth=bonuses)


def audition_tables(source, catalog):
    exams = {}
    for row in source.rows("ProduceStepAuditionDifficulty"):
        ident, route = row["id"], row["produceId"]
        if route not in catalog["route_settings"]:
            continue
        action = STAGES[enum(row["stepType"])]
        n, rank = row["number"], row["rankThreshold"]
        key = f"{route}:{action}:{ident}:{n}:{rank}"
        if key in exams or not n:
            raise ValueError(f"Invalid audition {key}")
        exams[key] = dict(id=ident, route=route, action=action, number=n, rank=rank,
            parameter_baseline=row["parameterBaseLine"] or None, base_score=row["baseScore"] or None,
            vote_baseline=row["voteCountBaseLine"], vote_requirement=row["voteCount"],
            npc_group=row["produceExamBattleNpcGroupId"] or None,
            battle_config=row["produceExamBattleConfigId"] or None,
            gimmick_group=row["produceExamGimmickEffectGroupId"] or None,
            star_score_baseline=row["starScoreBonusBaseLine"] or None)
    battles = {r["battle_config"] for r in exams.values() if r["battle_config"]}
    groups = {r["npc_group"] for r in exams.values() if r["npc_group"]}
    curves, npcs = defaultdict(list), defaultdict(list)
    for r in source.rows("ProduceExamBattleScoreConfig"):
        curves[r["id"]].append([r["parameter"], [r[k + "Permil"] for k in ("vocal", "dance", "visual")]])
    configs = {}
    for r in source.rows("ProduceExamBattleConfig"):
        if r["id"] in battles:
            curve = r["produceExamBattleScoreConfigId"]
            if len(curves[curve]) < 2:
                raise ValueError(f"Missing exam score curve {curve}")
            configs[r["id"]] = dict(turns=r["turn"], score_config=curve, score_curve=sorted(curves[curve]))
    for r in source.rows("ProduceExamBattleNpcGroup"):
        if r["id"] in groups:
            npcs[r["id"]].append(dict(number=r["number"], character=r["characterId"] or None,
                mob=r["produceExamBattleNpcMobId"] or None, score_min=r["scoreMin"] or None,
                score_max=r["scoreMax"] or None))
    for rows in npcs.values():
        rows.sort(key=lambda r: r["number"])
    if battles != configs.keys() or groups != npcs.keys():
        raise ValueError("Missing battle or opponent groups")
    catalog.update(audition_difficulties=exams, audition_battles=configs, audition_npc_groups=dict(npcs))


STAT_EFFECTS = {
    "VocalAddition": 1, "DanceAddition": 2, "VisualAddition": 3,
    "VocalGrowthRateAddition": 7, "DanceGrowthRateAddition": 8, "VisualGrowthRateAddition": 9,
    "StaminaRecoverFix": 13, "StaminaRecoverMultiple": 14, "MaxStaminaAddition": 23,
    "ProducePointAddition": 39, "LessonSpChangeRatePermilAddition": 54,
    "LessonVocalSpChangeRatePermilAddition": 55, "LessonDanceSpChangeRatePermilAddition": 56,
    "LessonVisualSpChangeRatePermilAddition": 57, "LessonSpChangeRatePermilDown": 58,
    "ProduceCardSelectRerollCountUp": 87, "ShopRerollCountUp": 109,
    "ProduceCardExcludeCountUp": 110,
}
START_STATS = {1: 200, 2: 201, 3: 202, 7: 203, 8: 204, 9: 205, 23: 221, 39: 230,
               87: 311, 109: 811, 110: 314}
STAT_TRIGGERS = {"p_trigger-start_refresh", "p_trigger-end_step_event_school",
                 "p_trigger-end_step_event_activity", "p_trigger-end_audition",
                 "p_trigger-start_present", "p_trigger-start_shop"}


def support_tables(source, catalog, effects):
    opening, heals, actions = {}, {}, {}
    for row in source.rows("ProduceSkill"):
        if enum(row["produceType"]) != "Unknown":
            continue
        skill, level = row["id"], str(row["level"])
        common = enum(row["planType"]) == "Common" and enum(row["produceSplitType"]) == "Unknown"
        for n in range(1, 4):
            effect = effects.get(row[f"produceEffectId{n}"])
            if not effect or effect["effectValueMin"] != effect["effectValueMax"]:
                continue
            kind = STAT_EFFECTS.get(enum(effect["produceEffectType"]))
            value = effect["effectValueMin"]
            trigger = row[f"produceTriggerId{n}"]
            rate = row[f"activationRatePermil{n}"] or 1000
            if common and kind in (1, 2, 3, 39) and value and (
                    trigger in STAT_TRIGGERS or trigger.startswith("p_trigger-end_lesson-")):
                actions.setdefault(skill, {}).setdefault(level, []).append(
                    [trigger, kind, value, rate, row["activationCount"]])
            if common and kind == 13:
                heals.setdefault(skill, {})[level] = [trigger, value, rate, row["activationCount"]]
            if trigger not in {"p_trigger-produce_start-initial", "p_trigger-produce_start-no_description"}:
                continue
            if rate != 1000 or not value:
                continue
            if kind in START_STATS:
                opening.setdefault(skill, {}).setdefault(level, []).append([START_STATS[kind], value])
            elif kind in (54, 55, 56, 57, 58):
                tags = (608, 609, 610) if kind in (54, 58) else (608 + kind - 55,)
                opening.setdefault(skill, {}).setdefault(level, []).extend(
                    [tag, -value if kind == 58 else value] for tag in tags)
    supports, memories = {}, {}
    for axis in (*AXES, "Assist"):
        rows = source.rows("SupportCardProduceSkillLevel" + axis)
        for row in sorted(rows, key=lambda r: (r["supportCardId"], r["produceSkillId"],
                                             r["produceSkillLevel"], r["supportCardLevel"], r["order"])):
            supports.setdefault(row["supportCardId"], []).append([
                row["supportCardLevel"], row["order"], row["produceSkillId"], row["produceSkillLevel"]])
    for row in source.rows("MemoryAbility"):
        level = str(row["level"])
        values = opening.get(row["skillId"], {}).get(level)
        if values:
            memories.setdefault(row["id"], {})[level] = values
    catalog.update(support_opening=supports, memory_opening=memories, start_skill_effects=opening,
                   recovery_skills=heals, action_skills=actions)


def event_tables(source, catalog, effects):
    buckets = ["events", "final_events", "legend_events", "business_events"]
    expected = {name for tab in buckets for name in catalog[tab]}
    details = {r["id"]: r["produceStepEventSuggestionIds"]
               for r in source.rows("ProduceStepEventDetail") if r["id"] in expected}
    needed = {v for row in details.values() for v in row}
    if expected != details.keys():
        raise ValueError(f"Missing events: {expected - details.keys()}")
    suggestions = unique(row for row in source.rows("ProduceStepEventSuggestion") if row["id"] in needed)
    for tab in buckets:
        for name in catalog[tab]:
            options = []
            for sid in details[name]:
                row = suggestions[sid]
                if not row["alwaysSuccessful"]:
                    raise ValueError("Unsupported conditional outcome: " + sid)
                option = dict(point_cost=row["producePoint"], stamina_cost=row["stamina"],
                              card=row["produceCardId"], upgrade=row["produceCardUpgradeCount"],
                              effects=[], reward_sets=[])
                for key in row["produceEffectIds"]:
                    effect = effects[key]
                    kind = enum(effect["produceEffectType"])
                    if kind in ("ProduceRewardSet", "ProduceCardChange", "ProduceCardChangeSelect"):
                        what = {"ProduceCard": 1, "ProduceDrink": 3}[enum(effect["produceResourceType"])]
                        entry = dict(resource=what, upgrade=int("-upgrade_1-" in key), effect=key)
                        if kind != "ProduceRewardSet":
                            entry.update(change=True, change_effect=36 if kind == "ProduceCardChange" else 132)
                        if effect["pickCountMin"] != effect["pickCountMax"]:
                            raise ValueError(f"Variable reward count not supported: {key}")
                        entry["count"] = effect["pickCountMin"] or 1
                        entry["choice"] = enum(effect["pickRangeType"])
                        # The public table omits the server lottery. Its identifiers
                        # retain the explicit category and effect hints shown by the UI.
                        if what == 1 and kind == "ProduceRewardSet":
                            if "-r_or_higher_active-" in key or "-active_skill-" in key:
                                entry["category"] = "ActiveSkill"
                            elif "-r_or_higher_mental-" in key or "-mental_skill-" in key:
                                entry["category"] = "MentalSkill"
                        if what == 1:
                            focus = next((part for part in key.split("-") if part.startswith("exam_")), "")
                            if focus:
                                entry["focus"] = focus
                        option["reward_sets"].append(entry)
                    else:
                        if kind not in STAT_EFFECTS or effect["effectValueMin"] != effect["effectValueMax"]:
                            raise ValueError(f"Unknown event effect: {key}")
                        option["effects"].append([STAT_EFFECTS[kind], effect["effectValueMin"]])
                options.append(option)
            if not options:
                raise ValueError("Unavailable event: " + name)
            catalog[tab][name] = options


def index_tables(source, installed, out):
    changes = {}
    for name in INDEXES:
        previous = installed / "masterTrans" / (name + ".json")
        index = read_json(previous) if previous.is_file() else {"data": []}
        known = {x["id"] for x in index["data"]}
        count = len(known)
        path = source.root / (name + ".yaml")
        source.used[name] = digest(path)
        # Only the first id of each top-level mapping is indexed; descriptions,
        # scripts and translations stay out of the local launcher index.
        with path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                if not line.startswith("- "):
                    continue
                if not line.startswith("- id: "):
                    raise ValueError(f"Unrecognized {name} primary key")
                value = line[6:].strip()
                if not re.fullmatch(r"[A-Za-z0-9_\-.:/]+", value):
                    value = yaml.load(line, Loader=LOADER)[0]["id"]
                if not isinstance(value, str) or not value:
                    raise ValueError("Invalid identifier in " + name)
                if (value in known or name == "Item" and not value.startswith(("item_", "item-"))
                        or name == "ProduceCard" and not value.startswith("p_card-")
                        or name in ("PhotoPose", "PhotoBackground") and "demon" in value):
                    continue
                known.add(value)
                index["data"].append({"id": value})
        changes[name] = [count, len(known)]
        write_json(out / "masterTrans" / (name + ".json"), index)
    return changes


def wardrobe_table(source, installed, out, revision):
    table = read_json(installed / "live-cast-catalog.json")
    actors = {row["id"]: row for row in table["actors"]}
    heads = unique(source.rows("CostumeHead"))
    hair = {(row["owner"], row["hair"]): row for row in table["hairstyles"]}
    costumes = {row["id"]: row for row in table["costumes"]}
    by_motif = defaultdict(set)
    for row in source.rows("Character"):
        name = row["id"]
        if name in actors or not row["isPlayable"]:
            continue
        head = heads.get(row["liveCostumeHeadId"] or row["normalCostumeHeadId"])
        body = row["liveCostumeId"] or row["normalCostumeId"]
        if head and head["faceAssetId"] and head["hairAssetId"] and body:
            actors[name] = dict(id=name, name=row["lastName"] + row["firstName"], story=False,
                                face=head["faceAssetId"], hair=head["hairAssetId"], body=f"mdl_chr_{body}_body")
    for ident, head in sorted(heads.items()):
        key, asset = head["characterId"], head["hairAssetId"]
        actor = actors.get(key)
        if (actor and head["faceAssetId"] == actor["face"] and asset != actor["hair"]
                and asset.startswith("mdl_chr_" + key + "-") and re.fullmatch(r"mdl_chr_[a-z0-9-]+_hair", asset)):
            hair.setdefault((key, asset), dict(owner=key, hair=asset, name=head["name"] or ident))
    for row in source.rows("Costume"):
        key, owner, motif = row["id"], row["characterId"], row["motifId"]
        if motif:
            by_motif[motif].add(owner)
        if key in costumes or owner not in actors or "CostumeFeatureType_Live" in row["invalidCostumeFeatureTypes"]:
            continue
        if not re.fullmatch(r"[a-z0-9-]+", key):
            raise ValueError("Invalid costume ID")
        item = dict(id=key, name=row["name"] or key, motif=motif, owner=owner, order=int(row["order"]),
                    body="mdl_chr_" + key + "_body")
        asset = heads.get("costume_head_" + key, {}).get("hairAssetId")
        if (owner, asset) in hair:
            item["hair"] = asset
        costumes[key] = item
    for row in costumes.values():
        motif = row["motif"]
        if motif in by_motif or "exclusive" not in row:
            row["exclusive"] = bool(motif) and by_motif[motif] == {row["owner"]}
    table["actors"] = sorted(actors.values(), key=lambda v: (v["story"], v["id"]))
    table["costumes"] = sorted(costumes.values(), key=lambda v: (v["owner"], v["order"], v["id"]))
    table["hairstyles"] = list(hair.values())
    table["public_master_revision"] = revision
    write_json(out / "live-cast-catalog.json", table)
    return {key: len(table[key]) for key in ("actors", "costumes", "hairstyles")}


def build(root, installed, destination):
    source = Source(root)
    info = check_source(root)
    if destination.exists():
        raise FileExistsError("Choose a fresh output folder")
    installed = installed.resolve(strict=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if installed in destination.resolve().parents:
        raise ValueError("Use an output directory outside the installation")
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix="catalog-") as temp:
        out = Path(temp) / "candidate"
        catalog = read_json(installed / "produce_catalog.json")
        info["before"] = digest(installed / "produce_catalog.json")
        info["indexes"] = index_tables(source, installed, out)
        info["wardrobe"] = wardrobe_table(source, installed, out, info["commit"])
        for operation in (route_tables, card_tables, idol_tables, audition_tables):
            print(operation.__name__, flush=True)
            operation(source, catalog)
        effects = unique(source.rows("ProduceEffect"))
        support_tables(source, catalog, effects)
        event_tables(source, catalog, effects)
        catalog["public_master_revision"] = info["commit"]
        write_json(out / "produce_catalog.json", catalog)
        info["gameplay"] = {key: len(catalog[key]) for key in (
            "idols", "card_levels", "support_opening", "route_settings", "audition_difficulties",
            "audition_battles", "audition_npc_groups")}
        info["tables_sha256"] = source.used
        info["created_at"] = datetime.now(timezone.utc).isoformat()
        info["outputs_sha256"] = {p.relative_to(out).as_posix(): digest(p) for p in out.rglob("*.json")}
        if check_source(root) != {k: info[k] for k in ("source", "commit", "published", "public_master", "table_count")}:
            raise ValueError("Source changed while building")
        write_json(out / "public-master-index.json", info)
        os.rename(out, destination)
        print(json.dumps(info["gameplay"], ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("yaml", type=Path, help="Clean checkout of vertesan/gakumasu-diff")
    parser.add_argument("installed", type=Path, help="Existing mitm folder with gameplay and cast catalogs")
    parser.add_argument("destination", type=Path, help="New candidate folder")
    args = parser.parse_args()
    build(args.yaml, args.installed, args.destination)
