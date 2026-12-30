# Stage 2 review fixes · Block B

`add-supervised-retries-and-feedback-loops` · Revision 4 · SQLite schema 4

F2–F6 are implemented and await independent follow-up review. Task 2.1 is
open. Production worker admission and live dispatch are closed. The approved
specifications, [Revision 4 design](design.md), and task tracker were left as
found. The [Stage 2 review](review-stage-2.md#findings) defines the findings.
The verification also covers the [Block A fixes and cleanup incident](review-stage-2-fixes-a.md).

## F2 · Required proof of workspace handoff

**Root cause.** Dispatch saved the operation and worker only. Replay took
the optional handoff from the seal, and the capture reader took the service
unit from the intent it was checking. Removing the handoff or substituting
an unused unit could weaken the proof after dispatch.

**Fix.** Before calling the adapter, runner dispatch commits the acquisition
method and worker profile. For workspace acquisition it also commits the
verified input identity, reserved service unit, and digest of the exact
launch intent. The launcher uses that reservation. Replay requires the
workspace handoff based on the fixed stage contract and dispatch. It checks
the recorded intent and process state against the independent dispatch
record. Controlled reviews have a separate dispatch rule and use the
existing controlled response publisher.

**Changed files.** [Launcher](../../../harness/restricted_worker.py),
[trusted import](../../../harness/trusted_import.py),
[lifecycle replay](../../../harness/lifecycle.py),
[run state](../../../harness/run_state.py), and
[stage evidence](../../../harness/stage_evidence.py).
[Offline fixtures](../../../harness/tests/state_fixtures.py) and the
[history](../../../harness/tests/test_stage1.py),
[restricted worker](../../../harness/tests/test_restricted_worker.py),
[Stage 2](../../../harness/tests/test_stage2.py), and
[fake-provider](../../../harness/tests/test_fake_provider_e2e.py) tests use
the current proof shape.

**Regression and contract.**
`test_admitted_adapter_cannot_dispatch_an_agent_without_workspace_handoff`
checks refusal before the adapter call.
`test_workspace_seal_cannot_drop_dispatch_required_handoff` checks capture
corruption followed by seal field removal.
`test_workspace_intent_unit_is_bound_on_seal_finish_recovery_and_reload`
checks a different, unused unit at seal, finish, interrupted recovery, and
reload after success. While the attempt is open, failed verification keeps
the hold and leaves producer bindings inactive. Exact restoration lets the
same seal recover. These results exercise AR-06 and the attributable
completion and recovery requirements.

**Remaining limits.** Successful workspace reload depends on access to
retained capture bytes. Existing agent dispatch records that lack the
required proof are refused by current admission. A local cgroup observation
establishes local process state only. Provider effect verification and
production qualification remain pending.

## F3 · Complete trusted check claims

**Root cause.** The checkpoint compared only claims supplied by the handler.
For missing names, the runner read staged bytes and assigned its own digest
as authority.

**Fix.** The shared publisher checks the exact set of generated file
claims, staged paths, digests and bytes before publishing the group. It
checks revision claims separately and verifies approved reused originals
against their saved digests. The same publisher serves trusted checks,
workspace imports, and controlled responses.

**Changed files.** [Run state](../../../harness/run_state.py),
[stage evidence](../../../harness/stage_evidence.py), and the
[Stage 2](../../../harness/tests/test_stage2.py),
[orchestration](../../../harness/tests/test_orchestration.py), and
[history](../../../harness/tests/test_stage1.py) tests.

**Regression and contract.**
`test_check_refuses_incomplete_or_inexact_claims_before_first_publication`
covers missing and extra claims, the wrong path and the wrong digest. In the
missing case a fixture writes the second staged file after the handler
returns. All cases preserve staging, create zero published members, and
leave recovery without a trusted passing checkpoint.
`test_recovery_requires_a_saved_trusted_gate_pass_and_rechecks_its_artifacts`
checks recovery from a full, exact checkpoint. This restores the complete
trusted checkpoint contract in AR-06.

**Remaining limits.** Generic checks run as trusted runner code. Their
claims attest to the published group. An interruption during publication
can leave partial files, with activation still requiring the full seal and
committed SQLite outcome.

## F4 · Writer source and test provenance

**Root cause.** Trusted import validated the delta from `source/`, but
bound the writer's source and test outputs to independent files from
`output/`. Output reservation also treated tracked owned files as fresh
generated destinations.

**Fix.** The saved writer stage and approved ownership classify source
bindings, test bindings, and generated reports. A bound source or test
path may already be tracked. Its bytes come from the verified post-worker
source tree when changed, or the pinned start tree when carried forward.
Capture validation checks the whole delta against permitted ownership,
operations and file modes. The importer requires an owned delta and rejects
source or test copies in the generated report tree. Import and seal
verification use the same selection rules. Integration checks committed
bytes and requires bound paths in the sealed delta to be represented in
the baseline-to-candidate changes. An unchanged owned binding follows its
retained start evidence.

**Changed files.** [Trusted import](../../../harness/trusted_import.py),
[stage evidence](../../../harness/stage_evidence.py),
[writer prompt](../../../harness/orchestration.py), and
[Integration](../../../harness/checks.py).
Test changes cover the [real worker](../../../harness/tests/test_restricted_worker.py),
[probe](../../../harness/tests/fixtures/restricted_worker_probe.py),
[offline fixture data](../../../harness/tests/state_fixtures.py), and
[full SDLC fixture](../../../harness/tests/test_approvals.py).

**Regression and contract.**
`test_saved_sdlc_writer_publishes_only_from_the_verified_owned_tree`
starts Backend from a saved SDLC plan with approvals and tracked source and
test files. The real worker changes source bytes and mode, carries the test
forward, and emits a separate report. The test checks retained originals,
seal reload, and the clean starting checkout. It also checks refusal for
a second source copy in the report output, a report-only attempt, an
unowned edit and a source binding under test ownership.
`test_writer_delta_uses_retained_checkout_and_checks_all_paths` also
covers additions, edits and deletions in the captured delta. The full SDLC
fixture uses owned paths and operator commits before Integration. This
establishes per-file provenance under AR-05, AR-06 and AR-09 for the Stage 2
publication boundary.

**Remaining limits.** A required file binding must resolve to a regular
file in the verified result. Deletions can appear in the delta. Full
canonical checkout import and restoration, operator commit-chain
verification, and Integration reconciliation of every delta entry remain
task 5.2. Interrupted writer recovery to success remains gated.

## F5 · Exact Git retention reference

**Root cause.** Git's reference filter can return a descendant of the
requested name. The retention check compared the target and symbolic
target fields without comparing the returned name.

**Fix.** The existing retention verifier checks returned name, exact commit
ID, and empty symbolic target together. The existing checks of loose ref
components and local object storage still apply.

**Changed files.** [Git retention](../../../harness/artifacts.py) and
[Stage 2 tests](../../../harness/tests/test_stage2.py).

**Regression and contract.**
`test_packed_retention_ref_requires_the_exact_name_and_direct_target`
accepts the exact packed ref, refuses an identically targeted packed child
after removal of the exact ref, and refuses an exact symbolic ref. The
existing post-GC test confirms historical reads with the required exact
binding. This verifies the run and revision retention contract in AR-05
and AR-09.

**Remaining limits.** Historical source reads require the recorded ref and
the retained Git objects. A missing exact ref blocks the read even when
the commit object still exists through another ref.

## F6 · Physical publication and receipt paths

**Root cause.** Git index checks covered logical paths only. Freshness
checks on disk missed index entries with absent worktree files at physical
attempt and receipt destinations.

**Fix.** Under the project lock, reservation rejects tracked entries in
the physical artifact storage. The shared fresh-file publisher rechecks at
write time. Completion and receipt reconciliation also check before
activation. Generated logical paths retain their separate freshness and
index checks.

**Changed files.** [Fresh-file publisher](../../../harness/artifacts.py),
[stage evidence](../../../harness/stage_evidence.py),
[approval evidence](../../../harness/approval_evidence.py),
[run state](../../../harness/run_state.py), and
[Stage 2 tests](../../../harness/tests/test_stage2.py).

**Regression and contract.**
`test_tracked_physical_output_is_refused_at_reservation_and_at_write`
puts an otherwise absent physical file in the Git index, including after
reservation. The file stays absent and no passing checkpoint is written.
`test_tracked_physical_receipt_is_refused_on_reservation_and_reconciliation`
checks fresh reservation and pending receipt reconciliation, including
success after the fixture removes the index collision. This restores the
fresh destination contract in AR-06.

**Remaining limits.** The lock serializes participating Harness operations.
A separate process with runner permissions can still change the Git index
outside that lock. Staging and any already written files remain available
for reconciliation if publication stops before activation.

## Verification

The test environment was Ubuntu 24.04 on WSL2 kernel
`6.6.87.2-microsoft-standard-WSL2`, Bubblewrap `0.9.0-1ubuntu0.3`,
systemd `255.4-1ubuntu8.18`, Python 3.12.3, and the pinned native OpenCode
1.19.6 ELF. The suite used a direct disposable copy of the ELF, a disposable
HOME and XDG configuration, and fresh test-owned Git, SQLite and capture
data. The effective reviewer configuration check reads the working
`opencode.jsonc` and runs native OpenCode preflight in a separate network
namespace using `unshare -Urn`. Provider traffic in the E2E tests uses the in-sandbox fake
endpoint with synthetic tokens. Worker admission and effect verifier patches
were confined to the relevant fixture processes.

- `python3.12 -B -m unittest -v harness.tests.test_stage2 harness.tests.test_restricted_worker harness.tests.test_fake_provider_e2e`.
  **52 passed in 157.161 s, with zero skips**. This includes the targeted F2–F6 regressions, **8 fake-provider
  E2E tests**, and the F1 sealed stdin and F7 holder, cancellation, crash and
  cleanup-guard regressions.
- `python3.12 -B -m unittest discover -v -s .`.
  **223 passed in 332.183 s, with zero skips**. The working OpenCode reviewer permission check and both planning scope matrices passed.
- Strict OpenSpec validation passed for this change and all **5** current
  items. Syntax compilation passed for all **17** edited Python files
  without writing bytecode.
- Scoped diff and whitespace checks covered the Block B paths, including
  untracked files. The approved specifications and design show no diff.

The Block A cleanup incident was used to review temporary paths and test
teardown. Recursive cleanup used directories allocated to the tests or
the launcher. Index edits, history corruption, and file changes were
limited to each disposable project. The cleanup-guard regression preserved
the sibling sentinel. Stage 2 remains pending independent review.
