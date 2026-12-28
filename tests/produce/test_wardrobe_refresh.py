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

    def native(self, modules):
        modules = ["m_head_01", "m_hair_01_001_00000", *modules]
        nodes = {m: dict(prefab=m, bundles=[m], missing=[]) for m in modules}
        return next(clothes.plan(None, {m: str(self.root) for m in nodes}, nodes,
                                 names={1: "A"}))[0]

    def test_guest_head_hair_and_matching_accessory(self):
        dress = "m_dress_2398_86sl01_00"
        ear = "m_acce_22398_86sl01_00_86"
        hair = "m_hair_86_001_00000"
        row = self.native([dress, "m_head_86", hair, ear,
                           "m_acce_22398_86sl01_00_85", "m_acce_22398_86sl02_00_86"])
        self.assertEqual(row["modules"], ["m_head_86", hair, dress])
        self.assertEqual(row["extras"], [ear])
        self.assertTrue(row["modelOnly"])
        self.assertEqual(row["styleOwner"], 86)
        partial = self.native([dress, hair, ear])
        self.assertTrue(clothes.regressed(row, dict(partial, status="ready")))
        self.assertFalse(clothes.regressed(partial, dict(row, status="ready")))

    def test_guest_hair_only_stays_labelled_as_fitting(self):
        dress = "m_dress_2414_83cmyn_00"
        hair = "m_hair_83_001_00000"
        hat = "m_acce_02414_83cmyn_00_83"
        row = self.native([dress, hair, hat])
        self.assertEqual(row["modules"], ["m_head_01", hair, dress])
        self.assertEqual((row["modelOnly"], row["character"], row["styleOwner"]), (True, 1, 83))
        self.assertEqual(row["extras"], [hat])
        missing = self.native([dress, hair, "m_acce_02414_83cmyn_00_84"])
        self.assertNotIn("styleOwner", missing)
        self.assertTrue(clothes.regressed(row, dict(missing, status="ready")))
        self.assertEqual(missing["extras"], [])

    def test_shared_costume_uses_only_the_preview_wearers_headpiece(self):
        dress = "m_dress_2851_an3tha_00"
        hat = "m_acce_02851_an3tha_00_01"
        parts = [dress, hat, "m_acce_02851_an3tha_00_02", "m_head_02", COMMON]
        row = self.native(parts)
        self.assertEqual(row["extras"], [hat])
        self.assertEqual(row["modules"], ["m_head_01", "m_hair_01_001_00000", dress])
        self.assertTrue(row["modelOnly"])
        self.assertEqual(self.native(parts[::-1]), row)

    def test_native_hair_never_borrows_another_costumes_preset(self):
        row, _ = self.plan(absent=[COMMON])
        self.assertEqual(row["modules"], ["m_head_02", SPECIAL, DRESS])
        self.assertEqual(row["extras"], [BONNET])
        other = "m_hair_02_071_48008"
        nodes = {k: dict(prefab=k, bundles=[k], missing=[])
                 for k in [DRESS, "m_head_02", other, "m_head_01", "m_hair_01_001_00000"]}
        only, _ = next(clothes.plan(None, {m: str(self.root) for m in nodes}, nodes,
                                    names={1: "A", 2: "B"}))
        self.assertTrue(only["modelOnly"])
        self.assertNotIn(other, only["modules"])
        self.assertTrue(clothes.regressed(row, dict(only, status="ready")))

    def test_guest_new_head_cannot_discard_hair_or_actual_accessory(self):
        dress = "m_dress_2414_83cmyn_00"
        hair = "m_hair_83_071_42414"
        hat = "m_acce_02414_83cmyn_00_83"
        row = self.native([dress, hair, hat])
        self.assertEqual(row["modules"][1], hair)
        self.assertEqual(row["styleOwner"], 83)
        complete = self.native([dress, hair, hat, "m_head_83"])
        self.assertEqual(complete["character"], 83)
        self.assertFalse(clothes.regressed(row, dict(complete, status="ready")))
        missing = self.native([dress, hat, "m_head_83", "m_hair_83_001_00000"])
        self.assertTrue(clothes.regressed(row, dict(missing, status="ready")))
        incomplete_card = dict(complete, status="ready", card={"accessories": []})
        self.assertTrue(clothes.regressed(row, incomplete_card))
        self.assertFalse(clothes.regressed(dict(row, card={"accessories": []}), incomplete_card))

    def test_dependency_change_invalidates_even_when_prefab_is_unchanged(self):
        first, parts = self.plan()
        nodes = {m: dict(bundles=[m], missing=[]) for m in parts}
        paths = {m: str(self.root) for m in (*parts, "switch-v1", "switch-v2")}
        nodes[DRESS]["bundles"].append("switch-v1")
        expanded = clothes.preview_inputs(self.desk, first, parts, nodes, paths, {})
        self.assertEqual(len(expanded[DRESS]), 2)
        repeat, parts = self.plan()
        clothes.preview_inputs(self.desk, repeat, parts, nodes, paths, first)
        self.assertEqual(repeat["key"], first["key"])
        self.assertEqual(first["previewGraph"], repeat["previewGraph"])
        new, parts = self.plan()
        nodes[DRESS]["bundles"][-1] = "switch-v2"
        clothes.preview_inputs(self.desk, new, parts, nodes, paths, first)
        self.assertNotEqual(new["key"], first["key"])
        self.assertNotEqual(new["previewGraph"], first["previewGraph"])
        partial, parts = self.plan()
        paths.pop("switch-v2")
        clothes.preview_inputs(self.desk, partial, parts, nodes, paths, new)
        self.assertEqual(partial["status"], "missing")
        self.assertIn("incomplete-preview-graph", partial["missing"])

    def test_aligned_outline_rebuilds_only_matching_geometry(self):
        joints = {"Head", "CHIN", "NOSE"}
        self.assertTrue(clothes._face_outline("FaceLine", joints))
        self.assertFalse(clothes._face_outline("FaceLine", {"Head"}))
        self.assertFalse(clothes._face_outline("face", joints))
        row, _ = self.plan()
        self.assertEqual(clothes.preview_key(self.desk, row), row["key"])
        folder = self.desk / "ExternalModels" / ("wardrobe_" + row["key"] + "_base")
        folder.mkdir(parents=True)
        store.atomic_json(folder / "wardrobe-info.json", {"alignedParts": ["FaceLine"]})
        self.assertNotEqual(clothes.preview_key(self.desk, row), row["key"])

    def test_no_guest_choice_from_a_similar_series_or_producer(self):
        for dress in ("m_dress_2409_85cmyn_00", "m_dress_0000_91pmdl_00"):
            row = self.native([dress, "m_head_85", "m_hair_85_001_00000", "m_acce_02408_85cmyn_00_85",
                               "m_head_91", "m_hair_91_001_00000", "m_acce_00000_91pmdl_00_91"])
            self.assertNotIn("styleOwner", row)
            self.assertEqual(row["extras"], [])
            self.assertEqual(row["status"], "incompatible" if "91pm" in dress else "available")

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
        item.update(module=DRESS)
        with patch.object(live, "reuse", return_value=item["card"]) as reuse:
            self.assertTrue(live.pending_result(self.root, item, row))
            self.assertFalse(live.pending_result(self.root, dict(item, module="other"), row))
            self.assertFalse(live.pending_result(self.root, dict(item, original="other"), row))
            reuse.assert_called_once()
            reuse.return_value = dict(item["card"], slots=8)
            self.assertFalse(live.pending_result(self.root, item, row))
            reuse.side_effect = ValueError("damaged model")
            self.assertFalse(live.pending_result(self.root, item, row))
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
