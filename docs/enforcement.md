# Enforcement ledger

When an agent (or a person) gets something wrong here, fix it at the cheapest layer that
can hold it, in this order:

1. **Codebase**: an API or data structure that makes the bad shape impossible to write.
2. **Static analysis**: ruff, ty, oxlint, and the tests in `scripts/check.sh` turn CI red.
3. **Verification**: runtime checks in the harness, plus model checks (TLA+, bounded models).
4. **Prose**: `AGENTS.md`, skills, the README. Only for what code cannot hold.
5. **Human review**: the last line of defence. If you are relying on it, push the rule down a layer.

Each row names the check that holds the rule. `test_architecture.py` fails if a cited
check stops existing, so this table cannot claim an enforcement that was deleted.

## Allocation and cleanup safety

| Rule | Layer | Held by |
|---|---|---|
| Phases move only along `create_pending → allocated → cleanup_confirmed → result_committed` (or `create_pending → cleanup_confirmed`) | 1 | `domain.TRANSITIONS`; `Allocation.save` rejects `phase=`; `test_architecture.py::test_illegal_transitions_block` |
| No module except `allocation.py` writes a phase | 2 | `test_architecture.py::test_only_allocation_writes_phase` |
| Phase and cleanup names come from `domain`, never bare strings | 2 | `test_architecture.py::test_phase_and_cleanup_names_come_from_domain` |
| A proven-cleanup phase never reopens | 2 | `test_architecture.py::test_transition_table_is_total_and_ends_in_proven_cleanup` |
| Durable writes (`os.fsync`, `os.replace`) and the experiment lock (`fcntl`) live in `allocation.py` | 2 | ruff `TID251` banned-api, `pyproject.toml` |
| Intent is durable before create is dispatched | 3 | `test_allocation.py::test_intent_sync_order_and_failures_prevent_dispatch` |
| A crash at any lifecycle boundary converges without touching peer boxes | 3 | `test_allocation.py::test_kill_at_lifecycle_and_result_boundaries`, `test_allocation.py::test_recovery_interruption_converges_and_preserves_peers` |
| An unrecorded box blocks every later launch | 3 | `test_allocation_model.py::test_unrecorded_box_blocks_launch`, `test_allocation_model.py::test_model_detects_the_original_missing_journal_bug` |
| A saved cleanup warning blocks restarts until an exact receipt exists | 3 | TLA+ `models/cleanup-restart` via `models/check.sh` (the unguarded config must fail); `test_cleanup.py::test_saved_warnings_block_repeated_child_process_restarts` |
| A result row and its directory entry are synced before the attempt counts as saved | 3 | `test_allocation.py::test_result_row_is_synced_with_its_directory_before_return` |
| A cleanup result the harness doesn't expect counts as failed and blocks later launches | 3 | `test_cleanup.py::test_unexpected_cleanup_result_blocks_later_launches`, `test_providers.py::test_smoke_keeps_an_existing_box_but_trusts_no_unknown_cleanup_result` |
| One allocation that cannot be settled (no box found, lost receipt, saved warning) does not stop recovery from cleaning up the others | 3 | `test_allocation.py::test_one_blocked_allocation_does_not_stop_recovery_of_the_others`, `test_allocation.py::test_lost_receipt_or_saved_warning_does_not_stop_recovery_of_the_others` |
| Cleanup is claimed only for a box this attempt provably created | 3 | `test_providers.py::OwnershipTests` |
| Receipts bind to one exact allocation; mismatches cannot authorize cleanup | 3 | `test_allocation.py::test_shared_receipt_identity_mismatch_cannot_authorize_cleanup`, `test_cleanup.py::test_resolution_is_exact_and_uncertain_outcomes_stay_blocked` |
| An agent can drive `run` through a crash and its recovery without a cloud, and a fault that never fires fails the drive | 3 | `test_fakecloud.py::test_driver_passes_each_mode_and_fails_when_a_fault_never_fires` |
| Every check the offline driver makes fails on some tampered state | 3 | `test_fakecloud.py::test_driver_rejects_tampered_state` |
| Malformed journal or results block before any provider call | 3 | `test_allocation.py::test_malformed_state_blocks_before_any_provider_call` |

## Measurement honesty

