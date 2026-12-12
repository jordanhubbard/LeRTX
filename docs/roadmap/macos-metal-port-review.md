# macOS Metal port review

- **Status:** completed
- **Owning queue item:** [VTEAM-001](active-work.md#vteam-001-staff-and-sequence-the-autonomous-engineering-initiative)
- **Completion / archival evidence:** [Recorded task 13 review](active-work.md#vteam-001-staff-and-sequence-the-autonomous-engineering-initiative): 421 stdlib `unittest` tests pass on Apple M5 Pro (section 5); two real parity defects fixed with Metal regression tests in `desktop/source/tests/test_metal_render.py`.
- **Task:** `01a26b9c-7c67-7742-bd58-8925660dbe3f`
- **Authority:** subordinate to `PROJECT.md` and [active work](active-work.md). Complements [macOS Metal renderer](macos-metal-renderer.md).

## 1. Architecture

| Module | Role |
|--------|------|
| `lertx/graphics.py` | `backend()` returns `metal` on Darwin, `ovrtx` elsewhere; `physics_device()` is `cpu` on Darwin; never imports NVIDIA packages on Darwin. |
| `lertx/metal_ovstage.py` | USD-backed OVStage shim: `Stage.usd`, `xforms` overrides (`omni:xform` writes), `population.open_usd`. |
| `lertx/metal_ovrtx.py` | `Renderer` exposing the ovrtx call sequence (`attach_ovstage`, `step`, selection, pick). Embedded MSL shader, one pipeline state, depth32 + RGBA8 targets, shared uniform pool (256-byte stride per drawable), per-drawable vertex/index buffers. |
| `desktop/manage.py`, `desktop/locks/darwin-*.txt` | Darwin selects `darwin-arm64`/`darwin-x86_64` locks; no `ovrtx`/`ovstage` pinned (only `warp-lang`, for CPU Newton). |

Frame flow: `SceneWorker` publishes transforms into `Stage.xforms` → `step()` re-syncs drawables only when the `Usd.Stage` object changes (indexed geometry is cached, uploaded once) → world matrices are recomputed from a captured xform graph + overrides → one render pass → blit to a shared staging texture → CPU `LdrColor` map plus a `PickHit` render var.

## 2. Parity matrix (Metal vs ovrtx)

| Area | Metal | Status |
|------|-------|--------|
| Coordinates / transforms | USD row-vector matrices, stored row-major so Metal's column-major read is the transpose; Z-up stage unchanged | Parity |
| Camera orientation / projection | `Gf.Camera` frustum, aspect-corrected vertical aperture | Parity after fix F1 (clip-space remap) |
| Pick | `Frustum.ComputePickRay` + AABB + triangle test, ids via `resolve_prim_path_id` | Parity after fix F2 |
| USD traversal | Visible Gprims: Mesh (fan-triangulated), Cube, Sphere; invisible pruned | Parity for these types; Cylinder/Capsule/Cone not drawn (gap G1) |
| Mesh winding | `orientation = leftHanded` honoured | Parity after fix F3 |
| Materials | `displayColor` then `UsdPreviewSurface.diffuseColor`; single Lambert light + 0.18 ambient | Approximate: no PBR/GI/shadows/DLSS (gap G2, stated in MAC-001) |
| Selection | Tint toward outline colour, not an outline pass | Approximate (G3) |
| Normals | Area-weighted vertex normals; authored normals ignored; non-uniform scale not inverse-transposed | Approximate (G4) |
| Anti-aliasing | None (1x, no MSAA) | Gap (G5) |
| Lifecycle | Targets rebuilt on resize; geometry cached; `detach_ovstage`/`destroy` now release everything | Parity after fix F4 |
| Frame pacing | `step()` is synchronous (`waitUntilCompleted`); 0.8 ms/frame for 1280x720 simple scene, so the Qt timer/idle logic in `runtime.py` (covered by `test_runtime_idle.py`) is the pacing authority | OK |
| Physics sync | Newton on Warp CPU, no CUDA graph; renderer reads published `xforms` on the same worker thread, so no race | OK |
| Accuracy monitor | Uses its own planar silhouette renderer + camera/motor inputs, no renderer or CUDA dependency; read-only | Compatible |
| Joint-limit discovery | Sensor-feedback only, no renderer dependency | Compatible |

## 3. Findings and remediations

| ID | Severity | Finding | Remediation |
|----|----------|---------|-------------|
| F1 | High | `Gf` projections use OpenGL clip z in [-w, w]; Metal clips to [0, w]. Everything in the near half of NDC depth was clipped: with `near=1`, a cube at depth 1.4–1.6 rendered 0 pixels (before) vs 484 (after). | `GL_TO_METAL_CLIP` remap applied to `view @ proj`. |
| F2 | High | `_ray_from_ndc` fed window-unit coordinates (±0.2095) to `ComputePickRay`, which expects normalized [-1, 1]; picks off-centre were wrong (u=0.0 picked the cube although its edge renders at u≈0.02). | Pass `2u-1`, `1-2v`. |
| F3 | Medium | Left-handed meshes produced inverted normals, so they rendered unlit. | `_triangle_mesh(..., left_handed)` flips face normals. |
| F4 | Low | `destroy()` kept the uniform pool, depth state and command queue; `detach_ovstage()` left stale id maps and selection/pick. | Cleared on detach/destroy; stale id maps cleared when the stage is gone. |

Open gaps (not fixed here; documented for follow-up): G1 Cylinder/Capsule/Cone not tessellated; G2 no PBR/shadows; G3 selection is tint only; G4 normals ignore authored data and non-uniform scale; G5 no MSAA; G6 `Stage` edits in place (new prims) are not detected, only stage-object replacement, which is what `open_usd` does.

## 4. Tests added

`desktop/source/tests/test_metal_render.py` (stdlib `unittest`, real Metal, skipped off Darwin): clip-remap matrix, near-half-depth visibility (F1), depth ordering and clear colour, pick edge accuracy against rendered edges (F2), left-handed normals (F3), resize/reopen/destroy cleanup with allocation-count stability (F4), pick hit/miss, xform override motion.

## 5. Real Apple Silicon evidence

- Device: `Apple M5 Pro`, `graphics.backend() == "metal"`.
- `cd desktop/source && QT_QPA_PLATFORM=offscreen /tmp/lertx-venv/bin/python -m unittest discover -s tests -p "test_*.py" -v` → **`Ran 421 tests in 124.1s  OK`**.
- 1280x720 single-cube scene: 0.80 ms/frame average over 30 frames; GPU allocations stay at 2 after warm-up (geometry cache and uniform pool reused).
- Existing native tests (`test_robot_render_native`, `test_runtime_native`, `test_window_native`) render the real arm scene through this renderer and pass.

## 6. Human QA demo steps (macOS Apple Silicon)

```bash
cd desktop/source
# 1. Real Metal regression tests (about 1 s)
PYTHONPATH=. QT_QPA_PLATFORM=offscreen /tmp/lertx-venv/bin/python -m unittest tests.test_metal_render tests.test_graphics -v
# 2. Confirm backend and GPU
PYTHONPATH=. /tmp/lertx-venv/bin/python -c "from lertx import graphics; print(graphics.backend(), graphics.device_name())"
# 3. Launch the app: expect the arm pair, orbit the camera, click a link to select (tinted), move a joint
cd .. && python3 manage.py run
```

Visual checks: nothing disappears when the camera is close to a link (F1); clicking near the viewport edge selects the link under the cursor (F2); `docs`-listed diagnostics show `renderer: metal`.
