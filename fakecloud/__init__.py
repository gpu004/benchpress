"""A fake Modal kept in local files, so the real harness can run without a cloud.

Development tooling, used by the tests and ``drive-run.sh``. Measurement and report code may
not name this package (test_architecture.py). Boxes live beside the experiment directory, not
in it, so they outlive a killed runner the way remote boxes do.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import lifecycle
import scenarios
from allocation import Allocation, durable_json
from domain import Cleanup, Phase
from providers import PAYLOAD, command
from report.model import FAKE

PEER = "peer"
# Points where the runner gets SIGKILL, in the order a run reaches them.
KILLS = (
    "setup",
    "before_dispatch",
    "create_response_gap",
    Phase.ALLOCATED.value,
    "readiness",
    "workload",
    "asleep",
    "cleanup_before_delete",
    "cleanup_after_delete",
    Phase.CLEANUP_CONFIRMED.value,
    "result_partial",
    "result_write",
    "result_flush",
    "result_fsync",
    "before_result_committed",
    "recovery_before_delete",
    "recovery_after_delete",
)
# Points where the provider misbehaves and the runner lives.
FAILURES = (
    "unconfirmed",
    "wrong_result",
    "cleanup_failed",
    "cleanup_unexpected",
    "wrong_owner",
)


def stage_payload(directory):
    """Lay out the payload as prepare.sh does, using the local node and without npm."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("fixture.mjs", "run.mjs", "machine.mjs", "cores-worker.mjs"):
        shutil.copyfile(PAYLOAD / name, directory / name)
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("Install Node.js first")
    (directory / "node").symlink_to(Path(node).resolve())
    command([str(directory / "node"), "fixture.mjs"], cwd=directory)
    shutil.copytree(PAYLOAD / "install-package", directory / "package")
    subprocess.run(["tar", "-czf", "install-package.tgz", "package"], cwd=directory, check=True)


