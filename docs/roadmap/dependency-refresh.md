# Dependency refresh

- **Status:** active
- **Owning queue item:** [VTEAM-001](active-work.md#vteam-001-staff-and-sequence-the-autonomous-engineering-initiative)
- **Completion / archival evidence:** pending Linux/Windows requalification of the runtime pins listed below
- **Task:** `01a26919-d922-7ff5-a6d4-017b2120bf10` (initiative task 2 of 6)
- **Branch:** `vteam/lertx-autonomous`

Audit date 2026-12-11. Latest versions come from PyPI and `pypi.nvidia.com`.

## Policy

`desktop/source/lertx/diagnostics.py` hard-codes the runtime pins, and
`verification/release_check.py` binds every source byte to the Linux native
qualification receipt. A runtime pin therefore moves only together with a fresh
Linux/Windows qualification. This worker has only macOS, so runtime pins are held
and documented. Everything outside that binding is upgraded.

## Upgraded

| Item | From | To | Location |
|---|---|---|---|
| pytest (CI) | 9.1.1 | 9.2.0 | `.github/workflows/ci.yml` |
| actions/setup-python | v7.0.0 | v7.1.0 (SHA-pinned) | `ci.yml`, `startup.yml` |
| numpy (asset tools) | 2.4.6 | 2.5.5 | `desktop/tools/pyproject.toml`, `uv.lock` |
| scipy | 1.17.1 | 1.18.1 | same |
| PyYAML | 6.0.3 | 6.0.4 | same |
| usd-exchange (asset tools) | 3.0.1 | 3.1.0 | same |
| urdf-usd-converter | 0.3.3 | 0.4.0 | same |
| usd-validation-nvidia | 1.22.0 | 1.24.0 | same (adds transitive `usd-validate` 1.24.0) |

`desktop/tools/uv.lock` was regenerated with `uv lock` (uv 0.13.13). The asset tools
need Linux or Windows wheels (`usd-exchange` has no macOS wheel), so they were
resolved but not executed on this Mac. `actions/checkout` is already at its latest
release (v7.0.1).

## Held: runtime pins (vendor or qualification frozen)

| Package | Pinned | Latest seen | Reason held |
|---|---|---|---|
| ovrtx | 0.5.1.385782 | 0.7.0.1794596436 | Vendor SDK; qualified on Linux/Windows only. Never installed on Darwin. |
| ovstage | 0.2.1.385922 | 0.4.0.1794520352 | Vendor SDK; same. |
| newton | 1.6.1 | 1.9.0 | Physics SDK bound to the Warp/OVRTX qualification. |
| warp-lang | 1.18.0 | 1.20.1 | Same. |
| numpy | 2.4.6 (py3.11) / 2.5.3 (py3.12+) | 2.4.6 / 2.5.5 | In `diagnostics.py`; 2.5.x needs Python 3.12+. |
| usd-core | 26.8 | 26.11 | In `diagnostics.py`; Linux wheel metadata defect history (see [python-lock-gap](python-lock-gap.md)). |
| usd-exchange (linux-arm64) | 3.0.1 | 3.1.0 | Same. |
| PySide6 (+Addons/Essentials/shiboken6) | 6.12.0 | 6.12.1 | In `diagnostics.py`. |
| pyobjc-core/-Cocoa/-Metal | 12.2.2 | 13.1 | In `diagnostics.py`; Metal renderer qualified on 12.2.2. |
| pyserial | 3.5 | 3.5 | Current. |
| literate-ai | 1.2.0 | n/a | Upgraded in initiative task 5, not here. |

Follow-up for the qualification task (G9): raise the pins together in
`requirements.txt`, `diagnostics.py`, the `desktop-python` spec, `ci.yml` and the
`test_desktop_manage.py` assertions, run `verification/resolve_native_locks.py`,
then requalify on Linux x86-64/arm64, Windows and macOS.

## Lockfiles

`desktop/locks/*.txt` are unchanged because `requirements.txt` is unchanged.
Regenerate them only with `verification/resolve_native_locks.py`.

## Verification

- Baseline (before changes), macOS arm64, Python 3.11.16, locked environment:
  346 passed, 71 subtests passed (144.84s).
- `verification/test_desktop_manage.py`: 21 tests OK (2 skipped) after changes.
- Desktop source and locks are untouched, so the application suite result is unchanged.
