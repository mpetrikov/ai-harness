# Stage 4 implementation fixes

S4-F1 and S4-F2 fixes await independent review. The last independent
verdict was PASS for Task 4.1 and FAIL for Task 4.2 and Stage 4. Stage 4
has 0 of 2 accepted tasks. The change has 8 of 18 accepted tasks. Stage 5
remains blocked on Stage 4 acceptance.
[Original review and closure criteria](review-stage-4.md#findings) ·
[Task tracker](tasks.md#4-verified-feedback-and-read-only-eligibility)

## S4-F1 · Ownership and architecture approval

The architecture review shows the writer declarations from the validated
plan. Its review ID, decision and receipt bind those declarations,
including role, source and test paths, operations and approval stages.
The existing approval replay checks the identity and receipt digest.
The existing approval staleness check compares the review against the
current plan when verifying authority for execution.

Reload checks historical publications using the approved ownership.
Remediation inspection verifies the original production, approval
receipts and failed candidate with that same ownership. It returns the
verified feedback and refuses routing with `changed_approved_ownership`
if the declarations differ from the saved plan. Both sources must agree
before inspection derives a target, builds a request or issues a token.
The approved declarations are part of the existing decision evidence in
the canonical store. Schema 8 identifies the extended approval evidence
contract. The existing version check refuses older stores and preserves
their evidence.
[Approval evidence](../../../harness/approval_evidence.py) ·
[Lifecycle replay](../../../harness/lifecycle.py) ·
[Revision 4 AR-07](design.md#ar-07--full-ownership-delta)

## S4-F2 · Proposed operations and the failed revision

After scoped writer selection, inspection requires reports that mention
the same path to agree on its operation. It reads the failed commit's Git
tree. Edit and delete require a tracked regular file. Add requires an
absent path and directory types for its existing ancestors. Proposing an
added file and one of its descendants also fails. The refusal reasons are
`conflicting_proposed_operations` and `inapplicable_proposed_operation`.
Both keep the verified feedback and return `None` for the request and token.
[Inspection](../../../harness/remediation.py) ·
[Revision 4 AR-08](design.md#ar-08--unambiguous-reports-and-complete-feedback) ·
[Revision 4 AR-10](design.md#ar-10--atomic-remediation-and-operator-flow)

## Contract Coverage Matrix

Bare test names refer to [test_remediation.py](../../../harness/tests/test_remediation.py).

| Task 4.2 contract | Tests | Assertions and scope |
| --- | --- | --- |
| Current typed product failure | `test_no_writer_and_feedback_before_and_after_current_product_verdict`, `test_gate_provenance.test_quality_declines_negative_qa_with_incomplete_or_invalid_last_pair`, `test_gate_provenance.test_recover_verified_negative_only_as_product_failure` | Inspection before the gate returns `no_current_product_failure`. After the verified negative it indexes findings. Gate tests exercise incomplete evidence and recovery of the same attempt only as product failure. |
| Backend and Security implementation scope | `test_backend_delivery_and_read_only_routing_matrix` | Common QA, Code and Security edits select the Backend role and return a token. Empty Security, a disallowed operation, an unowned path and an owned path paired with a shared path yield neither request nor token. |
| Frontend, Design scope and UX authority | `test_frontend_ui_intersection_and_stale_approval` | Common Frontend edits require a request and token, the Frontend role, the UX approval stage and indexed UX originals. Incompatible writers and a Backend proposal from Design yield neither request nor token. Missing and substituted UX receipts raise a state error. Durable UX invalidation gives a stale-binding refusal. |
| No writer | `test_no_writer_and_feedback_before_and_after_current_product_verdict` | A baseline-only run with a negative gate returns `no_applicable_writer`, indexed Code findings and no request. |
| Original report delivery and untrusted text | `test_backend_delivery_and_read_only_routing_matrix`, `test_frontend_ui_intersection_and_stale_approval`, both new regressions | Actionable pairs are read using their indexed retained bytes, producer and attempt links. Passing QA is checked for index presence. Authority-shaped findings preserve their original bytes. Ambient, traversal and cross-artifact references fail, and substituted findings cause original reads and inspection to fail. Both new regressions check that verified feedback remains available on refusal. |
| Original plan, baseline, diff, receipts and role | `test_backend_delivery_and_read_only_routing_matrix`, `test_changed_plan_and_attributed_but_inexact_diff_are_refused` | Positive inspection checks equality with the saved stage graph, prior writer record, baseline and HEAD, and verifies retained plan, diff and approval receipt bytes and indexed producer links. Wrong diff bytes trigger stale bindings. A stored role substitution fails plan admission. |
| S4-F1 · Approved ownership and immutable plan | `test_changed_ownership_cannot_expand_an_approved_route` | The retained architecture receipt contains the original declarations. An approved edit returns the original operations and a token. A table extends operations, source paths and test paths separately by editing only `runs.plan`. Each proposal is outside the original ownership before the edit. Each altered plan gives `changed_approved_ownership` with no request or token, identical feedback and readable original receipt and findings. Byte snapshots and adapter calls match across inspection. Restoring the plan restores the positive token. |
| S4-F2 · Agreement and applicability | `test_proposed_operations_must_agree_and_apply_to_the_failed_revision` | On a full-stack run, QA, Code and Security can agree on an edit, new file or authorized deletion. Edit/add and edit/delete conflicts fail. The table refuses adding an existing file or directory, editing or deleting a missing file, editing a directory, adding below a file and adding both a file and its child. Refusals have no request or token and preserve feedback and readable findings. Eligible cases return the Backend target, exact proposal and a token. Every case checks file bytes and adapter calls. |
| Allowance, holds and read-only inspection | `test_budget_and_project_hold_block_verified_feedback`, Backend/Frontend routing tests and both new regressions | Iteration cases check remaining allowance 2/1/0. A durable attempt in another run yields `project_effect_hold` and keeps verified feedback. Tests compare project file names and bytes through eligible and refused reads, including SQLite and Git files. |
| No remediation mutation or dispatch | `test_no_remediation_mutation_is_exposed`, `test_backend_delivery_and_read_only_routing_matrix` | Python authorization is absent. The CLI mutation command exits with usage error 2. Advance after inspection remains blocked and adapter calls stay fixed. |

## Verification

| Check | Result |
| --- | --- |
| Targeted regressions and Stage 1–4 suites | 148 passed, zero skips. Both new table-driven regressions passed. |
| Full offline suite | 283 passed, zero skips. The suite includes both planning scope matrices, the Stage 1–3 regressions and native local fake-provider qualification. |
| Strict OpenSpec | 5 passed, zero failed. Apply is ready with 8 of 18 tasks accepted. |
| Scoped diff and static checks | Tracked and new-file whitespace checks passed. All 15 Python files in the slice parsed, and the workflow JSON decoded. The file allowlist, task text and checkboxes, status links, approved Revision 4 artifacts and empty Git index were verified. The two pre-existing CRLF-only differences are outside the implementation slice. |

Commands ran in WSL2 with Python 3.12 and disposable fixtures under
`/dev/shm`.

```sh
TMPDIR=/dev/shm python3.12 -B -m unittest -v \
  harness.tests.test_remediation harness.tests.test_gate_provenance \
  harness.tests.test_reviewer harness.tests.test_approvals harness.tests.test_stage2 \
  harness.tests.test_stage1 harness.tests.test_retry harness.tests.test_effect_evidence
TMPDIR=/dev/shm python3.12 -B -m unittest discover
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
```

## Limits

Operator assessment is per actionable report. The tests check path and
operation intent against the failed tree and treat the findings text as
opaque data. This checkpoint ends at read-only input and route eligibility.
Verifying the actual writer delta, reserving outputs, spending the budget
and recording a child iteration belong to Stage 5. The allowance cases
for iterations 1 and 2 use verified iteration 0 feedback with a fixture
iteration number. The ownership probe changes the plan in a disposable
SQLite fixture to model mismatched evidence. Worker isolation is covered by
the existing offline suite. Production admission and live dispatch remain
closed. No real provider calls were made.

## Verified slice

The 16-file fingerprint covers all Stage 4 Python implementation and
tests and the SDLC workflow JSON over the accepted Stage 3 baseline
`fe3c1426a4f808f5e40fb1b7f9878720ce2f8095`. It includes both new Python
files. The documentation and tracking diffs are checked separately.

```text
07b2184132215864718b5629bc03b87d9f400ed385f452dada32581d4d5a159d
```

```sh
base=fe3c1426a4f808f5e40fb1b7f9878720ce2f8095
{
  git diff --name-only -z "$base" -- 'harness/*.py' harness/workflows/sdlc.json
  git ls-files --others --exclude-standard -z -- 'harness/*.py'
} | LC_ALL=C sort -zu | xargs -0 sha256sum | sha256sum
```
