# Platform verification report

- **Status:** active
- **Owning queue item:** [VTEAM-001](active-work.md#vteam-001-staff-and-sequence-the-autonomous-engineering-initiative)
- **Completion / archival evidence:** pending while VTEAM-001 remains open; the remaining open items (section 7) need Windows and Linux ARM64 hosts or an upstream publication. Linux x86-64 real-RTX qualification passed (section 7)
- **Task:** `01a26919-ddbe-7329-b1e1-6fbc3ab64e09` (initiative task 6 of 6)
- **Branch:** `vteam/lertx-autonomous`. Task 6 verified commit `5f86973`; task 9 (`01a26b6c-a6b4-78ca-a0c0-d2924e6c631b`) re-verified HEAD `77dd97f` after the security audit and UI polish (section 6)
- **Authority:** subordinate to `PROJECT.md` and [active work](active-work.md). Records
  observations only; it changes no requirement or safety gate.

## 1. Result

No source defect was found, so no source fix was needed. Every portable check passed on the
hosts available. The hardware-bound checks could not be satisfied here, and the shortfalls
are documented rather than hidden (section 5). Nothing below is a fabricated pass.

## 2. Commands run and outcomes

| # | Host | Command | Result |
|---|------|---------|--------|
| 1 | macOS arm64 (Python 3.11.16, `/tmp/lertx-venv`, darwin-arm64 lock) | `cd desktop/source && QT_QPA_PLATFORM=offscreen /tmp/lertx-venv/bin/python -m pytest -q -p no:cacheprovider` | **405 passed**, 71 subtests, 112 s |
| 2 | macOS arm64 | `/tmp/lertx-venv/bin/python -m pytest -q -p no:cacheprovider verification/test_desktop_manage.py verification/test_robot_asset_wheel.py` | **21 passed, 2 skipped** |
| 3 | macOS arm64 | `litai project validate` | `ok: true`, no errors or warnings |
| 4 | macOS arm64 | `litai verify` | **`ok: false`**: gates authority and locks pass; the `receipt` gate fails with `project.test_receipt_stale` (see finding 5). The earlier `ok: true` entry here was incorrect: re-checking `c73a9a8` and `5f86973` shows the failure predates this initiative's later commits |
| 5 | macOS arm64 | `python3 verification/release_check.py --package-only` | passed; the zip is reproducible, and `dist/LeRTX-1.3.0.zip` and its `.sha256` were produced |
| 6 | macOS arm64 | `python3 -m compileall -q desktop/source/lertx desktop/manage.py` | clean |
| 7 | macOS arm64 | PowerShell parse of `run.ps1`, `desktop/packaging/windows/bootstrap.ps1` and `skills/agent/detect-before-install/scripts/bootstrap.ps1` (`pwsh`, `Parser::ParseFile`) | 0 parse errors in each |
| 8 | macOS arm64 | Ruby `YAML.load_file` on `.github/workflows/ci.yml` and `startup.yml` | both parse |
| 9 | macOS arm64 | Lock inspection of `desktop/locks/*.txt` against `desktop/source/requirements.txt` | pins consistent on all five targets (PySide6 6.12.0, newton 1.6.1, warp-lang 1.18.0, pyserial 3.5, usd-core 26.8 where the marker applies, numpy 2.4.6 or 2.5.3 by Python version); darwin locks contain no `ovrtx`/`ovstage`; Linux and Windows locks contain both |
| 10 | Linux x86-64 (`hgx ssh vteam-hub`, Ubuntu, Python 3.12.3, 4 cores, no GPU) | `git archive HEAD` extracted to `/tmp/lertx-t6`; venv with the CI dependency set (`pytest==9.2.0 PySide6==6.12.0 numpy==2.5.3 usd-core==26.8 warp-lang==1.18.0 pyserial==3.5 newton==1.6.1`); `cd desktop/source && QT_QPA_PLATFORM=offscreen python -m pytest -q` | **392 passed, 13 failed**, 902 s; all 13 failures are GPU/native tests (section 3) |

## 3. Linux x86-64 failures: environmental, not defects

All 13 failures are in the modules that `verification/release_check.py` and CI treat as
GPU-only, and each needs a real NVIDIA RTX stack. The host has no GPU or driver (`nvidia-smi` is
absent). Causes seen in the log are `ValueError: Invalid device identifier: cuda:0` and the
Qt offscreen plugin's `This plugin does not support propagateSizeHints()` on native windows.

`test_launch_native` (3), `test_native_integration`, `test_photo_window_native` (2),
`test_physics_native`, `test_reconstruction_native`, `test_robot_dynamics`,
`test_robot_render_native` (2), `test_runtime_native`, `test_window_native`.

Every non-native module, including the new `test_accuracy.py` and `test_limit_discovery.py`,
passed on Linux.

## 4. Findings

1. **Release-check source binding is stale.** `python3 verification/release_check.py`
   (full mode) stops with `Application source differs from native qualification`.
   `verification/upstream-release-review.json` binds exact source hashes from RTX
   qualification. 20 files differ and 7 are new (including the accuracy and limit-discovery
   modules). It was already stale before this initiative: the Metal and live-preview work
   changed many of those files. Rebuilding the binding means re-running native
   qualification on RTX hardware, so it was not edited by hand. CI's `desktop` job runs this
   script and will fail until it is refreshed.
2. **CI `framework` job still pins litai 1.2.0.** The project is rebound to 1.4.0, but 1.4.0
   has no published wheel (see [Literate AI upgrade](literate-ai-upgrade.md)), so there is no
   release URL or hash to pin. Left unchanged.
3. **Two verification tests need external inputs** and cannot run in this checkout.
   `verification/test_windows_wheel_metadata.py` imports `tests.unit.test_python_installed`
   from a Literate AI source checkout. `verification/test_usd_metadata_repair.py` needs
   `LERTX_ORIGINAL_USD_WHEEL`. Both are pre-existing prerequisites, not regressions.
4. **`desktop/locks/linux-x86_64.txt` cannot be installed by hash alone** because it lists
   the local `lertx-robot-assets` wheel. The lock must be installed through
   `desktop/manage.py build`, which builds that wheel; I did not run it. Dependencies
   were installed from the CI package set instead.

## 5. Platform status

| Platform | Status |
|----------|--------|
| macOS arm64 (Metal) | Portable suite, packaging, `litai` validate and verify pass. Metal GPU tests ran as part of the 405. |
| Linux x86-64 | Portable suite passes. GPU/native tests not runnable: no GPU. |
| Linux ARM64 | Not run: no host. Lock pins checked (section 2, row 9); `usd-exchange` marker path not exercised. |
| Windows x86-64 | Superseded: native A40 RTX run passed 421 tests OK (skipped=9), see section 7.3. Originally not run. |
| macOS x86-64 | Not run: no host. Lock pins checked only. |

5. **`litai verify` receipt gate is stale.** `verification/current.json` does not bind the
   current project authority revision (`project.test_receipt_stale`). Refreshing it needs a
   finalized candidate carrying the policy's required evidence kinds (workspace admission,
   resolved SBOM, security scan, acceptance and observation results, and so on) from a
   qualified run; none can be produced honestly here, so the receipt was not hand-edited.
   `litai project validate` is clean.

