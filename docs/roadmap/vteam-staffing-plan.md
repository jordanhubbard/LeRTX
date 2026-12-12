# vteam staffing, architecture and risk plan

- **Status:** active
- **Owning queue item:** [VTEAM-001](active-work.md#vteam-001-staff-and-sequence-the-autonomous-engineering-initiative)
- **Completion / archival evidence:** pending while VTEAM-001 remains open
- **Task:** `01a26919-d7ed-7bca-9cf3-911ec82e2464` (initiative task 1 of 6)
- **Branch:** `vteam/lertx-autonomous`
- **Authority:** subordinate to `PROJECT.md` and
  [active work](active-work.md). This plan assigns people/roles; it changes no
  product requirement, safety gate or acceptance criterion.

## 1. What was reviewed

PROJECT.md, README.md, Makefile, `literate.project.json`, `SKILL.md`/`AGENTS.md`,
`desktop/` (README, `manage.py`, `source/lertx`, `source/tests`, `locks/`,
`packaging/`, `tools/`), `components/`, `flavors/`, `workflows/`,
`.github/workflows/{ci,startup}.yml`, `docs/architecture`, `docs/roadmap`, and the
`verification/` evidence directory.

## 2. Architecture summary (as found)

| Layer | Where | Notes |
| --- | --- | --- |
| Authority | `PROJECT.md`, `components/*/component.md`, `flavors/`, `workflows/` | Literate AI (`litai`) project, profile `canonical`, project version 1.3.0. Specs are authority; the operator has approved direct repair of retained generated desktop source. |
| Desktop app | `desktop/source/lertx/` (~10k lines Python: Qt/PySide6 UI, `runtime.py`, `scene.py`, `physics.py`, `robot*.py`) | Single Qt app; `ui.py` (~1300 lines) is the largest module. |
| Rendering | `graphics.py` selects backend: OVRTX+OVStage (Linux x86-64/ARM64, Windows) or in-tree Metal (`metal_ovrtx.py`, `metal_ovstage.py`) on macOS | Darwin never installs/imports `ovrtx`/`ovstage`. |
| Physics | Newton 1.6.1 on Warp 1.18.0 (`cuda:N` on NVIDIA, CPU on macOS) | Fixed timestep, ordinal-stamped committed states. |
| Physical twin | `hardware.py` (`HardwareSession`), `usb_bus.py` (Feetech), `hardware_calibration.py`, `setup_calibration.py`, `joint_binding.py`, `physical_preview.py`, `telemetry.py`, `camera.py`, `robot_session.py` | Read-only by default; arming, bounded motion and calibration wizard (with EEPROM backup/rollback) are explicit, separate workflows. |
| Setup/packaging | `desktop/manage.py`, `desktop/locks/*.txt` (hash locks for darwin-arm64/x86_64, linux-arm64/x86_64, windows-x86_64), `requirements.txt`, `desktop/packaging/`, `run.ps1`, Makefile | Make targets wrap `manage.py`: build, run, test, doctor, install, package, rebuild, clean. |
| Verification | `desktop/source/tests` (~55 files, 160-test native suite), `verification/release_check.py`, `verification/*.json` evidence | Portable subset runs in CI; native GPU suites are run on operator-owned hosts. |
| CI | `ci.yml` (ubuntu-24.04 portable `release_check.py` + `litai verify` pinned to literate-ai **1.2.0** wheel by sha256); `startup.yml` (ubuntu/windows/macos x Python 3.11/3.12 startup) | No hosted NVIDIA or ARM64 runners. |

Dependency pins live in four places that must move together: `requirements.txt`,
`desktop/locks/*.txt`, the `ci.yml` pip line, and Flavor/Component resolution
(`flavors/desktop-python`, `components/*/component.lock.json`, `literate.project.json`
lifecycle-driver identities). Several `verification/*.json` files are bound to the
source digest and must be refreshed after changes.

## 3. Findings that drive staffing

1. **Cross-cutting dependency change is hash-lock heavy.** Five platform locks plus
   wheel custody (`desktop/wheels`, `verification/native_wheels.py`,
   `repair_usd_wheel.py`) make "update to latest" a multi-platform operation.
2. **Real hardware is a safety boundary.** Motor writes, EEPROM calibration and
   torque control exist. Tasks 3 and 4 (monitoring, limit discovery) sit next to
   this boundary; "sensor-feedback-only" limit discovery implies *moving* motors.
3. **Physical-vs-simulation accuracy** needs telemetry (`telemetry.py`, `physical_preview.py`),
   camera frames (`camera.py`), and rendered frames from the viewport; a clock/ordinal
   alignment problem exists (the live-preview note records one 47 ms sample, not a bound).
4. **Framework upgrade is lifecycle-gated.** Moving off literate-ai 1.2.0 requires
   the `litai project lifecycle rebind-standard` plan/apply flow, never hand edits;
   `framework-1.2.0-*` files show the previous migration's shape.
5. **Test coverage is uneven by platform.** macOS is a development host (Metal, no
   NVIDIA); Linux ARM64/Windows/NVIDIA coverage depends on remote operator hosts
   and is historical for the current SDK combination.
6. **Open items** carried from PROJECT.md: Windows/ARM64 refresh, physical-arm
   qualification, two-core cold-cache qualification, accepted-source receipt blocked
   on a framework Windows probe defect.

## 4. Role decisions

Catalog: project_manager, software_engineer, ui_engineer, qa_engineer,
operations_engineer, security_engineer, data_engineer, product_designer.

| Role | Staff? | Why / scope |
| --- | --- | --- |
| project_manager | **Yes** | Sequencing, gate ownership, risk register, evidence/doc hygiene across six dependent tasks, branch discipline (no pushes to `main`). |
| software_engineer | **Yes (lead, 2 workstreams)** | Owns tasks 3 and 4 core logic (sensor fusion/error metrics; limit-discovery state machine over `hardware.py`/`usb_bus.py`) and the code side of tasks 2/5 (API breakage from SDK/framework upgrades). |
| qa_engineer | **Yes** | Task 6 owner; builds platform matrix, hardware-free emulators/fixtures, regression and native suites; independent verification of 3/4 acceptance. |
| operations_engineer | **Yes** | Tasks 2, 5, 6: lock regeneration for five platforms, `manage.py`/packaging, CI workflows, litai upgrade and rebind flow, remote-host access. |
| security_engineer | **Yes (gated review, part-time)** | Supply-chain review of the dependency bump (hash locks, wheel custody), literate-ai release provenance, and safety review of autonomous motor motion (task 4) and credential handling (API key must stay out of logs/exports). |
| ui_engineer | **Yes (task 3, light on 4)** | Accuracy-monitor panel in the Qt UI (`ui.py`, `viewport_ui.py`, `hardware_ui.py`): overlay of camera vs render, error readouts, discovery progress/abort. Must keep the UI responsive and consistent with existing dark workspace. |
| data_engineer | **Yes (task 3, part-time)** | Defines the metric schema, timestamp alignment, storage/format of recorded sessions and discovered limits (versioned JSON compatible with LeRobot calibration import), and analysis scripts for accuracy thresholds. |
| product_designer | **Limited** | Short engagement on task 3/4 UX only (what "accuracy" looks like to an operator; how autonomous discovery is explained, armed, and aborted). Not needed for 1, 2, 5, 6. |

Rejected alternatives: no separate ML/robotics role exists in the catalog; the
software_engineer carries kinematics and fusion, with data_engineer supporting the
statistics. No staffing is needed for photo reconstruction (Astra) except regression
checks under QA.

## 5. Task-to-role mapping

| # | Task | Lead | Support | Skills required | Output |
| --- | --- | --- | --- | --- | --- |
| 1 | Review and staffing | project_manager | — | project-management, repo analysis | this plan |
| 2 | Update dependencies to latest compatible | operations_engineer | software_engineer, security_engineer, qa_engineer | Python packaging, hash-lock tooling, NVIDIA SDK/OpenUSD/Warp/Newton/PySide6 knowledge | updated `requirements.txt`, five locks, CI pins, Flavor/lock resolution, upgrade notes with per-package compatibility results |
| 3 | Real-time physical-vs-sim accuracy monitor | software_engineer | ui_engineer, data_engineer, product_designer, qa_engineer | Python/Qt, existing `camera.py` capture path, time-series sync, Newton/USD kinematics | `lertx` module for fused metrics, UI panel, recorded session schema, hardware-free tests |
| 4 | Sensor-feedback-only joint-limit discovery | software_engineer | security_engineer, data_engineer, qa_engineer, product_designer | Feetech protocol, torque/current/position feedback, safety state machines | discovery workflow integrated with existing arming gates, persistence into calibration format, emulated-bus tests |
| 5 | Upgrade literate-ai and migrate manifests/specs | operations_engineer | software_engineer, project_manager | `litai` lifecycle (`update`, `rebind-standard`, `lock`, `verify`), spec authorship | new pin in `ci.yml`, migrated `literate.project.json`/specs, passing `litai verify` |
| 6 | Build/test/fix on all platforms | qa_engineer | operations_engineer, software_engineer | Cross-platform CI, remote-host runs, triage | green matrix, refreshed `verification/*.json`, fix PRs |

## 6. Recommended sequencing

```
1 plan ─► 2 deps ─► 5 litai upgrade ─► (3 monitor ∥ 4 discovery) ─► 6 full matrix
                 └────────────── 6 runs a smoke pass after each stage ────────┘
```

- 2 precedes 3/4 so new code targets the final Newton/Warp/USD/Qt APIs.
- 5 follows 2 because both rewrite lock/Flavor resolution and identities; doing
  them together confuses attribution of failures. If the litai release requires
  a newer Python or changes lock format, swap the order and note it in the PR.
- 3 and 4 are independent (3 consumes telemetry; 4 drives the arm) and can run in
  parallel, but both touch `hardware.py`/`telemetry.py`: agree an interface first
  (section 9) to avoid merge conflicts.
- 6 is continuous: a smoke pass after every stage, a full pass at the end.

## 7. Platform test matrix

| Target | Renderer | Hosted CI? | Coverage expected |
| --- | --- | --- | --- |
| Ubuntu x86-64 (GitHub runner) | none (portable) | Yes (`ci.yml`, `startup.yml`) | `release_check.py`, portable pytest, package, litai verify |
| Windows (GitHub runner) | none (startup only) | Yes (`startup.yml`, py 3.11/3.12) | startup, setup flow |
| macOS (GitHub runner / local Apple Silicon) | Metal | Yes (`startup.yml`) + local | Darwin lock install, Metal warmup, Metal integration tests, portable suite |
| Linux x86-64 NVIDIA RTX | OVRTX/OVStage | No — operator host | full 160+ native suite, warmup |
| Linux ARM64 NVIDIA (GB10) | OVRTX/OVStage | No — operator host | full native suite; glibc >= 2.39 |
| Windows 11 NVIDIA (L40 / RTX 5080 Laptop) | OVRTX/OVStage | No — operator host | full native suite, Start Menu launch |
| Omarchy/Arch RTX | OVRTX/OVStage | No — operator host | full native suite |
| Physical SO-101 pair | n/a | No | hardware qualification for 3 and 4 (operator-present) |

Python versions: 3.11 and 3.12 (CI matrix). Add 3.13 only if the dependency update
shows all locks resolve on it; otherwise record it as unsupported.

Per-task minimum matrix: **2** all rows (lock install + warmup); **3** portable +
macOS + one NVIDIA target + emulated telemetry (hardware optional); **4** portable
+ emulated bus on every target; physical arm only with operator approval; **5**
Ubuntu hosted `litai verify` + local macOS; **6** every row.

Where a row cannot be run (no host or credentials), the result must be recorded as
"not run", never inferred from another platform.

## 7a. Commands per stage

`make build`, `make test`, `make doctor`, `make package`; `python verification/release_check.py`
(portable); `python desktop/manage.py test|doctor|warmup`; `litai project validate`,
`litai verify`, `litai lock`, `litai rebuild --allow-host-execution --update-receipt`
(requires operator acknowledgement for host execution).

## 8. Handoff gates

Each gate requires a written note in the PR/commit with evidence; the next role
does not start on the output until the gate is met.

| Gate | From → To | Exit criteria |
| --- | --- | --- |
| G1 Plan accepted | PM → all | This document committed on `vteam/lertx-autonomous`; roles agreed. |
| G2 Dependency candidate | ops → security, QA | Candidate set resolves on all five locks with hashes; no unpinned/URL deps; changelog of major bumps; known-breaking APIs listed. |
| G3 Dependency accepted | security, QA → software | Security sign-off on provenance; portable suite and macOS Metal pass; NVIDIA warmup result recorded (pass or "not run" with reason). |
| G4 Framework migrated | ops → all | `litai project validate` and `litai verify` pass; project identities rebound via supported flow; no hand-edited pins; docs authority review refreshed. |
| G5 Interface agreed | software ↔ software, data | Written module interface for fused sample/metric types and limit record schema before parallel work. |
| G6 Safety review (task 4) | software → security, QA | Discovery cannot move motors without explicit arming; bounded torque/velocity/travel; abort and timeout paths tested on emulated bus; EEPROM backup/rollback retained; no write outside calibrated envelope unless the user opted in. |
| G7 UX review (3, 4) | ui/product → QA | Panel states: no device, stale data, degraded camera, error; responsive under load; no secrets in screenshots/logs. |
| G8 Feature complete | software → QA | Unit tests (hardware-free), documentation in `docs/user/hardware.md` and architecture notes, spec updates in `components/desktop/*.md`. |
| G9 Release matrix | QA → PM | Section 7 matrix executed; every cell is pass / fail-with-issue / not-run-with-reason; `verification/*.json` refreshed for changed source; branch pushed (never `main`) with a PR. |

## 9. Interfaces to settle early (G5)

- **Time base:** one monotonic clock and ordinal for physical samples, camera frames
  and rendered frames; document the tolerated skew.
- **Fused metric record:** per joint angle error (deg), end-effector position error
  where kinematics permit, image-space error where camera pose is known, staleness,
  confidence; explicitly "unverified" when camera extrinsics are unknown (consistent
  with PROJECT.md's rule that a photo alone does not establish scale).
- **Limit record:** per joint min/max encoder ticks and degrees, method, timestamp,
  motor id, evidence (feedback traces), and device identity; convertible to the
  existing calibration/binding schema (`hardware_calibration.py`, `joint_binding.py`)
  and never overwriting saved calibration without backup.
- **Read-only default:** monitoring (task 3) must use the read-only path
  (`ReadOnlyReader`, `physical_preview.py`); only task 4 may request motion.

## 10. Risk register

| # | Risk | L | I | Mitigation | Owner |
| --- | --- | --- | --- | --- | --- |
| R1 | Latest SDKs (OVRTX/OVStage/Newton/Warp/PySide6) break APIs or lack ARM64/Windows wheels | M | H | Stage bumps one family at a time; keep previous locks until the new set passes; record incompatible latest as "latest compatible". | ops |
| R2 | Hash locks/wheel custody drift (`desktop/wheels`, `repair_usd_wheel.py`) | M | M | Use `resolve_native_locks.py` flow; verify each platform's lock installs. | ops |
| R3 | Supply-chain risk in newer releases or the litai wheel | L | H | Hash-pinned wheels, release provenance check, security review at G3/G4. | security |
| R4 | Autonomous limit discovery damages hardware (stall, overtemperature, cable strain) | M | H | Torque/current/temperature thresholds, small steps, gripper-specific handling, abort, watchdog heartbeat, emulator-first, operator-present physical test. Existing 3-tick boundary-noise finding means discovered limits need a margin policy. | software, security |
| R5 | Discovery overwrites good calibration | L | H | Backup + rollback (already specified for wizard); write only after confirmation. | software |
| R6 | Feedback alone is ambiguous (stalled vs. contacting obstacle vs. mechanical limit) | M | M | Require agreement of position stall + load signal; report confidence; allow rejection. | software, data |
| R7 | Sim/physical time skew yields misleading accuracy numbers | M | M | Shared clock, ordinals, report skew in the metric; treat 47 ms sample as unbounded. | software, data |
| R8 | Monitor load degrades the viewport frame rate | M | M | Off-thread processing, bounded queues, benchmark with `verification/benchmark_window.py`. | software, ui |
| R9 | litai upgrade invalidates receipts and identities; framework Windows probe defect still blocks accepted-source receipt | H | M | Use supported rebind; track the upstream issue; record receipt state truthfully. | ops |
| R10 | No hosted NVIDIA/ARM64/Windows-GPU CI, so native coverage depends on operator hosts | H | M | Request host access up front; mark not-run cells; do not claim parity. | PM, QA |
| R11 | Physical hardware unavailable to agents | H | M | Emulated bus/telemetry for acceptance; physical qualification stays a separately tracked operator step. | PM |
| R12 | Secrets (NVIDIA API key) leak through logs/recordings from new data capture | L | H | New recordings contain only motor/camera/metrics data; security review; keep default key blank. | security |
| R13 | Camera frames contain private imagery | M | M | Store derived metrics by default; frames only on explicit opt-in. | data, security |
| R14 | Merge conflicts: 2, 5 touch locks; 3, 4 touch `hardware.py`/`ui.py` | M | L | Sequence per section 6; small PRs; rebase on the branch daily. | PM |
| R15 | Generated-source drift vs. specs (direct repair is allowed but specs are authority) | M | M | Update `components/desktop/*.md` with each feature; run `litai project validate`. | software, ops |

L = likelihood, I = impact (L/M/H).

## 11. Working agreements

- All work lands on `vteam/lertx-autonomous`; nothing is pushed to `main`.
- Each task ends with tests run on this host plus a clear statement of what could
  not be run. Fabricated or inferred platform results are not allowed.
- Specifications and `PROJECT.md` are updated in the same change as behaviour.
- Physical-arm motion is never run by an agent without operator presence and consent.
- Evidence files in `verification/` are refreshed only from real runs.

## 12. Open questions for the operator

1. Which operator hosts (Linux x86-64 NVIDIA, ARM64 GB10, Windows 11, Omarchy) will
   be reachable for task 6, and by what mechanism?
2. Is physical SO-101 hardware available for task 4 qualification, and who is present?
3. Which litai release is the target for task 5, and may the Windows receipt-probe
   defect be treated as a known blocker?
4. Is Python 3.13 in scope for the dependency update?
