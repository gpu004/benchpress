# Agents

Commit and push straight to `main`. Don't create branches.

Before every commit, run `scripts/check.sh`, the gate CI runs. Without Java it skips the
TLA+ models; CI never does. It also activates a pre-push hook that gates what you push.
`scripts/check.sh --fast` runs the static checks and architecture rules in a few seconds.

## Fixing a mistake

When you correct a mistake, yours or anyone's, remove it at the cheapest layer that can
hold it. Don't add a sentence here if code can do the job.

1. **Codebase.** Change the API or data structure so the bad shape can't be written.
   Names come from `domain.py` enums. Allocation phases change only through
   `Allocation.allocated()`, `cleaned()`, and `committed()`.
2. **Static analysis.** Add a ruff rule, a type, or an AST rule in `test_architecture.py`
   so the mistake turns CI red.
3. **Verification.** Add a runtime check in the harness, a regression test, or extend the
   TLA+ / bounded models in `models/` and `test_allocation_model.py`.
4. **Prose.** Only if none of the above can hold it. Add it here and to the "Still prose"
   table in `docs/enforcement.md` with the reason.
5. **Human review** is the last line of defence, not a plan.

Every rule that matters is listed in [`docs/enforcement.md`](docs/enforcement.md) with the
check that holds it. When you add or remove a check, update that table.

## Rules code can't hold

- Never run verification against a live `results/` directory. Use a scratch directory
  (see `.cursor/skills/verify-benchpress`).
- Never write a cleanup receipt (`resolve-cleanup`, `reconcile`) without real provider
  evidence for that exact allocation. Never delete journal records or switch results
  directories to get past a block.
- Keep README claims tied to the fixtures, and say what a run does not establish.
- Never put credentials in TOML files, fixtures, or commits.
