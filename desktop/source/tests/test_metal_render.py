"""Real Apple Metal execution tests for the ovrtx-substitute renderer (stdlib unittest)."""
import sys
import unittest

import numpy as np

DARWIN = sys.platform == "darwin"
if DARWIN:
    from pxr import Gf, Usd, UsdGeom, UsdRender
    from lertx import metal_ovrtx, metal_ovstage

PRODUCT = "/Render/Product"


def _stage(near=0.1, z=3.0, size=1.0, res=(64, 64), color=(1, 0, 0)):
    st = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(st, "Z")
    cam = UsdGeom.Camera.Define(st, "/World/Camera")
    cam.GetClippingRangeAttr().Set(Gf.Vec2f(near, 1000))
    cam.AddTranslateOp().Set(Gf.Vec3d(0, 0, 0))
    cube = UsdGeom.Cube.Define(st, "/World/Cube")
    cube.GetSizeAttr().Set(size)
    cube.AddTranslateOp().Set(Gf.Vec3d(0, 0, -z))
    cube.GetDisplayColorAttr().Set([color])
    prod = UsdRender.Product.Define(st, PRODUCT)
    prod.GetResolutionAttr().Set(Gf.Vec2i(*res))
    prod.GetCameraRel().SetTargets(["/World/Camera"])
    return st


def _render(renderer, st=None):
    if st is not None:
        stage = metal_ovstage.Stage("t")
        stage.usd = st
        renderer.attach_ovstage(stage)
    out = renderer.step({PRODUCT: 1})
    var = out[PRODUCT].frames[0].render_vars["/Render/Vars/LdrColor"]
    return np.array(var._array)


def _red(frame):
    return int(((frame[..., 0].astype(int) - frame[..., 1]) > 30).sum())


