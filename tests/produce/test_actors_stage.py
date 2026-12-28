"""Regression cases for the local LIVE exporter. No game, character or service needed."""
import copy
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import actors_contour as contour
import actors_live as live
import actors_stage as stage
import install_wardrobe
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_actors_live import applied_and_restored

try:
    import numpy as np
except ImportError:
    np = None


def model(label, bone, tex="01_face_00_col", count=1):
    xyz = np.array([[-.02, 0., 0.], [.02, 0., 0.], [0., .03, 0.], [0., 0., .02]])
    part = dict(v=xyz, f=[np.array([[0, 1, 2], [0, 1, 3]])[:count]], uv=xyz[:, :2],
                i=np.array([[0, 1]] * 4), w=np.array([[1., 0.]] * 4),
                b=[(bone, "", np.eye(4)), ("unused", "", np.eye(4))])
    return label, part, np.eye(4), [tex], {k: np.zeros_like(xyz) for k in "AIUEO"}


@unittest.skipIf(np is None, "Requires NumPy from the conversion runtime")
class Mouth(unittest.TestCase):
    def test_keep_mouth_weighted_copy_in_either_order(self):
        for label in ("teeth", "mouthline", "tongue"):
            real, ghost = model(label, "MOUTH"), model(label, "Head")
            for pair in ([real, ghost], [ghost, real]):
                audit = {}
                result = stage.oral_parts(pair, audit)
                self.assertEqual(len(result), 1)
                self.assertIs(result[0], real)
                self.assertEqual(audit["oralOverlaps"], [label])

    def test_distinct_expressions_and_mixed_weights_are_preserved(self):
        real, ghost = model("mouthline", "MOUTH"), model("mouthline", "Head")
        ghost[4]["O"][0, 0] = .00001
        self.assertEqual(len(stage.oral_parts([real, ghost], {})), 2)
        ghost[4]["O"].fill(0)
        ghost[1]["w"][2] = [.3, .7]
        self.assertEqual(len(stage.oral_parts([real, ghost], {})), 2)
        self.assertEqual(len(stage.oral_parts([real, real, ghost], {})), 3)

    def test_covered_cavity_checks_coordinates_motion_and_multiplicity(self):
        face = model("face", "Head", count=2)
        cavity = model("mouth_inner", "MOUTH")
        cavity[1]["f"][0][0] = (1, 0, 2)
        cavity[4]["eye_L_close"] = np.full((4, 3), .0006)
        cavity[4]["O"][0, 0] = .000001
        self.assertEqual(len(stage.oral_parts([cavity, face], {})), 1)
        cavity[4]["O"][0, 0] = .00001
        self.assertEqual(len(stage.oral_parts([cavity, face], {})), 2)
        cavity[4]["O"].fill(0)
        cavity[1]["f"][0][0] = (0, 2, 3)
        self.assertEqual(len(stage.oral_parts([cavity, face], {})), 2)
        cavity[1]["f"][0][0] = (0, 1, 2)
        cavity[1]["v"][1][0] += .0000001
        self.assertEqual(len(stage.oral_parts([cavity, face], {})), 2)
        cavity = model("mouth_inner", "MOUTH", count=2)
        cavity[1]["f"][0][1] = (0, 1, 2)
        self.assertEqual(len(stage.oral_parts([cavity, face], {})), 2)

    def test_animated_costume_teeth_keep_their_original_texture(self):
        t = "Acce_71234_01TEST_01_col"
        stock = model("teeth", "MOUTH")
        costume = model("teeth", "MOUTH", t)
        # The closed poses may differ. Test the open I pose in source space.
        costume[1]["v"][0, 0] += .015
        costume[4]["I"][0, 0] -= .015
        for pair in ([costume, stock], [stock, costume]):
            audit = {}
            result = stage.oral_parts(pair, audit)
            self.assertEqual(len(result), 1)
            self.assertIs(result[0], costume)
            self.assertEqual(audit["costumeTeeth"], t)
        minimal = copy.deepcopy(stock)
        minimal[4].clear()
        minimal[4]["I"] = stock[4]["I"]
        self.assertIs(stage.oral_parts([minimal, costume], {})[0], costume)
        for different in ("angle", "owner", "incomplete"):
            other = copy.deepcopy(costume)
            if different == "angle":
                other[4]["I"].fill(0)
            if different == "owner":
                other[3][0] = "Acce_71234_01TEST_02_col"
            if different == "incomplete":
                other[4].pop("E")
            self.assertEqual(len(stage.oral_parts([stock, other], {})), 2)


