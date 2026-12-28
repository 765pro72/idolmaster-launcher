"""Small synthetic meshes for LIVE reassembly. No SCSP data required."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import actors_contour as contour
import install_wardrobe

try:
    import numpy as np
except ImportError:
    np = None


class StrandOrder(unittest.TestCase):
    def test_package_and_material_order(self):
        self.assertIn("actors_contour", install_wardrobe.SCRIPTS)
        face = ("face", {}, None, ["01_face_00_col"], {})
        main = ("backHair3", {}, None, ["02_hair_0123_col"], {})
        ornament = ("backHair2", {}, None, ["Acce_40123_00_col"], {})
        glow = ("emission_sideStrand", {}, None, ["02_hair_0123_bloom"], {})
        records = [face, ornament, glow, main]
        audit = {}
        contour.primary_strand(records, audit)
        self.assertEqual(records, [face, main, ornament, glow])
        self.assertEqual(audit["firstStrand"], "backHair3")
        contour.primary_strand(records, {})
        self.assertEqual(records, [face, main, ornament, glow])

    def test_unknown_texture_alone_is_not_a_strand(self):
        original = [("emission_a", {}, None, ["glow"], {}), ("sideHair", {}, None, ["other"], {})]
        records = original[:]
        contour.primary_strand(records, {})
        self.assertEqual(records, original)


@unittest.skipIf(np is None, "NumPy is needed for mesh tests")
class Assembly(unittest.TestCase):
    def part(self, *rings):
        verts, faces = [], []
        for n, start, end, radius in rings:
            offset = len(verts)
            for y in (start, end):
                # Repeat the vertex at the UV seam.
                verts.extend((radius * np.cos(t), y, radius * np.sin(t))
                             for t in np.linspace(0, 2 * np.pi, n + 1))
            for i in range(offset, offset + n):
                j = i + n + 1
                faces.extend(((i, i + 1, j), (j, i + 1, j + 1)))
        count = len(verts)
        return dict(v=np.asarray(verts), f=[np.asarray(faces)], uv=np.zeros((count, 2)),
                    normals=np.tile([0., 0., 1.], (count, 1)), b=[("Root", "", np.eye(4)),
                    ("Head", "Root", np.eye(4)), ("HAIR", "Head", np.eye(4))],
                    i=np.tile([1, 0, 0, 0], (count, 1)), w=np.tile([1., 0., 0., 0.], (count, 1)))

    def setUp(self):
        self.face = ("Face", self.part((14, 0., .11, .025)), np.eye(4), ["01_face_col"], {})

    def test_match_upper_rim_and_close_only_internal_boundary(self):
        p = self.part((14, -.0006, -.10, .025), (18, -.022, -.12, .029))
        n, f = len(p["v"]), len(p["f"][0])
        shapes = {"change": np.zeros_like(p["v"])}
        data = [self.face, ("bodySkin", p, np.eye(4), ["00_bodyskin_00_col"], shapes)]
        audit = {}
        contour.fit(data, audit)
        self.assertEqual(audit, {"neckGapMm": .6, "collarEdges": [18]})
        self.assertEqual(len(p["f"][0]), f + 18)
        for stream in ("v", "i", "w", "uv", "normals"):
            self.assertEqual(len(p[stream]), n + 1)
        self.assertEqual(len(shapes["change"]), n + 1)
        np.testing.assert_allclose(p["v"][:15, 1], 0.)
        self.assertEqual([len(ids) for ids, _ in contour._loops(p, np.zeros(3))], [14])
        again = {}
        contour.fit(data, again)
        self.assertFalse(again)
        self.assertEqual(len(p["v"]), n + 1)

    def test_leave_wide_opening_and_non_neck_skin_untouched(self):
        p = self.part((20, -.024, -.11, .045), (18, -.022, -.12, .028), (14, -.004, -.1, .025))
        p["i"][:] = 0
        before = p["v"].copy()
        info = {}
        contour.fit([self.face, ("bodySkin", p, np.eye(4), ["00_bodyskin_00_col"], {})], info)
        self.assertFalse(info)
        np.testing.assert_array_equal(before, p["v"])

    def test_body_alias_and_collapsed_uv_edge(self):
        for name in ("body", "M_Body", "bodySkin"):
            with self.subTest(name=name):
                p = self.part((14, 0., -.1, .025), (20, -.02, -.11, .029))
                # The UV seam's two positions weld into a self-edge.
                p["f"][0] = np.vstack((p["f"][0], [30, 50, 51]))
                audit = {}
                contour.fit([self.face, (name, p, np.eye(4), ["00_bodyskin_00_col"], {})], audit)
                self.assertEqual(audit.get("collarEdges"), [20])

    def test_same_count_lower_boundary_requires_matching_upper_rim(self):
        for top, expected in ((False, []), (True, [14])):
            rings = [(14, -.028, -.11, .029)]
            if top:
                rings.append((14, 0., -.11, .025))
            p = self.part(*rings)
            data = [self.face, ("body", p, np.eye(4), ["01_bodyskin_00_col"], {})]
            audit = {}
            contour.fit(data, audit)
            self.assertEqual(audit.get("collarEdges", []), expected)
            self.assertEqual(len(list(contour._loops(p, np.zeros(3)))), 1)

    def test_clothing_renderer_sharing_body_name_is_not_skin(self):
        p = self.part((14, 0., -.11, .025), (18, -.022, -.11, .028))
        audit = {}
        contour.fit([self.face, ("body", p, np.eye(4), ["Dress_1234_col"], {})], audit)
        self.assertFalse(audit)

    def test_integrated_costume_retains_one_neck_and_no_baked_head(self):
        p = self.part((6, -.0006, -.12, .024), (8, .04, .17, .04))
        info = {}
        contour.fit([self.face, ("body", p, np.eye(4), ["Dress_2108_ADEC01_00_col"], {})], info)
        self.assertEqual(info["uniform"], "mannequin")
        self.assertAlmostEqual(p["v"][:, 1].max(), 0.)
        self.assertEqual([len(ids) for ids, _ in contour._loops(p, np.zeros(3))], [14])
        self.assertEqual(p["f"][0].max() + 1, len(p["v"]))
        np.testing.assert_allclose(p["w"].sum(axis=1), 1.)
        self.assertTrue((p["i"][:, 0] == 1).all())

    def test_reject_misidentified_integrated_model(self):
        p = self.part((6, -.0001, -.12, .024))
        with self.assertRaisesRegex(ValueError, "Unrecognized"):
            contour.fit([self.face, ("body", p, np.eye(4), ["Dress_2108_ADEC01_00_col"], {})], {})


if __name__ == "__main__":
    unittest.main()
