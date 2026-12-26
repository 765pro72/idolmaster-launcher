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
    def test_prefab_duplicates_are_local_and_material_specific(self):
        own = Obj(name="head", container=["s/m_head_01.prefab"])
        aux = Obj(name="extra", container=[])
        objs = [renderer(own, 1, "Eye"), renderer(aux, 1, "Eye(Clone)"),
                renderer(aux, 2, "Eye", "patch"), renderer(aux, 3, "Strand")]
        env = Obj(objects=objs, other=42)
        audit = {}
        self.assertIs(repair.select_renderers(env, ["m_head_01"], set(), audit), env)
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

    def test_emissive_pass_is_not_another_hairstyle(self):
        bloom, main = Obj(m_Name="M_Hair_01_bloom"), Obj(m_Name="m_hair_01")
        self.assertEqual(repair.label("frontHair", [bloom], {"emission"}), "emission_frontstrand")
        for mats in ([], [main], [main, bloom]):
            self.assertIsNone(repair.label("frontHair", mats, {"emission"}))
        self.assertIsNone(repair.label("frontHair", [bloom], set()))


@unittest.skipIf(np is None, "use the desktop Python for geometry tests")
class Geometry(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
