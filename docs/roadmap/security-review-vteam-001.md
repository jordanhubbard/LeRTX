# Security and hardware-safety review: VTEAM-001

- **Status:** active
- **Owning queue item:** [VTEAM-001](active-work.md#vteam-001-staff-and-sequence-the-autonomous-engineering-initiative)
- **Completion / archival evidence:** pending while VTEAM-001 remains open; findings F1–F4 are remediated in the commit that adds this file
- **Task:** `01a26b6c-a46f-719a-bce5-a5b5ca56283a` (initiative task 7)
- **Scope:** `git diff main...HEAD` on `vteam/lertx-autonomous` at `aaf56f5`, plus the pre-existing Windows bootstrap and `desktop/manage.py` install path
- **Authority:** subordinate to `PROJECT.md` and [active work](active-work.md). Records observations only; it changes no requirement or safety gate.

## 1. Results

| # | Check | Status |
|---|-------|--------|
| 1 | Accuracy monitor is read-only | PASS |
| 2 | Limit discovery safety envelope | PASS after F1, F2, F3 |
| 3 | Supply chain, PowerShell, `manage.py`, secrets | PASS after F4 |

## 2. Accuracy monitor (PASS)

- `desktop/source/lertx/accuracy.py` imports only `math`, `random`, `collections`, `dataclasses`, `numpy` (lines 14–19). A grep of `accuracy.py` and `accuracy_ui.py` for `.write(`, `set_goal`, `.enable(`, `.release(`, `BusServo`, `FeetechBus`, `HardwareSession`, `usb_bus`, `torque` returns no hits.
- Live inputs in `accuracy_ui.py` `LiveFeed` (lines 41–100) are the preview snapshot (`access.snapshot()`), `binding.map_preview` and the camera image. The only worker call is `expected_pose`, which returns a copy of the twin's targets (`runtime.py:249`). It never touches a serial port.
- The panel states "It never sends motor commands" (`accuracy_ui.py:118`). The `Monitor` menu in `ui.py` opens only this dialog.

## 3. Limit discovery (`desktop/source/lertx/limit_discovery.py`)

| Control | Location | Status |
|---|---|---|
| Speed ≤ 100 ticks/s, torque cap 1..300 | `ProbeSettings.__post_init__` (line 79), mirrored by `usb_bus.WRITABLE` (line 11), enforced per write at `usb_bus.py` `write` | PASS |
| Torque cap, speed and acceleration written before torque-on | `LimitProbe.run` (line 418) via `BusServo.configure` | PASS |
| Refuses to start with torque already on | `open_live_servos` (line 245), `LimitProbe.run` (line 414) | PASS |
| Explicit single-use, 60 s arming (`ARM`) | `DiscoveryController.arm` (487), `ARM_TTL` (451), `run` (528) | PASS |
| Bounded steps: goal advances `speed*dt`, `dt` ≤ 0.1 s, travel cap 2400 ticks | `sweep` (335) | PASS |
| Timeout and stall guards, tracking-error abort | `sweep` deadline (344), stall/velocity reasons, `tracking-error` (380), `timeout` (386) | PASS |
| Effort, temperature, torque-loss and read-failure aborts | `_read` (318–333) | PASS |
| Emergency stop from any thread, `finally` always releases torque | `emergency_stop` (510), `LimitProbe.run` `finally`, UI `shutdown` | PASS (F3) |
| No EEPROM write; saved manual calibration not replaced silently; rollback | `save_auto` (627) writes an inactive run plus `previous-calibration.json`; `activate` (728) and `rollback` (763) are explicit and logged | PASS |

### Findings

- **F1 (safety, REMEDIATED).** `ProbeSettings` accepted any `abort_load`, `abort_current`, `abort_temperature` and `max_lead`, so the emergency ceilings could be raised until they no longer protected anything. Zero or negative contact thresholds were also accepted. Fix: ceilings may only be tightened (`MAX_ABORT_LOAD` 300, `MAX_ABORT_CURRENT` 500, `MAX_ABORT_TEMPERATURE` 59, `MAX_LEAD_LIMIT` 200), and timeouts are bounded (`limit_discovery.py` lines 36–40, 79–100).
- **F2 (safety, REMEDIATED).** `back_off` only raised `load-persisted` when the back-off had completed. A joint that could not retreat inside `settle_timeout` kept torque on, recorded an unconfirmed limit and went on to the opposite sweep. Fix: a timed-out back-off now aborts with `backoff-incomplete` and releases torque (`limit_discovery.py:406`).
- **F3 (safety, REMEDIATED).** `FeetechBus` had no lock. The UI emergency-stop thread could write the torque-off frame in the middle of the probe thread's serial transaction, corrupting both. Fix: an `RLock` serialises `read` and `_write_checked` (`usb_bus.py` lines 58, 88, 114), so an emergency release waits at most one frame.

## 4. Supply chain, PowerShell, `manage.py`, secrets

- `desktop/locks/*.txt` and `desktop/source/requirements.txt` are unchanged by the branch. Every lock line is `==` pinned with `--hash=sha256` (224/224/194/200/200 hashes for darwin-arm64/darwin-x86_64/linux-arm64/linux-x86_64/windows-x86_64). No URL, VCS or range requirements. `requirements.txt` has 14 `==` pins and no hashes (pre-existing; installs go through the hashed locks). PASS.
- `desktop/manage.py:81-86` installs with `--only-binary=:all: --require-hashes -r <lock>` and runs `pip check`. The extra index `https://pypi.nvidia.com` is non-darwin only, and hash enforcement makes it safe against substitution. No `shell=True`, `eval` or `exec`. PASS.
- `desktop/tools/pyproject.toml` pins exact versions; `desktop/tools/uv.lock` carries sha256 for every artifact and only `files.pythonhosted.org` URLs. PASS.
- GitHub Actions in `.github/workflows/ci.yml` and `startup.yml` stay pinned by full commit SHA. The new `actions/setup-python` SHA `6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` matches tag `v7.1.0` (checked with `gh api`). `pytest==9.2.0` exists on PyPI. PASS.
- **F4 (supply chain, REMEDIATED).** `desktop/packaging/windows/bootstrap.ps1` downloaded `python-3.11.9-amd64.exe` and ran it silently with no integrity check. Fix: forced TLS 1.2, pinned SHA-256 `5ee42c4e…5fdde` (computed from the python.org download on 2026-12-12), and the script throws and deletes the file on mismatch before `Start-Process` (lines 53–62).
- `run.ps1` and `skills/agent/detect-before-install/scripts/bootstrap.ps1`: no downloads, `Invoke-Expression` or execution-policy bypass. PASS.
- Secrets: a scan for key/token/password/private-key patterns across `desktop/`, `.github/`, `run.ps1` and `docs/roadmap` finds only the pre-existing `llm.api_key` config field, which defaults to `""` and is redacted on export (`config.py:21,229`). No hardcoded credentials. PASS.

## 5. Checks run

- `cd desktop/source && QT_QPA_PLATFORM=offscreen /tmp/lertx-venv/bin/python -m pytest -q -p no:cacheprovider`: 420 passed. The new `tests/test_security_hardening.py` (15 tests) fails 12 of 15 with the fixes reverted and passes with them.
- `litai project validate`: ok.
- The Windows script was checked by static inspection and a test of its text, not executed (no Windows host).

## 6. Residual notes

- Live limit discovery on real hardware is untested; all motion tests use `SimServo`.
- `desktop/source/requirements.txt` has no hashes; consider removing it as an install source or hashing it.
