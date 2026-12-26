"""Offline regression checks. Only temporary synthetic cards are created."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
import actors_import as store
import actors_live as live
import actors_scan as scan
import actors_wardrobe as clothes

DRESS = "m_dress_8007_02abcd_00"
SPECIAL = "m_hair_02_071_48007"
BONNET = "m_acce_08007_02abcd_00_02"
COMMON = "m_hair_02_001_00000"


class Refresh(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.desk = self.root / "GakuActors"
        self.desk.mkdir()

    def plan(self, missing=(), absent=()):
        modules = (DRESS, COMMON, SPECIAL, BONNET, "m_head_01", "m_head_02",
                   "m_hair_01_001_00000", "m_hair_01_071_48007",
                   "m_acce_08007_02abcd_00_01", "m_acce_08007_02diff_00_02")
        nodes = {m: dict(prefab=m, bundles=[m], missing=["incomplete"] if m in missing else [])
                 for m in modules if m not in absent}
        return next(clothes.plan(None, {m: str(self.root) for m in nodes}, nodes,
                                 names={1: "A", 2: "B"}))

    def install(self, row):
        folder = self.desk / "ExternalModels" / ("wardrobe_" + row["key"])
        folder.mkdir(parents=True)
        model = folder / "SCSP.fbx"
        model.write_bytes(b"synthetic")
        card = dict(id="rig_" + row["key"], body=True, accessories=row["extras"])
        store.atomic_json(folder / "wardrobe-info.json", dict(card=card, sha256=store.digest(model)))
        (self.desk / "External").mkdir(exist_ok=True)
        art = folder / "sample.png"
        art.touch()
        store.atomic_json(self.desk / "External" / (card["id"] + ".json"),
                          dict(source=str(model), portrait=str(art), full=str(art)))
        clothes.refresh(self.desk, [row])
        self.assertEqual(row["status"], "ready")
        clothes.report(self.desk, [row])
        return model

    def test_native_pair_requires_owner_dress_and_series(self):
        row, files = self.plan()
        self.assertEqual(row["modules"], ["m_head_02", SPECIAL, DRESS])
        self.assertEqual(row["extras"], [BONNET])
        self.assertFalse(row["modelOnly"])
        self.assertEqual(set(files), set(row["modules"] + [BONNET]))
        row, _ = self.plan(absent=["m_head_02"])
        self.assertTrue(row["modelOnly"])
        self.assertEqual(row["extras"], [])

    def test_incomplete_graph_keeps_verified_outfit_until_recovery(self):
        saved, _ = self.plan()
        self.install(saved)
        for missing, absent in (([DRESS], []), ([BONNET], []), ([], [BONNET]),
                                ([SPECIAL], []), ([], [SPECIAL]), ([], ["m_head_02"])):
            fresh, _ = self.plan(missing, absent)
            if fresh["status"] == "available":
                fresh.update(status="ready", card={"id": "rig_new"})
            previous = clothes.preserved_outfits(self.desk, [fresh])
            counts = clothes.report(self.desk, [fresh], previous)
            self.assertEqual(counts["retained"], 1, (missing, absent))
            restored = store.load(self.desk / "local-wardrobe.json")["outfits"][0]
            self.assertEqual(restored["card"]["id"], saved["card"]["id"])
        previous = clothes.preserved_outfits(self.desk, [])
        self.assertEqual(clothes.report(self.desk, [], previous)["retained"], 1)
        fresh, _ = self.plan()
        clothes.refresh(self.desk, [fresh])
        previous = clothes.preserved_outfits(self.desk, [fresh])
        self.assertFalse(previous)
        self.assertEqual(clothes.report(self.desk, [fresh], previous)["retained"], 0)

    def test_partial_roster_never_replaces_complete_cast(self):
        def roster(keys):
            return dict(cards=[dict(id="test" + str(k), character=k) for k in keys], failures=[])
        index = self.desk / "local-scsp.json"
        self.assertTrue(store.publish_roster(self.desk, roster([1, 2])))
        old = index.read_bytes()
        self.assertFalse(store.publish_roster(self.desk, roster([2])))
        self.assertFalse(store.publish_roster(self.desk, roster([1]), partial=True))
        self.assertEqual(index.read_bytes(), old)
        self.assertTrue(store.publish_roster(self.desk, roster([1, 2, 3])))
        self.assertEqual(next(self.desk.glob("local-scsp-*.bak")).read_bytes(), old)

    def test_missing_shader_normals_use_the_source_winding(self):
        import numpy as np
        cloth = dict(f=[[[0, 1, 2]]], v=[[0, 0, 0], [1, 0, 0], [0, 1, 0]], normals=None)
        record = [("shine", cloth, np.eye(4), ["Dress_test_col"], {})]
        notes = {}
        live.garment_surfaces(record, notes)
        np.testing.assert_allclose(cloth["normals"], [[0, 0, 1]] * 3)
        self.assertEqual(notes["derivedNormals"], ["shine"])
        cloth["normals"] = -cloth["normals"]
        live.garment_surfaces(record, notes)
        np.testing.assert_allclose(cloth["normals"], [[0, 0, -1]] * 3)

    def test_modified_build_is_not_restored(self):
        saved, _ = self.plan()
        self.install(saved).write_bytes(b"unexpected changed file")
        self.assertFalse(clothes.preserved_outfits(self.desk, []))

    def test_incomplete_model_is_not_a_cached_live_success(self):
        row, files = self.plan()
        self.install(row)
        rev = live.source_revision(row, files)
        self.assertTrue(rev)
        self.assertEqual(live.source_revision(row, {DRESS: []}), "")
        folder = self.root / "ExternalModels" / rev
        folder.mkdir(parents=True)
        item = dict(original=row["card"]["id"], card=dict(id="rig_" + rev, poses=2, missed=0))
        (self.root / "External").mkdir()
        (self.root / "External" / ("rig_" + rev + ".json")).write_text("{}")
        for name in live.REQUIRED:
            (folder / name).write_text("example")
        self.assertTrue(live.current_result(self.root, item, row, rev))
        self.assertFalse(live.current_result(self.root, dict(item, original="other"), row, rev))
        self.assertFalse(live.current_result(self.root, item, row, "0000000000000000"))
        (folder / "SCSP.live").unlink()
        self.assertFalse(live.current_result(self.root, item, row, rev))

    def test_unreadable_change_retries_and_drops_stale_entry(self):
        cache = self.root / "D"
        (cache / "AB").mkdir(parents=True)
        filename = cache / "AB" / ("AB" * 13)
        filename.write_bytes(b"old")
        index = self.root / "Index"
        with patch.object(scan, "item_metadata") as read, redirect_stdout(StringIO()):
            read.side_effect = lambda v: (*v[:3], "old", DRESS, "[]")
            self.assertEqual(scan.scan(cache, index, 1)[1][DRESS], "old")
            scan.scan(cache, index, 1)
            self.assertEqual(read.call_count, 1)
            filename.write_bytes(b"publishing")
            read.side_effect = lambda v: None
            self.assertEqual(scan.scan(cache, index, 1), ({}, {}))
            read.side_effect = lambda v: (*v[:3], "new", DRESS, "[]")
            self.assertEqual(scan.scan(cache, index, 1)[1][DRESS], "new")
            self.assertEqual(read.call_count, 3)

    def test_coincident_hand_preserves_fingers_and_geometry(self):
        import numpy as np
        def surface(name, influences):
            p = dict(b=[("LeftHandIndex1", "", np.eye(4)), ("LeftHandIndex2", "", np.eye(4)),
                        ("LeftHandMiddle1", "", np.eye(4))], i=[[0, 1, 2]], w=[influences],
                     v=[[.5, 1, 0]])
            return (name, p, np.eye(4), [], {})
        body = surface("bodyskin", [.7, .3, 0])
        glove = surface("glove", [.9, .1, 0])
        self.assertEqual(live.bind_arm_seams([glove, body]), 1)
        np.testing.assert_allclose(glove[1]["w"], body[1]["w"])
        self.assertEqual(glove[1]["v"], [[.5, 1, 0]])
        other = surface("glove", [0, 0, 1])
        self.assertEqual(live.bind_arm_seams([body, other]), 0)
        self.assertEqual(other[1]["w"], [[0, 0, 1]])


if __name__ == "__main__":
    unittest.main()
