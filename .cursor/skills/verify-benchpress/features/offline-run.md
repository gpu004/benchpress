# Offline run

An offline run drives the real `benchpress.py run`, then `report`, against a fake Modal kept in local files. It can kill the runner at a chosen point, restart it with the same command, and check that it either recovers or blocks with the right message. The real payload runs on this machine, so results pass the same checksum checks.

## Sub-features

- `offline-run-standard`, `offline-run-burst`, `offline-run-resume` pick the `--mode`.
- `offline-run-fault` adds `--fault POINT`. `drive-run.sh --help` lists the points. A point the run never reaches fails the drive.
- `offline-run-label` marks the output as fake: `FAKE-modal` in every report row and plot, and a banner in `report.md`.

## How to get to it (user POV)

- Users run `benchpress.py run` against real providers; see [Pilot run](./pilot-run.md). There is no flag for the fake. Only `python -m fakecloud`, which the helper calls, installs it.

## Driving it with verify-benchpress

Preconditions:

- `doctor: READY`, and Node.js on `PATH`.
- `$BENCHPRESS_VERIFY_SCRATCH` and `$BENCHPRESS_VERIFY_EVIDENCE` are set from `launch.sh`.

- **Drive each mode.** Run `.cursor/skills/verify-benchpress/helpers/drive-run.sh --mode standard`, then `burst` and `resume`. Each prints a timeline and `drive-run: PASS`.
- **Drive a crash.** Run `.cursor/skills/verify-benchpress/helpers/drive-run.sh --mode standard --fault create_response_gap`. The first run exits `-9`, the restart finds and deletes the box, and the experiment finishes.
- **Drive a block.** Run `.cursor/skills/verify-benchpress/helpers/drive-run.sh --mode standard --fault before_dispatch`. The restart refuses to create anything and names `benchpress.py reconcile`.
- **Proof.** Keep `$BENCHPRESS_VERIFY_EVIDENCE/run-offline/<mode>-<fault>/`. `run-1/`, `run-2/`, and `run-3/` when the fault strikes during recovery, hold each run's command, output, exit code, journals, and `attempts.jsonl`. Beside them are `events.jsonl`, `timeline.txt`, `experiment.json`, `attempts.jsonl`, and the report when the experiment finished.

## Gotchas

- This proves nothing about the Modal, E2B, Tesser, or Namespace SDKs and CLIs, provider timing, or late creates. Its times describe your machine. Use the cloud features for those.
- A burst directory is never reused, so a finished burst restart still exits `1` with `Burst output already has attempts`.
- A resumed Modal box has no name to look up, so losing its create response blocks the restart, where a standard run recovers.
- The payload uses the local Node.js and records its version, which may not be the pinned one.
- Scratch must be outside the repository, and evidence inside it only under the skill's `artifacts/`. The driver refuses `results/` and any directory it did not create.