@unittest.skipUnless(DARWIN, "Apple Metal only")
class MetalRenderTests(unittest.TestCase):
    def test_clip_space_remap_matrix(self):
        # GL z=-w (near) -> Metal 0; GL z=+w (far) -> Metal w.
        near = np.array([0, 0, -1.0, 1.0]) @ metal_ovrtx.GL_TO_METAL_CLIP
        far = np.array([0, 0, 1.0, 1.0]) @ metal_ovrtx.GL_TO_METAL_CLIP
        self.assertAlmostEqual(near[2], 0.0)
        self.assertAlmostEqual(far[2], far[3])

    def test_geometry_in_near_half_of_depth_range_is_not_clipped(self):
        # near=1: GL NDC z=0 sits at depth 2, so this cube (depth 1.4..1.6)
        # used to be clipped entirely by Metal's [0,w] clip volume.
        r = metal_ovrtx.Renderer()
        try:
            self.assertGreater(_red(_render(r, _stage(near=1.0, z=1.5, size=0.2))), 100)
        finally:
            r.destroy()

    def test_background_and_depth_order(self):
        st = _stage(z=3.0)
        UsdGeom.Cube.Define(st, "/World/Front").GetSizeAttr().Set(0.5)
        front = UsdGeom.Cube(st.GetPrimAtPath("/World/Front"))
        front.AddTranslateOp().Set(Gf.Vec3d(0, 0, -1.5))
        front.GetDisplayColorAttr().Set([(0, 0, 1)])
        r = metal_ovrtx.Renderer()
        try:
            frame = _render(r, st)
        finally:
            r.destroy()
        self.assertEqual(tuple(frame[0, 0, :3]), (31, 33, 38))  # clear colour
        centre = frame[32, 32]
        self.assertGreater(int(centre[2]), int(centre[0]))  # nearer blue cube wins

    def test_left_handed_mesh_is_lit_like_right_handed(self):
        pts = [(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)]
        ccw = (0, 1, 2, 3)
        n_r = metal_ovrtx._triangle_mesh(pts, [4], ccw)[1]
        n_l = metal_ovrtx._triangle_mesh(pts, [4], ccw, left_handed=True)[1]
        np.testing.assert_allclose(n_r, -n_l, atol=1e-6)
        np.testing.assert_allclose(n_r[0], (0, 0, 1), atol=1e-6)

    def test_resize_reallocates_targets_and_reopen_releases_state(self):
        r = metal_ovrtx.Renderer()
        try:
            self.assertEqual(_render(r, _stage(res=(64, 48))).shape, (48, 64, 4))
            st = _stage(res=(80, 32))
            self.assertEqual(_render(r, st).shape, (32, 80, 4))
            allocs = r._gpu_allocs
            _render(r)  # cached: no new GPU allocations
            self.assertEqual(r._gpu_allocs, allocs)
            r.detach_ovstage()
            self.assertEqual((r._drawables, r._path_ids, r._ids_to_path), ([], {}, {}))
            with self.assertRaises(RuntimeError):
                r.step({PRODUCT: 1})
        finally:
            r.destroy()
        for attr in ("_color", "_color_cpu", "_depth", "_uniform_pool", "_queue", "_pipeline"):
            self.assertIsNone(getattr(r, attr))

    def test_pick_hits_cube_and_misses_background(self):
        r = metal_ovrtx.Renderer()
        try:
            st = _stage()
            _render(r, st)
            r.enqueue_pick_query(PRODUCT, 0.5, 0.5, 0.5, 0.5)
            out = r.step({PRODUCT: 1})
            hit = out[PRODUCT].frames[0].render_vars[metal_ovrtx.OVRTX_RENDER_VAR_PICK_HIT]
            self.assertEqual(int(hit["hitCount"]._array[0]), 1)
            self.assertEqual(r.resolve_prim_path_id(int(hit._array[0])), "/World/Cube")
            r.enqueue_pick_query(PRODUCT, 0.01, 0.01, 0.01, 0.01)
            out = r.step({PRODUCT: 1})
            hit = out[PRODUCT].frames[0].render_vars[metal_ovrtx.OVRTX_RENDER_VAR_PICK_HIT]
            self.assertEqual(int(hit["hitCount"]._array[0]), 0)
        finally:
            r.destroy()

    def test_pick_ray_matches_rendered_edges(self):
        r = metal_ovrtx.Renderer()
        try:
            st = _stage()
            frame = _render(r, st)
            ys, xs = np.nonzero((frame[..., 0].astype(int) - frame[..., 1]) > 30)
            view, proj, frustum = metal_ovrtx._camera_matrices(st, PRODUCT, {}, 64, 64)
            _, d = metal_ovrtx._ray_from_ndc(view, proj, 0.0, 0.5, frustum)
            # 20.955mm aperture / 50mm focal length -> half-FOV slope 0.20955
            self.assertAlmostEqual(d[0] / -d[2], -0.20955, places=3)
            self.assertEqual((xs.min(), xs.max()), (1, 62))
            for u, expect in ((0.005, 0), (0.1, 1)):
                r.enqueue_pick_query(PRODUCT, u, 0.5, u, 0.5)
                hit = r.step({PRODUCT: 1})[PRODUCT].frames[0].render_vars[metal_ovrtx.OVRTX_RENDER_VAR_PICK_HIT]
                self.assertEqual(int(hit["hitCount"]._array[0]), expect)
        finally:
            r.destroy()

    def test_xform_override_moves_geometry(self):
        r = metal_ovrtx.Renderer()
        try:
            st = _stage(z=3.0)
            base = _render(r, st)
            m = np.eye(4)
            m[3, :3] = (1.0, 0, -3.0)
            r._stage.xforms["/World/Cube"] = m
            moved = _render(r)
            cols = lambda f: np.nonzero(((f[..., 0].astype(int) - f[..., 1]) > 30).any(axis=0))[0].mean()
            self.assertGreater(cols(moved), cols(base) + 3)
        finally:
            r.destroy()


if __name__ == "__main__":
    unittest.main()
