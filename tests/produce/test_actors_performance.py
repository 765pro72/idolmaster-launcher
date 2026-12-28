"""Local wardrobe performance and interrupted publication checks."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import actors_profile as profile
import actors_live as live
import actors_sync as sync
from actors_import import atomic_json, load


class Playback(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.lib = self.root / "LiveLibrary"
        self.desk = self.root / "GakuActors"
        self.index = self.root / "ScspIndex"
        for path in [self.lib, self.desk, self.index]:
            path.mkdir()
        self.a = self.desk / "local-wardrobe.json"
        self.b = self.lib / "live-cards.json"
        self.key = "rig_1234567890abcdef"
        self.rig = self.lib / "External" / (self.key + ".json")
        self.card = dict(localOriginal="item", localModule="dress", localSlots=0,
                         localLighting={"stage": {"recipe": live.stage.REVISION}},
                         localRecipe=live.VERSION,
                         source=str(self.lib / "ExternalModels" / self.key[4:] / "SCSP.fbx"))
        self.data = {}
        self.data["preview"] = dict(outfits=[dict(module="dress", status="ready", card=dict(id="item"))])
        live.save_manifest(self.lib, {"dress": dict(module="dress", original="item",
                           card=dict(id=self.key, slots=0))}, [], {}, self.data)
        self.assertFalse(self.b.exists())
        sync.publish_pair(self.desk, self.lib, self.data)

    def test_verified_empty_mask_and_mismatches(self):
        def slots():
            return profile.verified_slots(self.lib, self.rig, self.card)
        self.assertEqual(slots(), 0)
        for k, v in [("localSlots", 7), ("localSlots", True), ("localSlots", -1),
                     ("localOriginal", "old"), ("localModule", "other"), ("localLighting", {}),
                     ("localRecipe", "old"), ("source", "not-the-same-model")]:
            with patch.dict(self.card, {k: v}):
                self.assertIsNone(slots())
        self.data["live"]["mapping"]["item"] = "elsewhere"
        atomic_json(self.b, self.data["live"])
        self.assertIsNone(slots())

    def test_reversible_scsp_only(self):
        path = self.desk / "TranslatorFit.json"
        config = dict(version=1, sources={"SCSP": dict(strandContact=True, reflectionGain=1.2),
                                           "UMA": dict(strandContact=True)}, **{"global": {}})
        atomic_json(path, config)
        profile.tune_hair(self.desk, True)
        profile.tune_hair(self.desk, True)
        current = load(path)
        self.assertEqual(current["sources"]["SCSP"], profile.FAST_HAIR)
        current["sources"]["SCSP"]["eyeFollow"] = 80
        atomic_json(path, current)
        profile.tune_hair(self.desk, False)
        config["sources"]["SCSP"]["eyeFollow"] = 80
        self.assertEqual(load(path), config)

    def test_live_skirt_variant_is_reversible_and_does_not_edit_source(self):
        card = dict(game="SCSP", localModule="m_dress_0858_19gcrv_00")
        variant = lambda c: profile.playback_variant(self.desk, self.key, c)
        self.assertEqual(variant(card), (self.key, card))
        profile.tune_hair(self.desk, True)
        key, fast = variant(card)
        self.assertNotEqual(key, self.key)
        self.assertEqual(fast, dict(card, dynamicSkirt=False))
        self.assertNotIn("dynamicSkirt", card)
        self.assertEqual(variant(card), (key, fast))
        for explicit in (dict(card, dynamicSkirt=True), dict(card, game="MLTD"),
                         dict(card, localModule="m_dress_2429_26desr_00")):
            self.assertEqual(variant(explicit), (self.key, explicit))
        profile.tune_hair(self.desk, False)
        self.assertEqual(variant(card), (self.key, card))

    def test_manual_change_kept(self):
        profile.tune_hair(self.desk, True)
        path = self.desk / "TranslatorFit.json"
        config = load(path)
        config["sources"]["SCSP"]["reflectionGain"] = 1.1
        atomic_json(path, config)
        with self.assertRaises(ValueError):
            profile.tune_hair(self.desk, False)
        self.assertEqual(load(path), config)

    def test_reject_mismatched_or_lost_live(self):
        for issue in ["mismatch", "missing", "legacy"]:
            attempt = copy.deepcopy(self.data)
            if issue == "mismatch":
                attempt["live"]["mapping"]["item"] = "different"
            elif issue == "missing":
                attempt["live"]["cards"].clear()
            else:
                del attempt["live"]["cards"]["dress"]["card"]["slots"]
            with self.assertRaises(ValueError):
                sync.publish_pair(self.desk, self.lib, attempt)
            self.assertEqual(load(self.a), self.data["preview"])
            self.assertEqual(load(self.b), self.data["live"])

    def test_restore_first_file_when_second_write_fails(self):
        update = copy.deepcopy(self.data)
        for row in update.values():
            row["new"] = 1
        def fail(path, data):
            if path == self.b:
                raise OSError("test interrupted write")
            atomic_json(path, data)
        with patch.object(sync, "atomic_json", fail), self.assertRaises(OSError):
            sync.publish_pair(self.desk, self.lib, update)
        self.assertEqual(load(self.a), self.data["preview"])
        self.assertEqual(load(self.b), self.data["live"])
        sync.publish_pair(self.desk, self.lib, update)
        self.assertEqual(load(self.b), update["live"])

    def test_recover_after_abrupt_exit(self):
        journal = self.index / "pending-wardrobe.json"
        first = dict(self.data["preview"], new=2)
        second = dict(self.data["live"], new=3)
        atomic_json(journal, dict(before=[load(self.a), load(self.b)],
                                  after=[sync._fingerprint(x) for x in [first, second]]))
        atomic_json(self.a, first)
        sync.recover_pair(self.desk, self.lib)
        self.assertEqual(load(self.a), self.data["preview"])
        self.assertFalse(journal.exists())


if __name__ == "__main__":
    unittest.main()
