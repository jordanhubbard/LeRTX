# Literate AI 1.4.0 upgrade

- **Status:** active
- **Owning queue item:** [VTEAM-001](active-work.md#vteam-001-staff-and-sequence-the-autonomous-engineering-initiative)
- **Completion / archival evidence:** pending the parent-tree `litai update` (see Blocker); Standard lifecycle rebound to 1.4.0 in task `01a26919-dca3-79ab-9dc2-8c84ab8f4e86`; rebind plan [framework-1.4.0-rebind-plan.json](../../verification/framework-1.4.0-rebind-plan.json)

## Version changes

| Item | Before | After |
| --- | --- | --- |
| Installed `litai` CLI | 1.2.0 | 1.4.0 (`git 0cbeae5d5d2442e21aeaf8f7222a51f801ae1702`, publication unverified) |
| `lifecycle_driver.framework_distribution_identity` | `sha256:ab4be82d…c361d` | `sha256:987db9a1…2784` (litai 1.4.0 wheel, 1719 members) |
| Standard policy identity (`literate-ai-standard` 1.0.0) | `sha256:a5ca0d6d…5ac7` | unchanged |
| Test-receipt runner identity | `sha256:55c31294…b35ed` | `sha256:d215fb91…c577dac8` |
| `.literate/initialization-origin.json` / parent `v1.2.0` | 1.2.0 (`04d033b9`) | **unchanged** (see blocker) |
| `literate.project.json` `/version` | 1.3.0 | 1.3.0 (project version is independent) |

The only manifest edit is `literate.project.json` (`lifecycle_driver`, `test_receipt_policy`), applied with
`litai project lifecycle rebind-standard <plan> --apply --authorize-rebind`.
`literate.release.json` already validates under the 1.4.0 schema (`literate-ai/release-policy@2`).

## Validation output (after rebind)

- `litai project validate` → `ok: true`, project `lertx`, agent skill `SKILL.md`.
- `litai doctor` → `ok: true` (host preflight ready, macOS arm64, codex authenticated; reports no project because it runs as an operator preflight).
- `litai verify` → authority **pass**, locks **pass** (3 committed locks current),
  source-intelligence skipped (provider `none`), html-observability skipped,
  receipt **fail**: `project.test_receipt_stale: configured project test receipt does not bind the current project authority revision`.
  The receipt failure is pre-existing: the identical failure occurs on the commit before this change.
  Clearing it requires `litai rebuild` (generates and executes host code), which needs an explicit
  operator acknowledgement (`--allow-host-execution`) and model access; it was not run here.
- Desktop tests: `cd desktop/source && QT_QPA_PLATFORM=offscreen python -m pytest -q` → **346 passed, 71 subtests passed**.

## Blocker: `litai update` to 1.4.0

Published upstream tags end at `v1.3.1`; 1.4.0 exists only as commit `0cbeae5d…` (fetchable by SHA).
`litai update --follow-ref 0cbeae5d… ` plans 26 upstream-added and 49 upstream-only files plus
conflicts in `.gitignore`, `AGENTS.md` (both locally customised) and `samples/hello-component/component.md`.
Applying it additionally triggers the 1.4.0 derived-layout migration, which relocates
the entire framework tree (`components/`, `docs/`, `flavors/`, `skills/`, `.literate/`, ... ~587 paths) under `litai/`.
Every `--apply --adopt-added` attempt rolled back with
`project.documentation_unreachable: litai/docs/user/bootstrap.md` (the new bootstrap document is only linked
from `AGENTS.md`/`CLAUDE.md`, which the update leaves untouched because of the local customisation),
leaving the tree half-migrated; the tree was restored with `git checkout`.
Without `--adopt-added` it fails with `agent_skill.reference_missing: use-connected-a2a-peers/SKILL.md`.

Follow-up (needs an operator decision on moving the repository into the contained `litai/` layout):
merge the `AGENTS.md`/`.gitignore` customisations with upstream, link `docs/user/bootstrap.md` from reachable
documentation, then re-run `litai update --follow-ref 0cbeae5d… --apply --adopt-added` and
`litai project lifecycle rebind-standard`, followed by `litai rebuild` to refresh the receipt.
