# Task 3.1 implementation report

**Implemented, awaiting independent review.** The acceptance checkbox is open.
The accepted Stage 2 baseline is `964d5f4e878ff73b48aa4efec9438274ec9a3c4c`.

This report covers [Task 3.1](tasks.md#3-technical-retry-and-effect-clearance)
under [Revision 4, AR-04](design.md#ar-04--technical-retry-and-effect-clearance).
Related requirements are [verified effects and project holds](specs/workflow-orchestration/spec.md#requirement-verified-execution-effects-and-project-holds)
and [trusted checkpoint recovery](specs/workflow-orchestration/spec.md#requirement-recovery-without-replay).
Stage 2 offline acceptance is recorded in the [independent Block D follow-up](review-stage-2-block-d-followup.md).

## Implementation

- The canonical SQLite journal uses current schema 5. Version 1 phase intents
  and observations bind the run, stage, iteration, attempt and operation.
  Replay checks their shape, exact links, allowed order and verifier. The
  existing unsupported-version refusal preserves the previous store and its
  recovery files.
- OpenCode records preflight and prompt intent before invoking either command.
  A typed pre-call timeout or a transient system error during executable
  discovery can prove that invocation was skipped. A missing executable or
  invalid request remains terminal. An unresolved or unverified invocation
  leaves its effect domains unknown.
- An attributable restricted-worker return carries the worker profile and
  requires the exact result of the invocation after the launcher has verified
  containment and closure. The offline boundary settles worker processes and
  staged local effects and excludes external provider and Release effects for
  that invocation. A timeout after prompt launch or a failing prompt result without
  full verification retains a hold. Exit codes, diagnostics, operator flags,
  and arbitrary files grant no clearance.
- Worker completion binds the validated adapter result. An invalid adapter
  object leaves the intent open. Publication intent precedes any runner write.
  Malformed controlled-review output is typed before the first write. A
  failed or interrupted publication preserves partial bytes and has no
  positive checkpoint. The positive publication observation and seal commit
  in one transaction. Existing Stage 2 production, source, index, and original
  evidence checks still govern activation and recovery.
- The lifecycle saves the typed failure category separately from effect holds.
  A closed failure and any required hold commit together. The stage result,
  dispatch certainty, effect finality, and permission to repeat are separate.
  Task 3.2 owns authorization and claim. Task 3.3 owns resolution and
  append-only clearance for finished attempts. Both are planned.

## Regression evidence

| Case | Evidence and expected result |
| --- | --- |
| Transient and permanent pre-call failures | The unit suite injects typed system errors before the launcher. Both prove no invocation. Only the transient case records a technical failure. |
| Preflight and plugin effects | A CLI listing followed by a skipped prompt keeps its unknown preflight domains and hold. The native restricted fixture separately proves closure after preflight with the prompt budget exhausted. |
| Network error, late timeout and uncertain Release delivery | Prompt evidence and a Release replay probe require a hold for uncertain effects. A local exit or loose receipt cannot authorize another run. |
| Surviving descendants or invalid adapter object | The restricted worker probe leaves completion unresolved when it cannot verify containment. The invalid-object probe keeps the open intent and hold after an operator stop and reload. |
| Malformed review and partial publication | Reviewer tests distinguish a before-write rejection from partial local output. Bytes survive partial failure and activate no outputs. The recovery tests still check output bytes against the original reviewer response. |
| Record binding and accepted behavior | Replay rejects foreign operation IDs and false domain claims. The offline suite covers Stage 1 WAL admission, Stage 2 immutable evidence, controlled reviewers and sealed recovery. |

## Verification

| Check | Result |
| --- | --- |
| Targeted regression suite | 44 passed, 0 skips, 21.287 s |
| Full offline discovery | 239 passed, 0 skips, 449.669 s. Includes 9 native fake-provider cases. |
| Strict OpenSpec validation | 5 passed, 0 failed. Apply reports 5/18 accepted. |
| Scoped diff and static checks | Passed. Checked tracked and new files, parsed all 13 changed Python files, and verified tracking links. Approved artifacts and staged diff are empty. |

Run the offline checks on the [qualified WSL2 profile](worker-isolation-fake-provider-e2e.md#verification).
Use Python 3.12, the pinned Linux OpenCode 1.19.6 binary, and the documented
`unshare -Urn` wrapper on `PATH` for the standalone configuration check.
Use `TMPDIR=/dev/shm` for the suite. Native fixture model requests use private
loopback with synthetic credentials. Production admission and live dispatch
remain closed.

```sh
TMPDIR=/dev/shm python3.12 -B -m unittest discover -v
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
git diff --check -- . ':!.gitignore' ':!harness/workflows/sdlc.md'
git diff --ignore-cr-at-eol --exit-code -- .gitignore harness/workflows/sdlc.md
```

The Python working-tree fingerprint covers changed tracked and new
`harness/*.py` files, including subdirectories. It is the SHA-256 of sorted
file paths with their content SHA-256 values. The fingerprint at
implementation is
`5ee2dc57088759442f283e331da5d0b316f5bf7c9827f9c99767a059398ea5a9`.

```sh
{ git diff --name-only -- 'harness/*.py'; git ls-files --others --exclude-standard -- 'harness/*.py'; } |
  LC_ALL=C sort | xargs sha256sum | sha256sum
```

The existing CRLF-only edits in `.gitignore` and
`harness/workflows/sdlc.md` were preserved. The approved design, normative
specifications, and independent Stage 1 and 2 acceptance records were
preserved. The next operation is independent review of this implementation.
See the [session handoff](handoff.md#review-checkpoint-and-next-operation).