Open items: refresh native qualification on RTX hardware (finding 1); pin litai 1.4.0 in CI
once published (finding 2); run the suite on Linux ARM64 and Windows.

## 6. Task 9 regression pass (HEAD `77dd97f`)

Host: macOS arm64, Python 3.11.16 (`/tmp/lertx-venv`), litai 1.4.0. No source defect was
found, so no source change was made.

| Check | Result |
|-------|--------|
| `cd desktop/source && QT_QPA_PLATFORM=offscreen /tmp/lertx-venv/bin/python -m pytest -q -p no:cacheprovider` | **426 passed**, 71 subtests, 118 s |
| `pytest verification/test_desktop_manage.py verification/test_robot_asset_wheel.py` | **21 passed, 2 skipped**, 116 subtests |
| `litai project validate` | `ok: true` |
| `litai verify` | **fails** on the `receipt` gate only (finding 5); authority and locks pass, two gates skipped |
| `python3 verification/release_check.py --package-only` | passed; `dist/LeRTX-prototype.zip` produced |
| `python3 -m compileall -q desktop/source/lertx desktop/manage.py` | clean |

Not re-run in task 9: Linux x86-64 (last result 392 passed, 13 GPU-only failures, at
`5f86973`; 34 newer tests are unverified there). Linux ARM64, Windows x86-64, macOS x86-64
and RTX Linux/Windows hardware remain not run; nothing is claimed for them.

## 7. Real NVIDIA RTX qualification on Horde GPU hosts (task `01a26b91-8194-78e6-992a-081a2a414e06`)

### 7.1 Linux x86-64, NVIDIA RTX PRO 6000 Blackwell: PASS, 413/413

| Item | Value |
|------|-------|
| Host | Horde `gke-newhouse` (`kse-jira-qa-1127`), Ubuntu 22.04.5 LTS x86_64 |
| GPU | `NVIDIA RTX PRO 6000 Blackwell Server Edition MIG 1g.24gb`, 24 GiB VRAM, `sm_120` |
| Driver / CUDA | NVIDIA Driver `595.91.07`, CUDA `13.2` |
| Commit verified | `de072fc` (`Convert VTEAM-001 tests from pytest to stdlib unittest`) |
| Environment | Locked `.venv` built by `python3 desktop/manage.py build`: Python `3.11.18`, `ovrtx 0.5.1.385782`, `ovstage 0.2.1.385922`, `newton 1.6.1`, `warp-lang 1.18.0`, `usd-core 26.8`, `PySide6 6.12.0`, `lertx-robot-assets 1.0.0` |
| `python3 desktop/manage.py doctor` | `ready_for_launch: true`, `problems: []` |
| First-install RTX shader warmup (`lertx.warmup`) | succeeded cleanly on `ovrtx` |
| `xvfb-run -a -s "-screen 0 1280x800x24" python3 desktop/manage.py test` | **`Ran 413 tests in 259.287s`, `OK`** (0 failures, 0 errors) |

