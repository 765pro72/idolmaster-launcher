"""Standalone, offline tests. No player files or game processes are required."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import actors_live as live
import actors_repair as repair
import install_wardrobe

try:
    import numpy as np
except ImportError:
    np = None


class RetryPolicy(unittest.TestCase):
    def setUp(self):
        self.row = dict(key="abc1", module="dress", modules=["head", "hair", "dress"],
                        card=dict(id="rig_abc1", accessories=["hat"]))
        self.materials = {k: [(k + ".bundle", None)] for k in ("head", "hair", "dress", "hat")}

    def run_build(self, outcomes, old=None):
        self.attempts = []

        def publish(*args):
            self.attempts.append(args[-1])
            result = outcomes[len(self.attempts) - 1]
            if isinstance(result, Exception):
                raise result
            return result

        with patch.object(live, "reuse", return_value=old), patch.object(live, "_publish", publish):
            return live.build(None, None, self.row, self.materials)

    def test_previous_card_and_first_pass(self):
        self.assertEqual(self.run_build([], {"id": "old"}), {"id": "old"})
        self.assertFalse(self.attempts)
        self.assertEqual(self.run_build(["ok"]), "ok")
        self.assertEqual(self.attempts, [set()])
        self.assertIn("actors_repair", install_wardrobe.SCRIPTS)

    def test_only_verified_rejections_retry_and_accumulate(self):
        for first, second, step2 in (("cap", "trim", "trim"), ("sleeves", "sleeves", "palm")):
            issues = [live.RejectedSource("verifier", code) for code in (first, second)]
            self.assertEqual(self.run_build([*issues, "ok"]), "ok")
            self.assertEqual(self.attempts, [set(), {first}, {first, step2}])

    def test_integrity_unknown_and_io_errors_are_terminal(self):
        for error in (OSError("Missing jaw rim"), ValueError("Missing eye plane"),
                      live.RejectedSource("unknown", None)):
            with self.assertRaises(type(error)):
                self.run_build([error])
            self.assertEqual(self.attempts, [set()])

    def test_repeated_diagnostic_and_budget(self):
        for codes, limit in ((["cap"] * 2, 2), (["sleeves"] * 3, 3),
                             (["cap", "trim", "jaw", "pivot", "web", "gloves"], 6)):
            with self.assertRaises(live.RejectedSource):
                self.run_build([live.RejectedSource("source", code) for code in codes])
            self.assertEqual(len(self.attempts), limit)

    def test_last_verifier_line(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            self.assertEqual(repair.log_cause(work), "")
            log = work / "model" / "verification" / "errors.log"
            log.parent.mkdir(parents=True)
            log.write_text("Earlier check\nMissing hair UV mesh: bloom\n\n", "utf-8")
            self.assertEqual(repair.reason(repair.log_cause(work)), "emission")
            self.assertIsNone(repair.reason("Unsupported action"))


def renderer(owner, no, name, mat="skin"):
    mesh = Obj(m_Name=name, m_SubMeshes=[1])
    skin = Obj(m_GameObject=Obj(path_id=100 + no), m_Mesh=Obj(read=lambda: mesh),
               m_Materials=[Obj(read=lambda: Obj(m_Name=mat))])
    return Obj(type=Obj(name="SkinnedMeshRenderer"), assets_file=owner, path_id=no, read=lambda: skin)


class SelectSource(unittest.TestCase):
    def test_matching_name_and_material_do_not_erase_different_ribbons(self):
        own = Obj(name="hat", container=["s/m_acce_01.prefab"])
        aux = Obj(name="extra", container=[])
        objs = [renderer(own, 1, "Ribbon"), renderer(aux, 1, "Ribbon"), renderer(aux, 2, "Ribbon")]
        env = Obj(objects=objs)
        with patch.object(repair, "_surface_key", side_effect=[b"left", b"right", b"left"]):
            chosen = repair.select_renderers(env, ["m_acce_01"], {"prefab"}, {})
        self.assertEqual(chosen.objects, objs[:2])

    def test_separate_complete_hair_prefab_must_not_replace_the_selected_hair(self):
        hair = [("fronthair", 3, b"a"), ("backhair", 7, b"b")]
        groups = {
            "owner": ({"m_hair_79_001"}, hair),
            "reference": ({"m_hair_28_013"}, [("fronthair", 13, b"x"), ("backhair", 9, b"y")]),
            "extension": ({"m_hair_12_032"}, hair[:1]),
            "mixed": ({"m_hair_28_012", "m_acce_0"}, hair),
        }
        selected = ["m_dress_2745", "m_hair_79_001"]
        self.assertEqual(repair._reference_files(groups, selected), {"reference"})
        self.assertFalse(repair._reference_files(groups, selected + ["m_hair_28_013"]))
        groups["owner"] = ({"m_hair_79_001"}, hair[1:])
        self.assertFalse(repair._reference_files(groups, selected))

    def test_prefab_duplicates_are_local_and_material_specific(self):
        own = Obj(name="head", container=["s/m_head_01.prefab"])
        aux = Obj(name="extra", container=[])
        objs = [renderer(own, 1, "Eye"), renderer(aux, 1, "Eye(Clone)"),
                renderer(aux, 2, "Eye", "patch"), renderer(aux, 3, "Strand")]
        env = Obj(objects=objs, other=42)
        audit = {}
        self.assertIs(repair.select_renderers(env, ["m_head_01"], set(), audit), env)
        with patch.object(repair, "_surface_key", return_value=("eye", 100, b"match")):
            chosen = repair.select_renderers(env, ["m_head_01"], {"prefab"}, audit)
        self.assertEqual(chosen.objects, [objs[0], *objs[2:]])
        self.assertEqual(chosen.other, 42)
        self.assertEqual(len(env.objects), 4)
        self.assertEqual(audit["excludedRenderers"], 1)

    def test_switch_state_keeps_shared_pieces(self):
        owner = Obj(name="suit", container=["m_dress_001.prefab"],
                    objects={i: Obj(type=Obj(name="GameObject"), path_id=i) for i in (101, 102, 103)})
        script = Obj(path_id=42, read=lambda: Obj(m_ClassName="SwitchModel"))
        states = [dict(listMesh=[dict(m_FileID=0, m_PathID=i) for i in ids])
                  for ids in ((101, 102), (102, 103))]
        info = dict(m_Enabled=True, switchID="VOYGER01", switchUnitData=states)
        control = Obj(type=Obj(name="MonoBehaviour"), path_id=7, assets_file=owner,
                      read=lambda: Obj(m_Script=script), read_typetree=lambda: info)
        env = Obj(objects=[control, *(renderer(owner, i, "Piece" + str(i)) for i in (1, 2, 3))])
        audit = {}
        selected = repair.select_renderers(env, ["m_dress_001"], {"panels"}, audit)
        self.assertEqual([o.path_id for o in selected.objects], [7, 1, 2])
        self.assertEqual(audit["switch"]["index"], 0)
        states[0]["listMesh"][0]["m_FileID"] = 1
        with self.assertRaisesRegex(ValueError, "Unresolved"):
            repair.select_renderers(env, ["m_dress_001"], {"panels"}, {})

    def test_empty_shoes_controller_does_not_hide_the_real_switch(self):
        module = "m_dress_2675_jrsybk_00"
        owner = Obj(name="suit", container=[module + ".prefab"],
                    objects={i: Obj(type=Obj(name="GameObject"), path_id=i) for i in (101, 102)})
        script = Obj(path_id=3, read=lambda: Obj(m_ClassName="SwitchModel"))

        def controller(path, refs):
            states = [dict(listMesh=[dict(m_FileID=0, m_PathID=i)]) for i in refs]
            data = dict(m_Enabled=True, switchID="Shoes", switchUnitData=states)
            return Obj(type=Obj(name="MonoBehaviour"), path_id=path, assets_file=owner,
                       read=lambda: Obj(m_Script=script), read_typetree=lambda: data)

        dummy = controller(10, (0, 0))
        real = controller(11, (101, 102))
        meshes = [renderer(owner, 1, "Shoes"), renderer(owner, 2, "RoomShoes")]
        for controls in ((dummy, real), (real, dummy)):
            env = Obj(objects=[*controls, *meshes])
            selected = repair.active_state(env, [module], {})
            self.assertEqual(selected.objects, [*controls, meshes[0]])
        env = Obj(objects=[dummy, *meshes])
        self.assertIs(repair.active_state(env, [module], {}), env)
        for ids in ((0, 102), (101, 999)):
            with self.assertRaisesRegex(ValueError, "Unresolved"):
                repair.active_state(Obj(objects=[controller(10, ids), *meshes]), [module], {})

    def test_state_uses_selected_prefab_and_preserves_shared_parts(self):
        owner = Obj(name="hairbundle", container=["hair/m_hair_01_020_00000.prefab"],
                    objects={i: Obj(type=Obj(name="GameObject"), path_id=i) for i in (101, 102, 103)})
        script = Obj(path_id=3, read=lambda: Obj(m_ClassName="SwitchModel"))
        states = [dict(listMesh=[dict(m_FileID=0, m_PathID=i) for i in ids])
                  for ids in ((101, 102), (102, 103), ())]
        info = dict(m_Enabled=True, switchID="NightP_hair", switchUnitData=states)
        control = Obj(type=Obj(name="MonoBehaviour"), path_id=7, assets_file=owner,
                      read=lambda: Obj(m_Script=script), read_typetree=lambda: info)
        env = Obj(objects=[control, *(renderer(owner, i, "Piece" + str(i)) for i in (1, 2, 3, 4))])
        self.assertIs(repair.active_state(env, ["m_hair_02"], {}), env)
        plan = {}
        chosen = repair.active_state(env, ["m_hair_01_020_00000"], plan)
        self.assertEqual([o.path_id for o in chosen.objects], [7, 1, 2, 4])
        self.assertEqual(plan["outfitStates"]["m_hair_01_020_00000"]["hidden"], 1)
        info["switchID"] = "Bag"
        self.assertIs(repair.active_state(env, ["m_hair_01_020_00000"], {}), env)
        info.update(switchID="NightP_hair", switchMaterialRenderer=[1])
        self.assertIs(repair.active_state(env, ["m_hair_01_020_00000"], {}), env)

    def test_unowned_recolour_must_match_all_source_meshes(self):
        hair = [("front", 30, b"a"), ("back", 80, b"b")]
        stud = [("earring", 3, b"abc")]
        groups = {
            "own": ({"m_dress_1234"}, [("bodyskin", 10, b"c")]),
            "hair": ({"m_hair_01"}, hair),
            "ear": ({"m_acce_20441"}, stud),
            "extra": (set(), list(reversed(hair))),
            "mixed": (set(), hair + stud),
            "shared": (set(), hair[:1]),
            "different": (set(), [("earring", 3, b"def")]),
            "duplicate": (set(), stud),
            "foreign": ({"m_dress_0987"}, [("bodyskin_bs_b", 8, b"d")]),
            "prop": ({"m_dress_1111"}, [("ribbon", 5, b"e")]),
        }
        chosen = ["m_dress_1234", "m_acce_20441", "m_hair_01"]
        self.assertEqual(repair._reference_files(groups, chosen), {"extra", "duplicate", "foreign"})
        self.assertFalse(repair._reference_files(groups, chosen[1:]))
        self.assertFalse(repair._reference_files(groups, ["m_dress_unknown"]))
        self.assertFalse(repair._reference_files(groups, chosen + ["m_dress_0987"]))

    def test_emissive_pass_is_not_another_hairstyle(self):
        bloom, main = Obj(m_Name="M_Hair_01_bloom"), Obj(m_Name="m_hair_01")
        self.assertEqual(repair.label("frontHair", [bloom], {"emission"}), "emission_frontstrand")
        for mats in ([], [main], [main, bloom]):
            self.assertIsNone(repair.label("frontHair", mats, {"emission"}))
        self.assertIsNone(repair.label("frontHair", [bloom], set()))


@unittest.skipIf(np is None, "use the desktop Python for geometry tests")
class Geometry(unittest.TestCase):
    def test_local_pivot_uses_the_hair_bind_once(self):
        mat = np.array([[0., 0., -1., 0.], [-1., 0., 0., 1.35],
                        [0., 1., 0., -.01], [0., 0., 0., 1.]])
        offset = (-.09, 0., .01)
        audit = {}
        center = repair.controller_space(offset, {"pivot"}, audit, lambda: mat)
        np.testing.assert_allclose(center, (-.01, 1.44, -.01))
        self.assertEqual(audit["centerSource"], "hairBind")
        self.assertEqual(repair.controller_space(center, {"pivot"}, {}, None), center)
        self.assertEqual(repair.controller_space(offset, set(), {}, None), offset)
        mat[1, 3] = float("inf")
        with self.assertRaisesRegex(ValueError, "hair bind"):
            repair.controller_space(offset, {"pivot"}, {}, lambda: mat)

    def test_reflection_preserves_hair_and_caps_correction(self):
        mesh = np.zeros((20, 7))
        mesh[:, 4:7] = [.1, 1., 0.]
        old = mesh.copy()
        meshes = dict(frontHair=mesh, backHair=mesh)
        (x, y, z), _ = repair.reflection((0., .99, 0.), .1, meshes, None, {"cap"}, {})
        self.assertAlmostEqual(y, .915)
        ctr, radius = repair.reflection((1., 3., 4.), .1, meshes, lambda: (0., 1., 0.), {"pivot", "crown"}, {})
        self.assertEqual(ctr, (0., 1., 0.))
        self.assertAlmostEqual(radius, .104)
        with self.assertRaisesRegex(ValueError, "outside"):
            repair.reflection(ctr, .1, meshes, lambda: (0., 1.3, 0.), {"pivot"}, {})
        np.testing.assert_array_equal(mesh, old)

    def test_web_seams_retain_material_and_never_weld_distinct_tips(self):
        def piece(name, x, indices, weights):
            bones = ["RightHand", "RightHandIndex1", "RightHandMiddle1", "RightHandIndex3", "RightHandMiddle3"]
            p = dict(b=[(b, None, np.eye(4)) for b in bones], v=[[x, 1.35, 0.]], i=[indices], w=[weights])
            return name, p, np.eye(4), [name], {}
        seam = [piece("bodyskin", .63001, [1, 2, 0, 0], [.52, .48, 0, 0]),
                piece("sleeve", .63002, [1, 0, 0, 0], [.9, .1, 0, 0])]
        self.assertEqual(repair._seams(seam, True), 1)
        left, right = (part[1] for part in seam)
        for key in ("i", "w", "v"):
            np.testing.assert_array_equal(left[key], right[key])
        self.assertEqual(left["i"][0, 0], 0)
        self.assertAlmostEqual(left["w"].sum(), 1.)
        self.assertNotEqual(seam[0][3], seam[1][3])
        tips = [piece("finger", .63, [j, 0, 0, 0], [1, 0, 0, 0]) for j in (3, 4)]
        self.assertEqual(repair._seams(tips), 0)

    def test_lining_clips_edges_preserving_winding_morph_uv_and_binding(self):
        v = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]])
        p = dict(v=v.copy(), f=[[[0, 1, 2]]], uv=v[:, :2], normals=[[0, 0, 1]] * 3,
                 i=[[j, 0, 0, 0] for j in range(3)], w=[[1, 0, 0, 0]] * 3)
        morph = {"fold": v * .15}
        def distance(pts):
            return pts[..., 0] + pts[..., 1] - .25
        self.assertEqual(repair._rim(p, morph, distance(v) < 0, distance), 2)
        self.assertEqual(p["f"][0].shape, (2, 3))
        self.assertTrue(np.all(distance(p["v"]) >= 0))
        a, b, c = p["v"][p["f"][0]].transpose(1, 0, 2)
        areas = np.cross(b - a, c - a)[:, 2]
        self.assertTrue(np.all(areas > 0))
        self.assertAlmostEqual(areas.sum(), 1 - .25 ** 2, places=4)
        np.testing.assert_allclose(p["uv"], p["v"][:, :2])
        np.testing.assert_allclose(morph["fold"], p["v"] * .15)
        np.testing.assert_allclose(p["w"].sum(1), 1)
        np.testing.assert_allclose((v[p["i"]] * p["w"][..., None]).sum(1), p["v"])
        with self.assertRaisesRegex(ValueError, "No exterior"):
            repair._rim(p, morph, np.ones(4, dtype=bool), distance)

    def test_missing_fingers_require_matching_wrist(self):
        def bone(name, x):
            bind = np.eye(4)
            bind[0, 3] = -x
            return (name, None, bind)
        digits = ["RightHand" + d + str(i) for d in ("Thumb", "Index", "Middle", "Ring", "Pinky")
                  for i in range(1, 4)]
        p = dict(b=[bone("RightHand", .60)], v=np.array([[.68, 1.3, 0.]] * 20),
                 i=np.zeros((20, 4), dtype=int), w=np.array([[1., 0, 0, 0]] * 20))
        self.assertIsNone(repair._covered_hand(p, "Right", digits, {}))
        ref = {d: bone(d, .65) for d in digits}
        ref["RightHand"] = bone("RightHand", .62)
        with self.assertRaisesRegex(ValueError, "Incompatible"):
            repair._covered_hand(p, "Right", digits, ref)
        self.assertEqual(len(p["b"]), 1)
        ref["RightHand"] = p["b"][0]
        self.assertEqual(repair._covered_hand(p, "Right", digits, ref), "closedGrip")
        np.testing.assert_allclose(p["w"].sum(1), 1)
        self.assertTrue(np.all(p["w"][:, 0] > .85))


@unittest.skipIf(np is None, "Requires NumPy")
class AnkleWeights(unittest.TestCase):
    def test_terminal_weights_fold_to_the_same_toe_only(self):
        names = [("LeftFoot", ""), ("LeftToe", "LeftFoot"), ("LeftToe_null", "LeftToe"),
                 ("RightToe", ""), ("RightToe_null", "RightToe")]
        p = dict(b=[(n, parent, np.eye(4)) for n, parent in names],
                 i=np.array([[0, 1, 2, 0], [4, 3, 0, 0], [0, 1, 0, 0]]),
                 w=np.array([[.2, .4, .4, 0.], [.08, .92, 0., 0.], [.9, .1, 0., 0.]]))
        before = p["w"].copy()
        self.assertEqual(repair.fold_toe_tips([("top", p)]), 1)
        np.testing.assert_array_equal(p["i"][0], [1, 0, 0, 0])
        np.testing.assert_allclose(p["w"][0], [.8, .2, 0, 0])
        np.testing.assert_array_equal(p["w"][1:], before[1:])
        self.assertEqual(repair.fold_toe_tips([("top", p)]), 0)
        p["b"][4] = ("RightToe_null", "LeftToe", np.eye(4))
        p["w"][1, :2] = [.5, .5]
        with self.assertRaises(ValueError):
            repair.fold_toe_tips([("top", p)])

    def pair(self, indoor):
        joints, points, weights, indices = [], [], [], []
        for side, x in (("Left", -.06), ("Right", .06)):
            base = len(joints)
            for name, y, z in (("Leg", .5, 0.), ("Foot", .1, 0.), ("Toe", .04, .10)):
                bind = np.eye(4)
                bind[:3, 3] = [-x, -y, -z]
                joints.append((side + name, "", bind))
            for y in (0., .015, .07, .12, .16, .21, .3):
                for z in np.linspace(-.04, .17, 24):
                    points.append([x, y, z])
                    weights.append([1., 0, 0, 0])
                    j = 0 if not indoor or y >= .12 else 1 if z <= .10 else 2
                    indices.append([base + j, 0, 0, 0])
        return dict(b=joints, v=np.array(points), i=np.array(indices), w=np.array(weights))

    def test_original_stage_shoe_gets_only_the_missing_ankle_weights(self):
        boots, ref = self.pair(False), self.pair(True)
        before = self.pair(False)
        counts = repair.bind_stage_shoes([("shoes", boots, None, [], {})], ref)
        self.assertEqual(counts, {"Left": 144, "Right": 144})
        np.testing.assert_array_equal(boots["v"], before["v"])
        np.testing.assert_allclose(boots["w"].sum(axis=1), 1.)
        unchanged = boots["v"][:, 1] >= .27
        for key in ("i", "w"):
            np.testing.assert_array_equal(boots[key][unchanged], before[key][unchanged])
        for x, offset in ((-1, 0), (1, 3)):
            side = boots["v"][:, 0] * x > 0
            sole = side & (boots["v"][:, 1] < .02)
            leg, foot, toe = [(boots["w"][sole] * (boots["i"][sole] == offset + j)).sum(axis=1)
                              for j in range(3)]
            self.assertLess(leg.max(), .1)
            self.assertGreater(foot[0], .95)
            self.assertGreater(toe.max(), .6)
            self.assertTrue(np.all(np.diff(toe.reshape(2, 24), axis=1) >= -1.e-8))
            used = boots["i"][side][boots["w"][side] > 1.e-6]
            self.assertEqual(set(used), set(range(offset, offset + 3)))

    def test_ankle_layers_share_one_smooth_bend(self):
        boots, ref = self.pair(False), self.pair(True)
        boots["v"][:4] = [[-.089, y, -.06] for y in (.148, .16, .16, .17)]
        repair.bind_stage_shoes([("shoes", boots)], ref)
        w = (boots["w"][:4] * (boots["i"][:4] == 1)).sum(axis=1)
        self.assertAlmostEqual(w[1], w[2])
        self.assertLess(np.abs(np.diff(w)).max(), .15)
        self.assertGreater(w[0], w[3])

    def test_refuse_mismatched_or_incomplete_foot_without_changing_the_other(self):
        for damage in ("bind", "toe", "already_bound", "distance"):
            boots, ref = self.pair(False), self.pair(True)
            if damage == "bind":
                ref["b"][4][2][1, 3] += .04
            if damage == "toe":
                ref["i"][ref["i"] == 5] = 4
            if damage == "already_bound":
                boots["i"][-1, 0] = 4
            if damage == "distance":
                ref["v"][:, 2] += 1.
            before = boots["i"].copy(), boots["w"].copy()
            with self.assertRaises(ValueError):
                repair.bind_stage_shoes([("shoes", boots)], ref)
            np.testing.assert_array_equal(boots["i"], before[0])
            np.testing.assert_array_equal(boots["w"], before[1])


if __name__ == "__main__":
    unittest.main()