@unittest.skipIf(np is None, "Requires NumPy from the conversion runtime")
class Wearables(unittest.TestCase):
    def attached(self, mesh, bone, tex, animated=False, align=False):
        name, data, _, textures, shapes = model(mesh, bone, tex)
        audit = {}
        old = copy.deepcopy(data)
        new, paths = stage.attach(name, data, textures, shapes if animated else {}, audit, align=align)
        for field in ("i", "w", "v", "uv"):
            np.testing.assert_array_equal(old[field], data[field])
        return new, paths[0], audit.get("accessories", [{}])[0].get("route")

    def test_nonstandard_part_names_and_face_details(self):
        for slot, role in [("0", "headwear"), ("1", "glasses"), ("2", "earring"), ("9", "facewear")]:
            tex = "Acce_" + slot + "1234_01test_01_col"
            new, albedo, kind = self.attached("nonstandard", "acce", tex)
            self.assertRegex(new, "^" + role + r"_\d+$")
            self.assertEqual((albedo, kind), (tex, role))
        self.assertEqual(self.attached("pearl", "acce", "01_face_1234_col")[2], "facewear")
        self.assertEqual(self.attached("face", "Head", "01_face_00_col", True)[2], None)
        self.assertEqual(self.attached("p", "Head", "Acce_11234_col")[2], "glasses")
        self.assertEqual(self.attached("p", "Head", "unknown")[2], None)

    def test_movable_mesh_is_never_relabelled_as_a_rigid_head_slot(self):
        tex = "Acce_01234_01test_01_col"
        self.assertEqual(self.attached("cap", "HAIR_Back_R_A0", tex),
                         ("cap", "ornament_hair_" + tex + "_bound", "hair"))
        self.assertEqual(self.attached("ribbon", "Ribbon_L_A0", tex, align=True),
                         self.attached("ribbon", "acce_local_Ribbon_L_A0", tex, align=True))
        self.assertEqual(self.attached("ribbon", "Ribbon_L_A0", tex)[2], "skinned")
        self.assertTrue(self.attached("pearl", "acce", "01_face_1234_col")[1].startswith("Acce_9_"))
        self.assertEqual(self.attached("scarf", "Spine2", "Acce_31234_01test_01_col")[2], "skinned")
        self.assertEqual(self.attached("teeth", "MOUTH", "Acce_71234_01test_01_col", True)[2], "oral")
        self.assertTrue(self.attached("ear_opacity", "acce", tex)[0].startswith("opacity_"))

    def test_reflection_uses_the_original_hair_before_attachments(self):
        cap = model("cap", "HAIR", "Acce_00001_col")
        body = model("body", "Spine", "Dress_0001_col")
        hair = model("frontHair", "HAIR", "01_hair_03_col")
        parts = [body, cap, hair]
        contour.primary_strand(parts, {})
        self.assertEqual(parts, [body, hair, cap])