class FakeCloud:
    """Boxes and an event log under ``root/cloud``. One fault fires once per process."""

    def __init__(
        self, root, fault=None, *, lookup="normal", payload=None, concurrency=1, unexpected=None
    ):
        if fault not in (None, *KILLS, *FAILURES):
            raise ValueError(f"unknown fault: {fault}")
        self.root, self.fault, self.lookup, self.payload = root, fault, lookup, payload
        self.unexpected = unexpected
        self.boxes_path = root / "cloud/boxes"
        self.log = root / "cloud/events.jsonl"
        self.lock = threading.RLock()
        # Burst boxes all exist before any launch returns, so a kill never races a create.
        self.launched = threading.Barrier(concurrency)
        if not self.boxes_path.exists():
            self.boxes_path.mkdir(parents=True)
            # Someone else's box. Nothing the harness does may touch it.
            self.save_box(PEER, live=True, named=True)

    def save_box(self, name, **state):
        tags = {"benchpress_allocation": name}
        durable_json(
            self.boxes_path / f"{name}.json", {"id": self.box_id(name), "tags": tags, **state}
        )

    @staticmethod
    def box_id(name):
        return f"fake-{name}"

    def boxes(self):
        return {path.stem: json.loads(path.read_text()) for path in self.boxes_path.glob("*.json")}

    def live(self):
        """Names of every running box except the peer."""
        return sorted(name for name, box in self.boxes().items() if box["live"] and name != PEER)

    def events(self, op=None):
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return [record for record in map(json.loads, lines) if op in (None, record["op"])]

    def event(self, op, **record):
        with self.lock, self.log.open("a") as stream:
            stream.write(json.dumps({"op": op, "run": os.getpid(), "at": time.time()} | record))
            stream.write("\n")

    def reach(self, point, **details):
        """Fire the fault if it is set for this point: die here, or tell the caller to fail."""
        with self.lock:
            if self.fault != point:
                return False
            self.fault = None
            self.event("fault", point=point, **details)
            if point in KILLS:
                os.kill(os.getpid(), signal.SIGKILL)
        return True

    def create(self, name, provider, *, named=True):
        with self.lock:
            entry = self.root / f"experiment/allocations/{name.removeprefix('benchpress-')}.json"
            record = {
                "id": self.box_id(name),
                "name": name,
                "provider": provider,
                "intent": json.loads(entry.read_text())["phase"] if entry.exists() else None,
                "previous_live": self.live(),
            }
            self.save_box(name, live=True, named=named)
            self.event("create", **record)

    def delete(self, name):
        with self.lock:
            self.save_box(name, **{**self.boxes()[name], "live": False})
            self.event("delete", id=self.box_id(name), name=name)

    def find(self, name, *, by):
        self.event("lookup", name=name, by=by)
        if self.lookup == "error":
            raise OSError("fake provider unavailable")
        box = self.boxes().get(name)
        if self.lookup == "empty" or box is None or (by == "name" and not box["named"]):
            raise LookupError("fake lookup found no such box")
        return Handle(self, name, box)

    def from_name(self, app, name, **kwargs):
        return self.find(name, by="name")

    def from_id(self, box_id):
        return self.find(box_id.removeprefix(self.box_id("")), by="id")

    @contextmanager
    def installed(self):
        """Point the harness at this cloud and stamp whatever it records as fake."""
        save, write_attempt = Allocation.save, scenarios.write_attempt
        fingerprint = scenarios.fingerprint
        # All that recovery may use. With the real SDKs out of reach, no bug can call a cloud.
        sandbox = SimpleNamespace(from_name=self.from_name, from_id=self.from_id)
        sdks = {"modal": SimpleNamespace(Sandbox=sandbox), "e2b": None}

        def save_state(entry, **changes):
            moved = changes.get("_phase")
            self.reach(f"before_{moved}")
            save(entry, **changes)
            if moved:
                self.event("journal", name=entry.state["name"], to=moved)
                self.reach(moved)

        def write_row(stream, row):
            text = json.dumps(row) + "\n"
            if self.fault == "result_partial":
                stream.write(text[: len(text) // 2])
                stream.flush()
                self.reach("result_partial")
            if self.fault in ("result_write", "result_flush"):
                stream.write(text)
                self.reach("result_write")
                stream.flush()
                self.reach("result_flush")
            write_attempt(stream, row)
            self.reach("result_fsync")

        with (
            patch.object(lifecycle, "Sandbox", partial(FakeBox, self)),
            patch.dict(sys.modules, sdks),
            patch.object(Allocation, "save", save_state),
            patch.object(scenarios, "write_attempt", write_row),
            patch.object(scenarios, "fingerprint", lambda: FAKE + fingerprint()),
        ):
            yield


class Handle:
    """What recovery gets back from a Modal lookup."""

    def __init__(self, cloud, name, box):
        self.cloud, self.name, self.box = cloud, name, box
        self.object_id = box["id"]

    def get_tags(self):
        stolen = self.cloud.reach("wrong_owner", name=self.name)
        if stolen or self.cloud.lookup == "wrong-owner":
            return {"benchpress_allocation": "another-worker"}
        return self.box["tags"]

    def terminate(self, wait=True):
        self.cloud.reach("recovery_before_delete")
        self.cloud.delete(self.name)
        self.cloud.reach("recovery_after_delete")


class FakeBox:
    """Exactly the ``providers.Sandbox`` surface that ``lifecycle.Session`` uses."""

    version = "offline-fake"

    def __init__(self, cloud, provider, config, name, *, smoke=False, existing=None, resume=False):
        self.cloud, self.provider, self.name, self.resume = cloud, provider, name, resume
        self.id = None
        self.allocation = None
        self.asleep = self.unconfirmed = False
        cloud.reach("setup")

    def launch(self, timeout):
        self.cloud.reach("before_dispatch")
        # Modal cannot name a persistent sandbox, so a lookup by name never finds one.
        self.cloud.create(self.name, self.provider, named=not self.resume)
        self.cloud.launched.wait(30)
        self.cloud.reach("create_response_gap")
        self.unconfirmed = self.cloud.reach("unconfirmed")
        if self.unconfirmed:
            raise TimeoutError("fake create succeeded but its response was lost")
        self.id = self.cloud.box_id(self.name)

    def payload(self, script, *values):
        if self.cloud.payload:
            return [str(self.cloud.payload / "node"), str(self.cloud.payload / script), *values]
        return [script, *values]

    def exec(self, argv, timeout):
        script = next((Path(arg).name for arg in argv if arg.endswith(".mjs")), "ping")
        if script != "machine.mjs":
            self.cloud.reach("workload" if script == "run.mjs" else "readiness")
        self.cloud.event("exec", id=self.id, script=script)
        if self.asleep:
            raise RuntimeError("fake box is asleep")
        output = self.output(script, argv, timeout)
        if script == "run.mjs" and self.cloud.reach("wrong_result"):
            return output.replace(argv[-1], "stale-token")
        return output

    def output(self, script, argv, timeout):
        if self.cloud.payload:
            return command(argv, timeout=timeout, cwd=self.cloud.payload)
        if script == "ping":
            return f"BENCHPRESS_PING {argv[-1]}"
        if script == "machine.mjs":
            return "BENCHPRESS_MACHINE {}"
        workload, token = argv[-2:]
        result = {"workload": workload, "token": token, "node": lifecycle.NODE}
        if workload == "one":
            result |= {"bytes": 32 * 1024**2, "records": 524288, "read_ms": 1, "compute_ms": 1}
            result["checksum"] = lifecycle.CHECKSUMS["one"]
        return "BENCHPRESS_RESULT " + json.dumps(result)

    def placement(self):
        return {"site": "offline-fake"}

    def sleep(self, timeout):
        self.asleep = True
        self.cloud.event("sleep", id=self.id, name=self.name)
        self.cloud.reach("asleep")

    def wake(self, timeout):
        self.asleep = False
        self.cloud.event("wake", id=self.id, name=self.name)

    def close(self):
        self.cloud.reach("cleanup_before_delete")
        if self.unconfirmed:
            return Cleanup.CREATION_UNCONFIRMED
        if self.cloud.reach("cleanup_failed"):
            raise OSError("fake delete failed; the box is still running")
        if self.cloud.reach("cleanup_unexpected"):
            return self.cloud.unexpected
        self.cloud.delete(self.name)
        self.cloud.reach("cleanup_after_delete")
        return Cleanup.REMOVED
