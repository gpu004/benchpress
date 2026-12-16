"""Run the real ``benchpress.py run`` against the fake cloud.

  python -m fakecloud ROOT --mode MODE [--fault POINT]

It patches the provider and calls ``benchpress.main()``, so argument parsing, scheduling,
recovery, and result writing are the real code. ROOT holds the fake cloud and the experiment.
Only Modal is faked, so only Modal can be asked for.
"""

import argparse
import sys
from pathlib import Path
from unittest.mock import patch

import benchpress
import lifecycle
import scenarios
from domain import SCENARIOS
from fakecloud import FAILURES, KILLS, PEER, FakeCloud, stage_payload
from providers import ROOT, command

CONCURRENCY = 3
WORKLOADS = ("token", "one")
MODE_FLAGS = {
    "standard": ["--workloads", *WORKLOADS],
    "burst": ["--concurrency", str(CONCURRENCY)],
    "resume": [],
}
CONFIG = """\
[modal]
app = "offline-fake"
image = "offline-fake"
region_label = "offline fake, no cloud"
usd_per_hour = 0.0
"""


def same_directory(left, right):
    """One directory has many spellings: case variants, firmlinks, and mounts."""
    return left == right or (left.exists() and right.exists() and left.samefile(right))


def safe_path(path, allow=None):
    """Resolve a path to write fake output to. Refuse the repository and its results, except
    under ``allow``."""
    path = path.resolve()
    results = (ROOT / "results").resolve()
    for directory in (path, *path.parents):
        if same_directory(directory, results):
            break
        if allow and same_directory(directory, allow.resolve()):
            return path
        if same_directory(directory, ROOT.resolve()):
            break
    else:
        return path
    raise ValueError(f"refusing to write fake results to {path}: it is inside {directory}")


def claim(root):
    """Create a fake cloud at ROOT, or check that this tool created the one there. Returns the
    resolved ROOT; its experiment is in ``experiment``."""
    root = safe_path(root)
    safe_path(root / "experiment")
    if root.exists():
        if not (root / f"cloud/boxes/{PEER}.json").is_file():
            raise ValueError(f"refusing {root}: it exists and is not a fake cloud")
    else:
        stage_payload(root / "payload")
        (root / "fake.toml").write_text(CONFIG)
        # Last, because its peer box is what marks the directory as ours and complete.
        FakeCloud(root)
    return root


def main():
    parser = argparse.ArgumentParser(prog="python -m fakecloud")
    parser.add_argument("root", type=Path)
    parser.add_argument("--mode", choices=SCENARIOS, required=True)
    parser.add_argument("--fault", choices=(*KILLS, *FAILURES))
    args = parser.parse_args()
    try:
        root = claim(args.root)
    except (ValueError, RuntimeError) as error:
        print(f"fakecloud: {error}", file=sys.stderr)
        return 2
    argv = ["benchpress.py", "--config", str(root / "fake.toml"), "run", "--pilot"]
    argv += ["--providers", "modal", "--client-region", "offline-fake", "--mode", args.mode]
    argv += [*MODE_FLAGS[args.mode], "--out", str(root / "experiment")]
    # The payload reports the local node, which may not be the pinned one. Record what ran.
    node = command(["node", "-p", "process.versions.node"]).strip()
    cloud = FakeCloud(
        root,
        args.fault,
        payload=root / "payload",
        concurrency=CONCURRENCY if args.mode == "burst" else 1,
    )
    cloud.event("run", argv=argv, fault=args.fault, node=node)
    with (
        cloud.installed(),
        patch.object(lifecycle, "NODE", node),
        patch.object(scenarios, "NODE", node),
        patch.object(sys, "argv", argv),
    ):
        status = benchpress.main()
    if cloud.fault:
        print(f"fakecloud: fault {cloud.fault} never fired", file=sys.stderr)
        return 3
    return status


if __name__ == "__main__":
    sys.exit(main())
