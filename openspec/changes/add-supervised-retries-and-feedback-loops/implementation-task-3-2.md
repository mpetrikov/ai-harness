# Task 3.2 implementation report

**Implemented, awaiting independent review.** The acceptance checkbox is open.
Task 3.1 is implemented and awaiting its own independent review.

This report covers [Task 3.2](tasks.md#3-technical-retry-and-effect-clearance)
under Revision 4 [AR-02](design.md#ar-02--derive-state-from-ordered-records)
and [AR-04](design.md#ar-04--technical-retry-and-effect-clearance). The
normative requirements cover [atomic authorization](specs/workflow-orchestration/spec.md#requirement-atomic-supervised-authorizations),
[technical retry](specs/workflow-orchestration/spec.md#requirement-supervised-technical-retry),
and [effect holds](specs/workflow-orchestration/spec.md#requirement-verified-execution-effects-and-project-holds).
The [Task 3.1 report](implementation-task-3-1.md) describes the typed
observations this task uses. The accepted Stage 2 baseline is
`964d5f4e878ff73b48aa4efec9438274ec9a3c4c`.

## Implementation

- `RunStore.inspect_retry` checks a recovered private SQLite copy under
  the canonical project lock. It reports the stage, iteration,
  predecessor, remaining allowances, held attempts, and refusal reason.
  An eligible result supplies a token bound to the action, saved history
  position and verified predecessor evidence. The inspection leaves the
  original database and sidecars untouched.
- `RunStore.authorize_retry` looks up the operator's request key in the
  selected run before comparing the token. Exact replay returns the
  original receipt after progress or a hold. The stored intent binds the
  same-stage target, predecessor, token and instructions. Instructions
  are retained for audit and the successor gets the original bound inputs.
  A new request checks current eligibility under the lock and commits one
  journal record. The reducer derives both the reserved slot and the
  allowance spend from that record. Authorization starts no work. A
  mutating check preserves the existing durable invalidation behavior
  when prerequisite gate or approval evidence has drifted.
- The next explicit advance checks project holds, effect safety, saved
  allowances, transitive prerequisites, original inputs, producer links
  and checkout before recording the successor start. The start claims
  the authorization in the same transaction. It uses a fresh attempt ID
  and fresh destinations. The predecessor's outcome and evidence stay
  in history. Retry continues through the existing advance, worker
  admission and publication checks.
- The safety check requires attributable terminal evidence and separate
  proof of safe repetition. Eligible version 1 cases include a verified
  pre-call transient failure or timeout, a closed restricted preflight
  with the prompt excluded, and a verified controlled-review rejection
  before publication writes. External Release actions and partial
  canonical import require stronger proof than effect finality. The
  current evidence contract keeps them ineligible. A project hold blocks
  dispatch independently of the retry budget.

The journal keeps schema 5 and the Task 3.1 version 1 phase records.
Finished-attempt resolution and append-only clearance are tracked in
Task 3.3. CLI wiring is tracked in Stage 6. Production admission and
live dispatch remain closed.

## Regression evidence

| Case | Evidence |
| --- | --- |
| Read-only eligibility and exact replay | Compare original file names and bytes before and after inspection, including a committed WAL without SHM. Verify duplicate receipts after progress and after a successor is held. Changed request intent is refused. |
| One reservation and one claim | Race callers under the canonical project lock. Check the original outcome, the fresh attempt ID and the saved claim sequence. Reject corrupted, missing and foreign claim sequences on reload. A pre-start invalid timeout leaves the reservation available. |
| Limits and stale evidence | Spend the saved cap of one retry per stage and eight per run. Refuse both exhausted routes, changed input bytes, wrong token and a clean but changed checkout at claim. Verify that an approval invalidated by authorization stays stale after its bytes are restored. Assert no extra start or dispatch. |
| Authorization crash recovery | Terminate a disposable process before commit and after commit but before the caller receives the receipt. Recover the prior eligible state in the first case and the original receipt and single spend in the second case. |
| Safety independent of reconciliation | Preserve an actual cross-run hold and refuse permanent failures. Use synthetic, already-settled observations to exercise the safety decision and claim with no hold present. A completed external Release action and terminal partial publication without exact restoration remain ineligible. These fixtures grant no reconciliation authority. |
| Qualified preflight | Extend the native offline fixture that expires after restricted preflight. Authorize and claim a successor while the fixture still records zero prompt calls. Reload the successor as an unresolved start. |

## Verification

| Check | Result |
| --- | --- |
| Targeted regression suite | 40 passed, 0 skips, 8.158 s. |
| Full offline discovery | 248 passed, 0 skips, 389.827 s. Includes 9 native fake-provider cases. |
| Strict OpenSpec validation | 5 passed, 0 failed. Apply reports 5 of 18 accepted. |
| Scoped diff and static checks | Passed. Tracked diff and new-file whitespace, changed Python syntax, and local tracking links verified. The staged diff is empty. |

Use Python 3.12 on the [qualified WSL2 profile](worker-isolation-fake-provider-e2e.md#verification).
Put the pinned Linux OpenCode 1.19.6 executable behind the documented
`unshare -Urn` wrapper on `PATH` for standalone reviewer verification.
Use `TMPDIR=/dev/shm`. Native provider fixtures use private loopback and
synthetic credentials.

```sh
TMPDIR=/dev/shm python3.12 -B -m unittest -v \
  harness.tests.test_retry harness.tests.test_stage1 harness.tests.test_effect_evidence \
  harness.tests.test_fake_provider_e2e.FakeProviderE2ETest.test_restricted_preflight_finality_survives_budget_expiry_before_prompt
TMPDIR=/dev/shm python3.12 -B -m unittest discover -v
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
git diff --check -- . ':!.gitignore' ':!harness/workflows/sdlc.md'
git diff --ignore-cr-at-eol --exit-code -- .gitignore harness/workflows/sdlc.md
```

The complete Stage 3 Python working tree over the Stage 2 baseline has
fingerprint `e70f2c407158cab28433169487e35d9c292a3d526f068ef14ee1c5219612eccc`.
The fingerprint covers sorted Git paths and SHA-256 values for changed
tracked and new Python files under `harness/`.

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } |
  LC_ALL=C sort | xargs sha256sum | sha256sum
```

Existing CRLF-only changes in `.gitignore` and `harness/workflows/sdlc.md`
are preserved. The approved design, normative specifications and Stage 1
and 2 acceptance records are preserved. See the
[session handoff](handoff.md#review-checkpoint-and-next-operation) for
the independent review checkpoint.
