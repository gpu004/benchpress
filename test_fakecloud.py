"""Keep the offline `run` driver working, and keep it away from real results."""

import ast
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fakecloud import PEER, FakeCloud
from fakecloud import __main__ as entry
from fakecloud import drive as drive_module
from fakecloud.drive import ARTIFACTS, Drive

ROOT = Path(__file__).resolve().parent
DRIVER = ROOT / ".cursor/skills/verify-benchpress/helpers/drive-run.sh"


class DriverTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def test_driver_passes_each_mode_and_fails_when_a_fault_never_fires(self):
        """Whole drives through the real script, side by side to keep the gate quick."""
        cases = {
            "--mode standard": 0,
            "--mode standard --fault create_response_gap": 0,
            "--mode burst --fault allocated": 0,
            "--mode burst --fault wrong_owner": 0,
            "--mode resume --fault asleep": 0,
            "--mode standard --fault asleep": 1,  # only a resume run sleeps
            "--mode standard --fault no_such_fault": 2,
        }
        scratch = self.root / "scratch"
        scratch.mkdir()
        env = os.environ | {
            "BENCHPRESS_VERIFY_ROOT": str(ROOT),
            "BENCHPRESS_VERIFY_SCRATCH": str(scratch),
            "BENCHPRESS_VERIFY_EVIDENCE": str(self.root / "evidence"),
        }
        drives = {
            case: subprocess.Popen(
                [DRIVER, *case.split()],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            for case in cases
        }
        outputs = {case: drive.communicate(timeout=120)[0] for case, drive in drives.items()}
        for case, expected in cases.items():
            with self.subTest(case=case):
                self.assertEqual(drives[case].returncode, expected, outputs[case])
        self.assertIn("faults fired: []", outputs["--mode standard --fault asleep"])

    def test_help_needs_no_launch(self):
        env = {key: value for key, value in os.environ.items() if "BENCHPRESS" not in key}
        shown = subprocess.run([DRIVER, "--help"], env=env, capture_output=True, text=True)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("create_response_gap", shown.stdout)
        unset = subprocess.run([DRIVER], env=env, capture_output=True, text=True)
        self.assertEqual(unset.returncode, 2)
        self.assertIn("launch.sh", unset.stderr)

    def test_driver_rejects_tampered_state(self):
        """Check the driver's own checks: one real drive, then its verdict on altered copies
        of what that drive left behind. Every check must be tripped, by name, by some case."""
        drive = Drive("resume", None, self.root, self.root / "proof")
        drive.drive()
        self.assertEqual(drive.problems, [])
        self.assertIn("1/1 verified wake/resume", (drive.proof / "report.md").read_text())
        attempts, manifest = drive.out / "attempts.jsonl", drive.out / "experiment.json"
        (row,) = map(json.loads, attempts.read_text().splitlines())
        (create,) = drive.cloud.events("create")
        box = row["name"]

        def save_row(**changes):
            attempts.write_text(json.dumps(row | changes) + "\n")

        def log_create(**changes):
            with drive.cloud.log.open("a") as log:
                log.write(json.dumps(create | changes) + "\n")

        def revive_box():
            drive.cloud.save_box(box, live=True, named=False)

        def expect(fault):
            drive.fault = fault

        def first_run(**changes):
            drive.runs[0] |= changes

        def restart(**changes):
            drive.runs[-1] |= changes

        def lose_journal():
            revive_box()
            restart(journal=[])

        def create_while_blocked():
            expect("before_dispatch")
            log_create(run=drive.cloud.events("run")[-1]["run"])

        def lose_machine_data():
            drive.mode = "standard"

        guest = row["cold"]["guest"] | {"workload": "one"}
        uncommitted = [entry | {"phase": "allocated"} for entry in drive.journal()]
        cases = (
            (lambda: first_run(fault="workload"), ["faults fired: []", "workload: not killed"]),
            (lambda: first_run(fault="cleanup_failed"), ["the run did not stop with"]),
            (lambda: first_run(exit=1), ["first run exited 1"]),
            (lambda: expect("before_dispatch"), ["restart must block with"]),
            (lambda: restart(exit=1), ["restart must finish, exited 1"]),
            (lambda: drive.cloud.delete(PEER), ["the peer was touched"]),
            (lambda: log_create(intent=None), ["create before intent"]),
            (lambda: log_create(previous_live=["other"]), ["created while another box ran"]),
            (lambda: first_run(fault="wrong_owner", live=[box]), ["ran on: "]),
            (create_while_blocked, ["a blocked restart created a box"]),
            (lose_journal, ["is running but not in the journal"]),
            (revive_box, ["is running but 'cleaned'", "boxes left running"]),
            (lambda: restart(attempts=b""), ["the restart rewrote saved results"]),
            (lambda: attempts.write_text(attempts.read_text() * 2), ["recorded twice"]),
            (lambda: save_row(block=9), ["an unscheduled attempt", "recorded only [(9"]),
            (lambda: save_row(cleanup="failed"), ["result differs from journal"]),
            (lambda: attempts.write_text(""), ["allocations and results do not match up"]),
            (lambda: restart(journal=uncommitted), [f"{box}: allocated"]),
            (lambda: save_row(cold=row["cold"] | {"status": "failed"}), ["cold statuses"]),
            (lambda: save_row(warm=row["warm"] | {"status": "failed"}), ["warm commands failed"]),
            (lambda: save_row(cold=row["cold"] | {"guest": guest}), ["unverified result"]),
            (lose_machine_data, ["no machine data"]),
            (lambda: manifest.write_text("{"), ["report exited 1"]),
            (
                lambda: manifest.write_text(manifest.read_text().replace("FAKE-", "")),
                [
                    "report.md does not say it is fake",
                    "report.md names a real provider",
                    "report.json does not say it is fake",
                    "a report row names a real provider",
                    "a plot names a real provider",
                ],
            ),
        )
        saved = {path: path.read_bytes() for path in (drive.cloud.log, attempts, manifest)}
        saved |= {path: path.read_bytes() for path in drive.cloud.boxes_path.iterdir()}
        runs = drive.runs
        check, tripped = Drive.check, set()
        for tamper, expected in cases:
            found = {}

            def spy(self, passed, problem, found=found):
                if not passed:
                    found[problem] = sys._getframe(1).f_lineno
                check(self, passed, problem)

            drive.mode, drive.fault, drive.problems = "resume", None, []
            drive.runs = [dict(run) for run in runs]
            with self.subTest(expected=expected), patch.object(Drive, "run"):
                tamper()
                with patch.object(Drive, "check", spy):
                    drive.drive()
                for part in expected:
                    lines = [line for problem, line in found.items() if part in problem]
                    self.assertTrue(lines, f"{part!r} not in {drive.problems}")
                    tripped.update(lines)
            for path, content in saved.items():
                path.write_bytes(content)
        source = Path(drive_module.__file__).read_text()
        checks = {
            node.lineno
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "self.check"
        }
        self.assertEqual(checks - tripped, set(), "drive.py checks on these lines have no case")

    def test_fake_runs_refuse_results_and_directories_they_did_not_create(self):
        repository, elsewhere = self.root / "repository", self.root / "elsewhere"
        repository.mkdir()
        elsewhere.mkdir()
        targets = ["repository/new", "repository/results/new", "elsewhere/new", "real", "linked"]
        if (self.root / "REPOSITORY").exists():  # macOS ignores case
            targets += ["REPOSITORY/new", "Elsewhere/new", "repository/RESULTS/new"]
        if (firmlink := Path(f"/System/Volumes/Data{self.root}")).exists():
            targets += [f"{firmlink}/repository/new", f"{firmlink}/elsewhere/new"]
        (repository / "results").symlink_to(elsewhere)
        FakeCloud(self.root / "linked")
        (self.root / "linked/experiment").symlink_to(elsewhere)
        (self.root / "real").mkdir()
        (self.root / "real/attempts.jsonl").write_text("{}\n")
        before = sorted(self.root.rglob("*"))
        with patch.object(entry, "ROOT", repository):
            for target in targets:
                with self.subTest(target=target), self.assertRaisesRegex(ValueError, "refusing"):
                    entry.claim(self.root / target)
        self.assertEqual(sorted(self.root.rglob("*")), before)

    def test_evidence_in_the_repository_goes_only_to_artifacts(self):
        inside = ARTIFACTS / "run/run-offline"
        self.assertEqual(entry.safe_path(inside, allow=ARTIFACTS), inside)
        for path in (inside, ROOT / "fixtures/run-offline", ROOT / "results/run-offline"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "refusing"):
                allow = None if path == inside else ARTIFACTS
                entry.safe_path(path, allow=allow)

    def test_driver_refuses_unsafe_scratch_and_evidence_before_it_starts(self):
        repository, outside = self.root / "repository", self.root / "outside"
        repository.mkdir()
        outside.mkdir()
        for scratch, evidence in (
            (outside, repository / "fixtures"),
            (outside, repository / "results"),
            (repository / "artifacts", outside),
        ):
            env = {"BENCHPRESS_VERIFY_SCRATCH": str(scratch)}
            env |= {"BENCHPRESS_VERIFY_EVIDENCE": str(evidence)}
            with (
                self.subTest(scratch=scratch.name, evidence=evidence.name),
                patch.dict(os.environ, env),
                patch.object(sys, "argv", ["drive-run.sh"]),
                patch.object(entry, "ROOT", repository),
                patch.object(drive_module, "ROOT", repository),
                patch.object(drive_module, "ARTIFACTS", repository / "artifacts"),
                patch.object(drive_module, "Drive", side_effect=AssertionError("it started")),
                patch("sys.stderr", io.StringIO()) as stderr,
                self.assertRaises(SystemExit) as stopped,
            ):
                drive_module.main()
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("refusing", stderr.getvalue())

    def test_a_relative_root_works_and_a_half_built_one_is_never_accepted(self):
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.root)
        with patch.object(entry, "stage_payload", lambda path: path.mkdir(parents=True)):
            self.assertEqual(entry.claim(Path("relative")), self.root / "relative")
            self.assertEqual(entry.claim(Path("relative")), self.root / "relative")

        def fail(path):
            path.mkdir(parents=True)
            raise RuntimeError("no Node.js")

        with patch.object(entry, "stage_payload", fail), self.assertRaises(RuntimeError):
            entry.claim(self.root / "half")
        with self.assertRaisesRegex(ValueError, "refusing"):
            entry.claim(self.root / "half")


if __name__ == "__main__":
    unittest.main()
