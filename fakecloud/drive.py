"""Drive ``benchpress.py run`` offline, check the safety properties, and write the evidence.

Run it through ``.cursor/skills/verify-benchpress/helpers/drive-run.sh``.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from itertools import groupby
from pathlib import Path

from allocation import attempt_key
from domain import CLEANUP_PROVEN, SCENARIOS, Phase
from fakecloud import FAILURES, KILLS, PEER, FakeCloud
from fakecloud.__main__ import CONCURRENCY, WORKLOADS, claim, safe_path
from lifecycle import CHECKSUMS
from providers import ROOT
from report.model import FAKE

RECONCILE = "benchpress.py reconcile"
RESOLVE = "benchpress.py resolve-cleanup"
SPENT = "Burst output already has attempts"
TORN = "Invalid results"
# These strike while a restart recovers the box of an earlier killed run.
RECOVERY = ("recovery_before_delete", "recovery_after_delete", "wrong_owner")
# What a failure makes the run it strikes stop with. A wrong answer is recorded, not fatal.
STOPS = {
    "unconfirmed": RESOLVE,
    "wrong_result": None,
    "cleanup_failed": RESOLVE,
    "cleanup_unexpected": RESOLVE,
    "wrong_owner": RECONCILE,
}
ARTIFACTS = ROOT / ".cursor/skills/verify-benchpress/artifacts"
# A runner killed at or after one of these had already saved its measurement.
SAVED = KILLS[KILLS.index("result_partial") : KILLS.index("before_result_committed") + 1]


def expected_block(mode, fault):
    """What the last restart must stop with, or None when it must finish the experiment."""
    if fault in ("setup", "before_dispatch"):
        return RECONCILE  # an empty lookup never proves that nothing was created
    if fault == "result_partial":
        return TORN
    if mode == "resume":  # a persistent Modal create has no name to look up
        if fault == "create_response_gap":
            return RECONCILE
        if fault == "unconfirmed":
            return RESOLVE
    return SPENT if mode == "burst" else None


def expected_status(fault):
    """The cold status of the attempt the fault hit."""
    if fault in RECOVERY or (fault in KILLS and fault not in SAVED):
        return "interrupted"
    return {"unconfirmed": "timeout", "wrong_result": "failed"}.get(fault, "ok")


def schedule(mode):
    if mode == "burst":
        return {(block, "token", "modal", mode) for block in range(CONCURRENCY)}
    workloads = WORKLOADS if mode == "standard" else ("token",)
    return {(0, workload, "modal", mode) for workload in workloads}


def saved_rows(path):
    """Complete rows only; a torn last line is what TORN is about."""
    lines = path.read_text().splitlines(keepends=True) if path.exists() else []
    return [json.loads(line) for line in lines if line.endswith("\n")]


class Drive:
    def __init__(self, mode, fault, scratch, proof):
        self.mode, self.fault, self.proof = mode, fault, proof
        self.state = Path(tempfile.mkdtemp(prefix=f"{proof.name}-", dir=scratch)) / "state"
        self.out = claim(self.state) / "experiment"
        self.cloud = FakeCloud(self.state)
        self.peer = self.cloud.boxes()[PEER]
        self.runs = []
        self.problems = []

    def check(self, passed, problem):
        if not passed:
            self.problems.append(problem)

    def capture(self, argv, directory, name):
        result = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=180)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{name}command.txt").write_text(shlex.join(argv) + "\n")
        (directory / f"{name}stdout.txt").write_text(result.stdout)
        (directory / f"{name}stderr.txt").write_text(result.stderr)
        (directory / f"{name}exit_code.txt").write_text(f"{result.returncode}\n")
        return result

    def journal(self):
        paths = sorted((self.out / "allocations").glob("*.json"))
        return [json.loads(path.read_text()) for path in paths]

    def copy_results(self, directory):
        """The manifest goes with the rows, because it carries the FAKE- fingerprint."""
        for name in ("experiment.json", "attempts.jsonl"):
            if (self.out / name).exists():
                shutil.copyfile(self.out / name, directory / name)

    def run(self, fault):
        """One runner process, then a copy of the state it left behind."""
        argv = [sys.executable, "-m", "fakecloud", str(self.state), "--mode", self.mode]
        argv += ["--fault", fault] if fault else []
        directory = self.proof / f"run-{len(self.runs) + 1}"
        result = self.capture(argv, directory, "")
        if (self.out / "allocations").exists():
            shutil.copytree(self.out / "allocations", directory / "allocations")
        self.copy_results(directory)
        attempts = self.out / "attempts.jsonl"
        self.runs.append(
            {
                "fault": fault,
                "exit": result.returncode,
                "stderr": result.stderr.strip(),
                "attempts": attempts.read_bytes() if attempts.exists() else b"",
                "journal": self.journal(),
                "live": self.cloud.live(),
            }
        )

    def drive(self):
        first = [Phase.ALLOCATED.value] if self.fault in RECOVERY else []
        for fault in (*first, self.fault, None):
            self.run(fault)
        block = expected_block(self.mode, self.fault)
        self.check_exits(block)
        self.check_cloud(block)
        self.check_results(block)
        if block in (None, SPENT):
            self.check_report()

    def check_exits(self, block):
        fired = [event["point"] for event in self.cloud.events("fault")]
        armed = [run["fault"] for run in self.runs if run["fault"]]
        self.check(fired == armed, f"faults fired: {fired}, expected {armed}")
        *earlier, last = self.runs
        for run in earlier:
            if run["fault"] in KILLS:
                self.check(run["exit"] == -signal.SIGKILL, f"{run['fault']}: not killed")
            elif stop := STOPS.get(run["fault"]):
                stopped = run["exit"] == 1 and stop in run["stderr"]
                self.check(stopped, f"{run['fault']}: the run did not stop with {stop!r}")
            else:
                self.check(run["exit"] == 0, f"first run exited {run['exit']}")
        if block:
            stopped = last["exit"] == 1 and block in last["stderr"]
            self.check(stopped, f"restart must block with {block!r}, exited {last['exit']}")
        else:
            self.check(last["exit"] == 0, f"restart must finish, exited {last['exit']}")

    def check_cloud(self, block):
        events = self.cloud.events()
        touched = any(PEER in (event.get("name"), event.get("id")) for event in events)
        self.check(not touched and self.cloud.boxes()[PEER] == self.peer, "the peer was touched")
        creates = self.cloud.events("create")
        ours = {event["name"]: event["run"] for event in creates}
        for event in creates:
            self.check(
                event["intent"] == Phase.CREATE_PENDING, f"{event['id']}: create before intent"
            )
            # Only a burst overlaps boxes, and only with its own.
            overlap = [box for box in event["previous_live"] if ours.get(box) != event["run"]]
            alone = self.mode == "burst" or not event["previous_live"]
            self.check(alone and not overlap, f"{event['id']}: created while another box ran")
        disowned = [e["name"] for e in self.cloud.events("fault") if e["point"] == "wrong_owner"]
        for run in self.runs:
            if run["fault"] == "wrong_owner":
                # Recovery must leave that box alone and still clean up every other one.
                self.check(run["live"] == disowned, f"ran on: {run['live']}, not {disowned}")
        if block:
            last = self.cloud.events("run")[-1]["run"]
            self.check(last not in ours.values(), "a blocked restart created a box")
        phases = {entry["name"]: entry["phase"] for entry in self.runs[-1]["journal"]}
        live = self.cloud.live()
        for name in live:
            self.check(name in phases, f"{name} is running but not in the journal")
            self.check(phases.get(name) not in CLEANUP_PROVEN, f"{name} is running but 'cleaned'")
        if block in (None, SPENT):
            self.check(not live, f"boxes left running: {live}")

    def check_results(self, block):
        *_, before, after = [run["attempts"] for run in self.runs]
        self.check(after.startswith(before), "the restart rewrote saved results")
        rows = saved_rows(self.out / "attempts.jsonl")
        entries = {entry["allocation_id"]: entry for entry in self.runs[-1]["journal"]}
        keys = [attempt_key(row) for row in rows]
        self.check(len(keys) == len(set(keys)), "an attempt was recorded twice")
        self.check(set(keys) <= schedule(self.mode), "an unscheduled attempt was recorded")
        for row in rows:
            entry = entries.get(row["allocation_id"], {})
            self.check(entry.get("result") == row, f"{row['name']}: result differs from journal")
            if row["cold"]["status"] == "ok":
                self.check_verified(row)
        if block not in (None, SPENT):
            return
        self.check(set(keys) == schedule(self.mode), f"recorded only {sorted(keys)}")
        self.check(len(entries) == len(rows), "allocations and results do not match up")
        for entry in entries.values():
            self.check(
                entry["phase"] == Phase.RESULT_COMMITTED, f"{entry['name']}: {entry['phase']}"
            )
        statuses = sorted(row["cold"]["status"] for row in rows)
        hit = expected_status(self.fault)
        if self.mode == "burst" and self.runs[0]["fault"] in KILLS:
            # The kill also interrupts whatever the other workers were doing.
            good = hit in statuses and set(statuses) <= {"ok", "interrupted"}
        else:
            good = statuses == sorted([hit] + ["ok"] * (len(rows) - 1))
        self.check(good, f"cold statuses {statuses}, with {hit} for the faulted attempt")

    def check_verified(self, row):
        """Successful rows must carry real payload output, not just a status."""
        samples = [row["cold"]]
        if self.mode != "burst":
            samples += row["warm"].get("runs", [row["warm"]])
            self.check(row["warm"]["status"] == "ok", f"{row['name']}: warm commands failed")
        for sample in samples:
            guest = sample.get("guest", {})
            good = guest.get("workload") == row["workload"]
            good &= guest.get("checksum") == CHECKSUMS.get(row["workload"])
            self.check(good, f"{row['name']}: unverified result")
        if self.mode == "standard":
            self.check(row.get("machine", {}).get("node"), f"{row['name']}: no machine data")

    def check_report(self):
        """The plain CLI, not the fake entry point, must label what it renders."""
        argv = [sys.executable, "benchpress.py", "report", str(self.out)]
        result = self.capture(argv, self.proof, "report.")
        self.check(result.returncode == 0, f"report exited {result.returncode}")
        if result.returncode:
            return
        for name in ("report.md", "report.json", "report.csv"):
            shutil.copyfile(self.out / name, self.proof / name)
        markdown = (self.proof / "report.md").read_text()
        model = json.loads((self.proof / "report.json").read_text())
        csv = (self.proof / "report.csv").read_text().splitlines()[1:]
        providers = [row["provider"] for row in model["rows"]] + csv
        self.check("OFFLINE FAKE PROVIDER" in markdown, "report.md does not say it is fake")
        bare = re.search(rf"(?<!{FAKE})\bmodal\b", markdown)
        self.check(not bare, "report.md names a real provider")
        self.check(model["fake"] and model["pilot"], "report.json does not say it is fake")
        labelled = providers and all(name.startswith(FAKE) for name in providers)
        self.check(labelled, "a report row names a real provider")
        plots = "".join(path.read_text() for path in (self.out / "plots").glob("*.svg"))
        self.check(FAKE in plots and ">modal<" not in plots, "a plot names a real provider")

    def timeline(self):
        """What happened, in order, with repeated commands folded together."""
        keys = {entry["name"]: entry["attempt_key"] for entry in self.runs[-1]["journal"]}

        def box(event):
            name = event.get("name") or event["id"].removeprefix(self.cloud.box_id(""))
            key = keys.get(name, {"block": "?", "workload": "?"})
            return f"{name.removeprefix('benchpress-')[:8]} ({key['workload']} {key['block']})"

        def describe(event):
            match event["op"]:
                case "run":
                    shown = [arg for arg in event["argv"] if arg not in ("--config", "--out")]
                    return "runner   " + shlex.join(arg for arg in shown if "/" not in arg)
                case "fault":
                    died = event["point"] in KILLS
                    return f"FAULT    {event['point']}{': SIGKILL' if died else ''}"
                case "journal":
                    return f"journal  {box(event)} -> {event['to']}"
                case "lookup":
                    return f"recover  look up {box(event)} by {event['by']}"
                case "exec":
                    return f"exec     {box(event)} {event['script']}"
                case op:
                    return f"{op:8} {box(event)}"

        lines = [f"{self.mode} run, fault: {self.fault or 'none'}", ""]
        pids = [event["run"] for event in self.cloud.events("run")]
        for pid, run in zip(pids, self.runs, strict=True):
            events = [event for event in self.cloud.events() if event["run"] == pid]
            lines.append(f"run {pids.index(pid) + 1}, fault: {run['fault'] or 'none'}")
            for text, group in groupby(events, describe):
                same = list(group)
                count = f" x{len(same)}" if len(same) > 1 else ""
                lines.append(f"  +{same[0]['at'] - events[0]['at']:6.2f}s  {text}{count}")
            lines.append(f"  exit {run['exit']}")
            lines += [f"    {line}" for line in run["stderr"].splitlines()]
            phases = [f"{box(entry)} {entry['phase']}" for entry in run["journal"]]
            lines += [f"  journal after: {', '.join(phases) or 'empty'}", ""]
        lines.append(f"boxes still running: {', '.join(self.cloud.live()) or 'none'} (peer aside)")
        lines += [f"FAILED: {problem}" for problem in self.problems]
        return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(prog="drive-run.sh", allow_abbrev=False)
    parser.add_argument("--mode", choices=SCENARIOS, default="standard")
    parser.add_argument("--fault", choices=(*KILLS, *FAILURES))
    args = parser.parse_args()
    name = f"{args.mode}-{args.fault or 'none'}"
    scratch, evidence = map(
        os.environ.get, ("BENCHPRESS_VERIFY_SCRATCH", "BENCHPRESS_VERIFY_EVIDENCE")
    )
    if not scratch or not evidence:
        parser.error("set BENCHPRESS_VERIFY_SCRATCH and _EVIDENCE (run helpers/launch.sh)")
    try:
        scratch = safe_path(Path(scratch))
        proof = safe_path(Path(evidence) / "run-offline" / name, allow=ARTIFACTS)
    except ValueError as error:
        parser.error(str(error))
    shutil.rmtree(proof, ignore_errors=True)
    drive = Drive(args.mode, args.fault, scratch, proof)
    drive.drive()
    shutil.copyfile(drive.cloud.log, proof / "events.jsonl")
    drive.copy_results(proof)
    timeline = drive.timeline()
    (proof / "timeline.txt").write_text(timeline)
    print(timeline)
    block = expected_block(args.mode, args.fault)
    verdict = "FAIL" if drive.problems else "PASS"
    print(f"drive-run: {verdict} {name}: {f'blocked, {block!r}' if block else 'finished'}")
    print(f"drive-run: evidence={proof}")
    return 1 if drive.problems else 0


if __name__ == "__main__":
    sys.exit(main())
