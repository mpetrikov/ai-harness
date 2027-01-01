# Task 4.1 implementation

Task 4.1 is implemented on the accepted Stage 3 baseline
`fe3c1426a4f808f5e40fb1b7f9878720ce2f8095`. Independent review and owner
acceptance are pending. The change has 8 of 18 tasks accepted and
Stage 4 has 0 of 2 accepted.
[Task tracker](tasks.md#4-verified-feedback-and-read-only-eligibility)

## Implementation

- QA and controlled reviews share report schema 1. The report carries
  the version, run, iteration, stage, attempt, result and findings
  artifact IDs, integrated revision, Boolean `passed`, and disposition.
  The strict parser rejects duplicate keys, foreign identities,
  unsupported fields and types, and incompatible decisions. The
  paired findings must be a distinct nonempty UTF-8 original from the
  same attempt. `blocked` and `unrun` findings explain the blocker.
- QA publication checks both staged members before writing either
  original. Controlled reviews use the same pair validator before
  rendering their response to files. Completion and recovery verify the
  original files and the publication seal. Reload checks the captured QA
  bytes and the bound controlled-review response for successful production.
- Quality Gate resolves both members of every applicable pair from the
  current successful producers. The existing start and checkpoint
  bindings carry the inputs and producer links. The gate classifies the
  set only after verification of the full set. All passes yield a
  positive checkpoint. At least one actionable defect with every other
  pair valid and conclusive yields a negative checkpoint. Missing,
  malformed, stale, blocked or unrun evidence prevents either verdict.
- The existing negative checkpoint and lifecycle reducer close a
  verified negative as `FAILED` with failure kind `product`. On
  interruption, recovery revalidates inputs, originals and checkout
  and closes only the same attempt without activating any artifacts.
  The canonical SQLite store uses schema 7 because the report and
  saved Quality Gate input contracts changed. The existing locking,
  publications, effect journal and lifecycle reducer remain in use.

[Revision 4 AR-06](design.md#ar-06--one-proof-of-production-and-recovery) ·
[Revision 4 AR-08](design.md#ar-08--unambiguous-reports-and-complete-feedback) ·
[Current report set](specs/workflow-orchestration/spec.md#requirement-current-report-set-and-typed-product-verdict) ·
[Recovery](specs/workflow-orchestration/spec.md#requirement-recovery-without-replay)

## Contract Coverage Matrix

| Requirement | Test module and test | Checked result |
| --- | --- | --- |
| Shared versioned schema and exact identity in QA and controlled reviews | `test_approvals.test_full_sdlc_with_offline_original_handoffs`, `test_reviewer.test_all_reviewer_roles_publish_and_quality_uses_their_results_with_qa` | Prompts supply the shared schema and original inputs. The complete original pairs support a positive gate. |
| Strict Boolean, disposition, fields, version and candidate identity | `test_gate_provenance.test_mismatched_report_identity_is_rejected`, `test_reviewer.test_malformed_or_foreign_responses_publish_neither_file_for_each_role` | Invalid inputs fail before a pair activates. The cases vary the result and findings IDs, producer, run, attempt, iteration, revision, fields and types. |
| Duplicate decision keys in both orders at publication, recovery, and reload | `test_gate_provenance.test_qa_publication_rejects_duplicate_decisions_and_invalid_findings`, `test_gate_provenance.test_duplicate_qa_cannot_reload_or_recover_even_with_matching_seal`, `test_reviewer.test_malformed_or_foreign_responses_publish_neither_file_for_each_role` | Both orders are refused. The QA recovery and reload probes seed otherwise matching published bytes, capture and seal using the permissive fixture parser. |
| False requires a distinct, nonempty original findings binding | `test_gate_provenance.test_qa_publication_rejects_duplicate_decisions_and_invalid_findings`, `test_reviewer.test_malformed_or_foreign_responses_publish_neither_file_for_each_role`, `test_reviewer.test_partial_publication_blocks_completion_and_cannot_replay` | Missing, blank, aliased or partial output cannot activate a pair. |
| Negative QA plus malformed, missing, stale, blocked or unrun Security Review gives neither verdict | `test_gate_provenance.test_quality_declines_negative_qa_with_incomplete_or_invalid_last_pair` | Blocked and unrun pass publication as attributed reports and the gate fails without a product checkpoint. Gate probes refuse matching malformed bytes, a missing final findings binding, a stale input and a reused producer link without writing positive output or either checkpoint. |
| A complete set yields a typed decision and records all original producer links | `test_gate_provenance.test_distinct_reports_pass_for_one_commit_and_a_negative_report_fails_quality`, `test_reviewer.test_each_reviewer_can_report_failure_and_block_the_quality_gate`, `test_gate_provenance.test_recover_verified_negative_only_as_product_failure` | Passing evidence is emitted only for a complete pass. Valid defects can come from QA or any controlled reviewer. The negative checkpoint binds all four report pairs to distinct producers. |
| An interrupted verified negative closes only as product failure | `test_gate_provenance.test_recover_verified_negative_only_as_product_failure` | Recovery refuses stop, positive artifact claims and changed findings. With the originals restored, it closes the same attempt once as product failure. Release stays pending, there is no positive output, and no adapter runs. |
| Attributable completion remains mandatory for both acquisition paths | `test_stage2.test_valid_qa_identity_written_after_no_dispatch_crash_cannot_recover`, `test_reviewer.test_review_recovery_rejects_matching_seal_and_files_that_contradict_execution` | Loose valid QA files and review files that contradict a bound execution cannot recover as successful publication. |

## Verification

| Check | Result |
| --- | --- |
| Targeted Task 4.1 tests | 9 passed, zero skips. The targeted run exercises the identity, duplicate-key, complete-set and recovery probes in `test_gate_provenance` and the controlled-review probes in `test_reviewer`. |
| Full offline suite | 275 passed, zero skips. This includes the Stage 1–3 regression tests, planning scope matrices and local fake-provider qualification tests. |
| Strict OpenSpec | 5 passed, zero failed. Apply remains ready with 8 of 18 tasks accepted. |
| Scoped diff and static checks | 12 Python files parsed, workflow JSON decoded, tracked and new-report whitespace checks passed. The implementation and tracking file allowlist, local links, dependency statuses and approved Revision 4 artifacts were checked. The index is empty. The two pre-existing CRLF-only diffs are outside the implementation slice. |

The final full suite and strict validation used these commands in WSL.

```sh
TMPDIR=/dev/shm python3.12 -B -m unittest discover -v
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
```

## Limits

The report matrix exercises disposable components, an offline SDLC run
and an injected interruption between the gate checkpoint and outcome
writes. It verifies report identity, attribution and verdict invariants.
The findings content is treated as untrusted data. The tests use
in-process fixtures and the existing local fake-provider qualification
tests. Production admission and live dispatch remain closed. No real
provider calls were made. Task 4.2 and Stage 5 are unstarted.

## Verified slice

The fingerprint covers the 13 Harness implementation and test files,
including the SDLC workflow JSON. Project text and tracking files are
checked separately. The file names and file SHA-256 values are sorted
by project-relative path and hashed again.

```text
babc7e9f4b0523771b862ec34af1aabdcaeecf446384f03d12b2632cbae288e0
```

```sh
base=fe3c1426a4f808f5e40fb1b7f9878720ce2f8095
git diff --name-only -z "$base" -- 'harness/*.py' harness/workflows/sdlc.json |
  LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum
```

The independent reviewer can match the fingerprint and repeat the checks
above before recording a review verdict. Owner acceptance is tracked separately.