| Rule | Layer | Held by |
|---|---|---|
| Every Python source and payload file is fingerprinted, except the fake provider in `fakecloud/` | 2 | `test_architecture.py::test_fingerprint_covers_every_source_module`, `test_architecture.py::test_fingerprint_covers_every_payload_file` |
| Measurement and report code cannot name the fake provider | 2 | `test_architecture.py::test_measurement_and_report_code_cannot_reach_the_fake` |
| Fake runs stay out of the repository (evidence goes only to the skill's `artifacts/`), `results/`, and any directory they did not create | 3 | `test_fakecloud.py::test_fake_runs_refuse_results_and_directories_they_did_not_create`, `test_fakecloud.py::test_evidence_in_the_repository_goes_only_to_artifacts`, `test_fakecloud.py::test_driver_refuses_unsafe_scratch_and_evidence_before_it_starts` |
| A report on a fake run says so in every table, CSV row, and plot | 3 | `report.model.FAKE`; `test_fakecloud.py::test_driver_rejects_tampered_state` |
| Measurement code never depends on report-only code | 2 | `test_architecture.py::test_fingerprints_follow_imports`, `test_architecture.py::test_cli_reaches_report_code_only_to_report` |
| Only measurement source changes the experiment fingerprint; a stray file or report edit does not | 3 | `test_benchpress.py::test_only_measurement_source_changes_the_fingerprint` |
| Images contain only the fingerprinted payload files (Modal, E2B, Namespace) | 3 | `test_providers.py::test_every_image_ships_exactly_the_payload_files` |
| A changed configuration or fingerprint blocks resume | 3 | `test_cleanup.py::test_changed_configuration_or_source_blocks_resume` |
| Three daily runs cover each scheduled attempt exactly once, ten blocks a day | 3 | `test_cleanup.py::test_three_daily_runs_cover_the_series_exactly_once`, `test_cleanup.py::test_a_missed_day_is_not_made_up_later` |
| Paired samples never truncate silently | 2 | ruff `B905`: every `zip` declares `strict=True` |
| Failures count as the deadline in wall latency | 3 | `test_benchpress.py::test_report_counts_failures_as_deadline`, `test_properties.py::test_censored_wall_counts_failures_as_deadline` |
| A fast wrong answer is a failure | 3 | `lifecycle.verify`; `test_benchpress.py::test_payload_validates_and_rejects_a_bad_checksum` |
| A warm median covers every warm command, and only verified ones have guest time | 3 | `test_benchpress.py::test_warm_compute_uses_verified_commands_only` |
| Billable time includes the warm commands and excludes metadata and cleanup | 3 | `test_benchpress.py::test_trial_runs_multiple_warm_commands` |
| Ratios are provider over Tesser | 3 | `test_properties.py::test_ratio_is_provider_over_tesser` |
| No headline ratio without 29 verified attempts and 29 pairs | 3 | `test_benchpress.py::test_ratio_threshold_requires_29_verified_and_pairs`, `test_properties.py::test_ratio_ready_matches_threshold` |
| E2B keys never reach error text | 3 | `test_properties.py::test_error_text_redacts_e2b_tokens`, `test_properties.py::test_error_text_redacts_env_api_key` |

## Layering

| Rule | Layer | Held by |
|---|---|---|
| `domain.py` and `constants.py` are pure data | 2 | `test_architecture.py::test_vocabulary_modules_are_pure` |
| Reports and stats run offline from saved rows | 2 | `test_architecture.py::test_report_and_stats_run_offline` |
| Provider SDKs (`modal`, `e2b`) are imported only in `providers.py` | 2 | ruff `TID251` banned-api |
| Payload JavaScript type-checks | 2 | `npm run check` (oxlint type-check) |

## The gate

| Rule | Layer | Held by |
|---|---|---|
| `uv.lock` is current without anyone's personal uv settings | 2 | first step of `scripts/check.sh` |
| The tip of each pushed ref passes the gate first (`--no-verify` skips this; CI does not) | 2 | `.githooks/pre-push`, activated by `scripts/check.sh` unless `core.hooksPath` is already set; `test_architecture.py::test_hook_and_ci_run_the_gate` |
| CI never skips the TLA+ models | 2 | `scripts/check.sh` fails when `CI` is set without `java` or `TLA2TOOLS` |

## Still prose (layer 4), and why

| Rule | Why code cannot hold it |
|---|---|
| Don't run verification against a live `results/` directory | The harness can't tell a scratch directory from one the operator cares about. |
| Cleanup receipts must reflect real provider evidence | The receipt is an operator attestation. Code checks its shape, not whether it's true. |
| README numbers must match the fixtures and say what they don't establish | Claims about a measurement are judgment calls. |
| Commit and push straight to `main`; no branches | Repository workflow preference. |