class Makeup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.model = self.root / "SCSP.fbx"
        self.parts = {"head": "m_head_01.prefab", "acce9": "m_acce_91234_demo.prefab"}
        self.layer = self.model.with_suffix(".facewear")
        self.layer.mkdir()
        self.name = "01_face_00_col.png"
        (self.root / self.name).write_bytes(b"plain")
        (self.layer / self.name).write_bytes(b"same actor full face")
        (self.layer / "manifest.json").write_text(json.dumps(
            dict(prefab=self.parts["acce9"], texture="01_face_1234_col")), encoding="utf8")

    def test_owner_and_source_are_verified_before_changes(self):
        with self.assertRaises(ValueError):
            stage.bind_makeup(self.model, dict(self.parts, head="m_head_02.prefab"), {})
        self.assertTrue(self.layer.exists())
        self.assertEqual((self.root / self.name).read_bytes(), b"plain")

    def test_animated_makeup_does_not_leave_a_rigid_layer(self):
        audit = {}
        with patch("PIL.Image.open") as image:
            image.return_value.__enter__.return_value.configure_mock(format="PNG", width=256, height=256)
            self.assertTrue(stage.bind_makeup(self.model, self.parts, audit))
            self.assertEqual(image.return_value.__enter__.return_value.verify.call_count, 2)
        self.assertEqual(audit["animatedMakeup"]["sha256"], sha256(b"same actor full face").hexdigest())
        self.assertFalse(self.layer.exists())
        self.assertEqual((self.root / "SCSP.source-facewear" / "unpainted.png").read_bytes(), b"plain")
        stage.check_files(self.root, {"stage": audit})
        (self.root / self.name).write_bytes(b"bad")
        with self.assertRaises(ValueError):
            stage.check_files(self.root, {"stage": audit})
        self.layer.mkdir()
        with self.assertRaisesRegex(ValueError, "rigid"):
            stage.check_files(self.root, {"stage": audit})

    def test_alias_bytes_and_paths(self):
        self.layer.rename(self.root / "inactive")
        lighting = {"stage": {}, "attachmentMaps": {"alias": "texture"}}
        for name in ("alias.png", "texture.png"):
            (self.root / name).write_bytes(b"pixels")
        stage.check_files(self.root, lighting)
        (self.root / "texture.png").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "differs"):
            stage.check_files(self.root, lighting)
        with self.assertRaisesRegex(ValueError, "name"):
            stage.check_files(self.root, {"stage": {}, "attachmentMaps": {"../alias": "texture"}})

    def test_installation_and_cache_revision(self):
        self.assertIn("actors_stage", install_wardrobe.SCRIPTS)
        row = dict(module="dress", key="abc", modules=["head", "hair"], card={})
        assets = {"head": [("1", "")], "hair": [("2", "")]}
        current = live.revision_of(row, assets)
        with patch.object(stage, "REVISION", "another"):
            self.assertNotEqual(live.revision_of(row, assets), current)


class Lighting(unittest.TestCase):
    def test_noise_lookup_uses_the_bound_source_and_keeps_other_maps(self):
        from types import SimpleNamespace
        def ref(name):
            return SimpleNamespace(read=lambda: SimpleNamespace(m_Name=name))
        tex = {"11_hair_00_Rnoise.png": b"x", "79_hair_00_Rnoise.png": b"y",
               "Hair_RingMask.png": b"ring", "79_hair_00_col.png": b"rgb"}
        picked = live._hair_noise(tex, [ref("79_hair_Rnoise"), ref("79_hair_00_Rnoise")])
        self.assertEqual(picked, {k: v for k, v in tex.items() if v != b"x"})
        self.assertIs(live._hair_noise(picked, []), picked)
        for sources in ([], [None], [ref("80_hair_Rnoise")],
                        [ref("79_hair_Rnoise"), ref("11_hair_Rnoise")]):
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                live._hair_noise(tex, sources)


class LiveReceipts(unittest.TestCase):
    def setUp(self):
        self.expected = {"rig_123": ("0022", 5)}
        self.wear = dict(act="wear", id="0022", card="rig_123", slots=5, scene=-2, actor=-4,
                         stage="env_3d_live_demo", msg="已应用拼装造型")
        self.restore = dict(act="restore", actor=-4, msg="已还原原生造型")

    def check(self, *rows):
        return applied_and_restored(rows, self.expected, self.wear["stage"])

    def test_only_confirm_full_current_look_with_same_actor_restore(self):
        self.assertEqual(self.check(self.wear, self.restore), {"rig_123"})
        self.assertFalse(self.check(self.wear))
        self.assertFalse(self.check(self.wear, dict(self.restore, actor=-5)))
        self.assertFalse(self.check(self.wear, dict(act="stop"), self.restore))
        self.assertFalse(self.check(self.wear, dict(self.restore, msg="当前人物没有外部搭配")))
        for change in (dict(card="rig_old"), dict(slots=0), dict(id="0042"), dict(scene=None),
                       dict(stage="env_3d_live_elsewhere"), dict(msg="已保留原生头部并应用外部身体和服饰")):
            with self.subTest(change=change):
                self.assertFalse(self.check(dict(self.wear, **change), self.restore))

    def test_reject_requires_a_real_retry(self):
        initial = [self.wear, self.restore, dict(self.wear, act="reject"), self.restore]
        self.assertFalse(self.check(*initial))
        self.assertEqual(self.check(*initial, self.wear, self.restore), {"rig_123"})


if __name__ == "__main__":
    unittest.main()
