# Task 4.2 implementation

Task 4.2 is implemented on the Task 4.1 working slice over the accepted
Stage 3 baseline `fe3c1426a4f808f5e40fb1b7f9878720ce2f8095`. Stage 4
has 0 of 2 tasks accepted. Both tasks await independent review and owner
acceptance. The change has 8 of 18 tasks accepted. Stage 5 depends on
Stage 4 acceptance. [Task tracker](tasks.md#4-verified-feedback-and-read-only-eligibility)
· [Task 4.1 report](implementation-task-4-1.md)

## Implementation

- `RunStore.inspect_remediation` uses the same protected SQLite copy as
  retry inspection. It requires an active, closed Quality Gate attempt
  with a typed product failure and rechecks the complete Task 4.1 report
  set, original inputs, producer links, upstream approvals and failed
  checkout. It compares the bound Integration diff with the shared
  baseline-to-candidate diff renderer.
- The feedback index carries the exact result and findings bindings for
  every applicable source, including passing checks. It also includes
  the failed revision and diff, approved requirements, architecture
  and applicable UX inputs, original decision receipts, the saved
  execution graph, and the original `implementation-tasks` snapshot.
  It resolves each reference under its artifact ID, verifies retained
  bytes on read, identifies ignored ambient files and rejects stale
  references.
- The operator supplies `changes_by_report`, a map from each actionable
  result artifact ID to proposed project-relative paths and operations.
  An empty map for one report means the operator identified no eligible
  implementation change for that report. Design Review permits only the
  applicable Frontend writer with verified UX authority. Security Review
  requires a proposed implementation change within approved ownership.
  QA and Code Review use the same ownership checks. The intersection must
  identify one writer. Findings are opaque bytes for this decision.
- Eligible inspection returns the target role from the saved plan, the
  prior writer attempt and its evidence, ownership, approval stage IDs,
  saved output templates, original feedback and operator instructions.
  The inspection token binds the state version, gate, verified original
  bindings, target, ownership, output templates and intent. A missing
  route, exhausted budget or held project can still return verified
  feedback. Invalid evidence fails closed.

[Revision 4 AR-08](design.md#ar-08--unambiguous-reports-and-complete-feedback)
· [Revision 4 AR-10](design.md#ar-10--atomic-remediation-and-operator-flow)
· [Original delivery requirement](specs/workflow-orchestration/spec.md#requirement-supervised-product-remediation-and-original-delivery)
· [Ownership requirement](specs/workflow-planning/spec.md#requirement-exclusive-implementation-ownership)

## Contract Coverage Matrix

The [updated Task 4.2 matrix](review-stage-4-fixes.md#contract-coverage-matrix)
records the current assertions and the S4-F1 and S4-F2 regression tests.
The table below records the implementation slice reviewed in the original
[Stage 4 review](review-stage-4.md).

Task 4.2 tests are in [test_remediation.py](../../../harness/tests/test_remediation.py).

| Required contract | Test | Checked result |
| --- | --- | --- |
| Remediation requires a current typed product failure | `test_no_writer_and_feedback_before_and_after_current_product_verdict`, `test_gate_provenance.test_quality_declines_negative_qa_with_incomplete_or_invalid_last_pair`, `test_gate_provenance.test_recover_verified_negative_only_as_product_failure` | Early negative review gives no request. The Task 4.1 regressions cover incomplete report sets and recovery of a sealed negative only as product failure. |
| Backend route and Security Review implementation scope | `test_backend_delivery_and_read_only_routing_matrix` | QA, Code Review and Security Review all permit the approved Backend edit. An empty Security Review assessment, outside paths, a disallowed operation and an owned path paired with a shared path give no route. |
| Frontend with UI approval and intersection across all actionable sources | `test_frontend_ui_intersection_and_stale_approval` | Design, Code and Security Review agree on Frontend. Backend Code Review plus Frontend Design and Security Review gives no route. Design Review cannot route to Backend. Missing, substituted and durably invalidated UX receipts each refuse eligibility. |
| No writer | `test_no_writer_and_feedback_before_and_after_current_product_verdict` | A baseline-only candidate has original feedback after the typed negative and no remediation request. |
| Exact result and findings delivery with current producer links | `test_backend_delivery_and_read_only_routing_matrix`, `test_frontend_ui_intersection_and_stale_approval` | Original IDs resolve to the correct stage, attempt, producer sequence and bytes. Passing QA remains in the full-stack index. Replacing a findings file prevents reinspection and further reads from the old index. |
| Feedback cannot substitute paths, scope, role or permissions | `test_backend_delivery_and_read_only_routing_matrix` | Authority-shaped text is delivered byte for byte. The role, operation policy and output bindings come from the saved plan. Traversal, cross-artifact retained paths and stale ambient report paths cannot replace originals. |
| Original plan, failed revision and diff, approval and role bindings | `test_backend_delivery_and_read_only_routing_matrix`, `test_frontend_ui_intersection_and_stale_approval`, `test_changed_plan_and_attributed_but_inexact_diff_are_refused` | The request carries the original plan snapshot, prior writer evidence and requirements and architecture receipts. Applicable UX originals are indexed. A regenerated diff must match its bound original. A stored role substitution is refused at plan admission. |
| Read-only budget and project holds | `test_budget_and_project_hold_block_verified_feedback`, `test_backend_delivery_and_read_only_routing_matrix`, `test_frontend_ui_intersection_and_stale_approval` | Remaining allowance is 2, 1 and 0 at iterations 0, 1 and 2. An unresolved attempt in another run blocks the route and remains held. Fixture snapshots verify exact project file names and bytes on eligible and refused reads. Adapter call counts stay fixed. |
| Mutation and dispatch stay unavailable | `test_no_remediation_mutation_is_exposed`, `test_backend_delivery_and_read_only_routing_matrix` | The Python authorization method is absent. The CLI rejects the mutation command. Advance remains blocked with no new adapter call after inspection. |

## Verification

| Check | Result |
| --- | --- |
| Targeted remediation, Quality Gate and controlled review suites | 62 passed, zero skips, including all 6 Task 4.2 tests. |
| Full offline suite | 281 passed, zero skips. The run includes the Stage 1–3 regressions, planning scope matrices and native fake-provider qualification tests. |
| Strict OpenSpec | 5 passed, zero failed. Apply is ready with 8 of 18 tasks accepted. |
| Scoped diff and static checks | 14 Python files parsed and SDLC workflow JSON decoded. Tracked diff and new-file whitespace checks passed. Local links and task statuses agree. The index is empty. Revision 4 artifacts match approval commit `f9c77ae`. Two pre-existing CRLF-only diffs are outside the implementation slice. |

Verification ran in WSL2 with Python 3.12.

```sh
TMPDIR=/dev/shm python3.12 -B -m unittest -v \
  harness.tests.test_remediation harness.tests.test_gate_provenance harness.tests.test_reviewer
TMPDIR=/dev/shm python3.12 -B -m unittest discover -v
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
```

## Limits

The routing API takes a per-report assessment from the operator because
the Task 4.1 result schema records the disposition and identity. It does
not encode a semantic defect owner. The inspection supplies input context
for a possible later request, with no authorization or output reservation.
The tests use disposable SDLC runs and offline worker fixtures. The
iteration 1 and 2 allowance cases isolate the budget predicate using
verified iteration 0 feedback. The cross-run hold case uses a durable
attempt in the fixture store. Stage 5 implementation and CLI wiring are
outside this checkpoint. Production admission and live dispatch stay
closed. No real provider calls were made.

## Verified slice

The combined fingerprint covers 15 implementation and test files,
including the workflow JSON and the two new Python files. The earlier
Task 4.1 fingerprint identifies the slice before the shared inspection
and diff helpers changed. The Task 4.2 fingerprint covers the four Python
files touched in this operation. Tracking documents are checked separately.

| Slice | SHA-256 |
| --- | --- |
| Combined Stage 4 over accepted Stage 3 | `fc870f9544ff4530588a7e121a3b48b444abc91d8585303dd90a0fc8abe0ff44` |
| Task 4.2 files | `7f646637c6c83970ac486dce2a225c8f851ac502124ec74705ff4408d7589249` |

```sh
{
  git diff --name-only -z fe3c1426a4f808f5e40fb1b7f9878720ce2f8095 -- 'harness/*.py' harness/workflows/sdlc.json
  git ls-files --others --exclude-standard -z -- 'harness/*.py'
} | LC_ALL=C sort -zu | xargs -0 sha256sum | sha256sum
sha256sum harness/checks.py harness/remediation.py harness/run_state.py harness/tests/test_remediation.py |
  sha256sum
```
