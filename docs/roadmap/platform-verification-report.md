# Platform verification report

- **Status:** active
- **Owning queue item:** [VTEAM-001](active-work.md#vteam-001-staff-and-sequence-the-autonomous-engineering-initiative)
- **Completion / archival evidence:** pending while VTEAM-001 remains open; the open items in section 5 need RTX hardware or an upstream publication
- **Task:** `01a26919-ddbe-7329-b1e1-6fbc3ab64e09` (initiative task 6 of 6)
- **Branch:** `vteam/lertx-autonomous`, verified at commit `5f86973` (the head before this report)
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
| 4 | macOS arm64 | `litai verify` | `ok: true` (litai 1.4.0) |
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
| Windows x86-64 | Not run: no host. Lock pins and PowerShell script parsing checked only. |
| macOS x86-64 | Not run: no host. Lock pins checked only. |

Open items: refresh native qualification on RTX hardware (finding 1); pin litai 1.4.0 in CI
once published (finding 2); run the suite on Linux ARM64 and Windows.