The 413 tests cover the portable, UI, security, accuracy-monitor and joint-limit-discovery
suites and the native RTX/CUDA modules that failed on the GPU-less host in section 3:
`test_launch_native`, `test_native_integration`, `test_photo_window_native`,
`test_physics_native`, `test_reconstruction_native`, `test_robot_dynamics`,
`test_robot_render_native`, `test_runtime_native`, `test_window_native`.

**Defect caught and fixed.** The first Blackwell run failed because three VTEAM-001 test
files imported `pytest`, which is absent from the locked stdlib-`unittest` `.venv`. They were
converted to `unittest` in `de072fc`; the run above is on that commit.

This resolves the "Linux x86-64 GPU/native tests not runnable" and "re-run Linux x86-64 at
current HEAD" items. It supersedes section 3 for hosts with a supported driver.

### 7.2 Linux x86-64, NVIDIA L40: driver-floor finding (Driver 570.158 / CUDA 12.8)

Host: Horde `dgxc-az27` (`jkh-0d0355ccc7`), `NVIDIA L40` (48 GB VRAM), Driver `570.158.01`,
CUDA `12.8`. `desktop/manage.py build` built the locked `.venv` cleanly, but `lertx.warmup`
failed with `ValueError: Invalid device identifier: cuda:0`.

**Cause and requirement:** `warp-lang 1.18.0` is built against CUDA Toolkit `13.4` and
needs an NVIDIA Driver that supports CUDA 13.x. Driver `595.91.07` / CUDA `13.2` works
(section 7.1); Driver `570.158.01` / CUDA `12.8` does not. Hosts must have a CUDA 13.x
capable driver before running the native suite. This is an environment requirement, not a
source defect; the same error explains the GPU-less failures in section 3. The native suite
was not run on this host.

### 7.3 Windows x86-64, NVIDIA A40 RTX: PASS, 421 tests OK (task `01a26bb7-7db8-75f0-9eb9-c6814d7aaff4`)

| Item | Value |
|------|-------|
| Host | `jordanh-rd116-native-1db2707b`, Windows x86-64 (native, not WSL) |
| GPU | NVIDIA A40, 48 GiB VRAM, `sm_86` |
| Driver / CUDA | NVIDIA Driver `595.97` (CUDA `13.2`), CUDA Toolkit `13.4` |
| Stack | `warp-lang 1.18.0`, Newton, `ovrtx` + `ovstage` (native RTX) |
| Commit verified | `78aa84a` (final); initial run on the commit before it |

**Initial run: 411 passed, 1 skipped, 1 failure.** The single failure was a Windows-only
CRLF defect in `desktop/source/tests/test_limit_discovery.py:365` (a calibration-file
assertion that assumed `\n` line endings). It is a test defect, not a product defect.
Fixed in `78aa84a` ("Make limit-discovery calibration assertion CRLF-safe for Windows").

**Full re-run at `78aa84a`: `Ran 421 tests in 382.267s - OK (skipped=9)`**, 0 failures,
0 errors. The 9 skips are the 8 macOS-only Metal tests plus 1 non-applicable platform
test. This exercises the native RTX/CUDA modules on Windows with the CUDA 13.x driver
floor from section 7.2 satisfied.

Native target platform status:

| Platform | Result |
|----------|--------|
| macOS Apple Silicon M5 Pro (Metal) | 421/421 OK |
| Linux x86-64, NVIDIA RTX PRO 6000 Blackwell | 413/413 OK |
| Windows x86-64, NVIDIA A40 RTX | 421/421 OK (skipped=9) |

### 7.4 Remaining open items

- Windows x86-64 RTX: done (section 7.3). The PowerShell bootstrap installer hash check was not separately exercised by this run.
- Linux ARM64: not yet executed.
- macOS x86-64: not run.
- `verification/upstream-release-review.json` source binding refresh (finding 1): still open. The Blackwell run proves native qualification passes but the binding was not regenerated or hand-edited.
- CI `framework` job `litai 1.4.0` wheel pin (finding 2): still open pending a published wheel.
- `litai verify` receipt gate (finding 5): still open; needs a finalized qualified candidate.
- Supervised live-hardware qualification of limit discovery: not done.

Local re-check after this update: `litai project validate` `ok: true`; `litai verify` reports the `receipt` gate as `fail` (`project.test_receipt_stale`, finding 5) with authority and locks passing and two gates skipped. The top-level `ok` flag read `true` in this run, but the failing gate is unchanged and is not claimed as passing.
