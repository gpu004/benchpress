"""Structural rules that used to live in prose. Each failure names the rule it enforces.

When an agent or reviewer corrects the same mistake twice, add the rule here (or in
ruff/ty config) instead of AGENTS.md. See docs/enforcement.md.
"""

import ast
import os
import re
import tempfile
import unittest
from pathlib import Path

import allocation
import report
import scenarios
from domain import CLEANUP_PROVEN, TRANSITIONS, Cleanup, Phase
from providers import PAYLOAD_FILES

ROOT = Path(__file__).resolve().parent


def python_files():
    """Every Python file in the repository, at any depth, without asking git."""
    for directory, names, files in ROOT.walk():
        names[:] = [
            name
            for name in names
            if not name.startswith(".")
            and name not in ("node_modules", "__pycache__")
            and directory / name != ROOT / "results"
        ]
        yield from (directory / name for name in files if name.endswith(".py"))


def relative(path):
    return str(path.relative_to(ROOT))


def module(path):
    """The top-level name that imports this file."""
    return path.relative_to(ROOT).with_suffix("").parts[0]


PYTHON_FILES = sorted(python_files())
SOURCES = [path for path in PYTHON_FILES if not path.name.startswith("test_")]
# Development tooling that stands in for a provider. Nothing that measures or reports may name
# it, so it is not fingerprinted.
FAKE_PACKAGE = "fakecloud"
LOCAL_MODULES = {module(path) for path in PYTHON_FILES}
# Values that only ever name a phase or a cleanup outcome, never anything else.
RESERVED_LITERALS = {member.value for member in Phase} | {
    Cleanup.CREATION_UNCONFIRMED.value,
    Cleanup.EXISTING_BOX_KEPT.value,
}


def tree(path):
    return ast.parse(path.read_text(), filename=str(path))


def imported_modules(path):
    for node in ast.walk(tree(path)):
        if isinstance(node, ast.Import):
            yield from (alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module.split(".")[0]


class Architecture(unittest.TestCase):
    def test_fingerprint_covers_every_source_module(self):
        """A measurement file outside scenarios.SOURCE_FILES could change mid-series and
        mix two harness versions. Report-only files belong in report.SOURCE_FILES."""
        listed = {*scenarios.SOURCE_FILES, *report.SOURCE_FILES}
        shipped = {relative(path) for path in SOURCES if module(path) != FAKE_PACKAGE}
        missing = sorted(shipped - listed)
        self.assertEqual(missing, [], "add these to scenarios or report SOURCE_FILES")

    def test_measurement_and_report_code_cannot_reach_the_fake(self):
        """No import, flag, or variable may swap a real provider for the fake. The check is on
        the text, so importlib, runpy, and subprocess do not get around it."""
        self.assertIn(FAKE_PACKAGE, LOCAL_MODULES)
        for name in {*scenarios.SOURCE_FILES, *report.SOURCE_FILES}:
            self.assertNotIn(FAKE_PACKAGE, (ROOT / name).read_text(), name)

    def test_fingerprint_covers_every_payload_file(self):
        """A payload file outside PAYLOAD_FILES is neither shipped nor fingerprinted."""
        ignored = {".DS_Store", ".benchpress-variant"}
        payload = ROOT / "payload"
        present = {
            str(path.relative_to(payload))
            for path in payload.rglob("*")
            if path.is_file() and path.name not in ignored
        }
        self.assertEqual(present, set(PAYLOAD_FILES), "update providers.PAYLOAD_FILES")

    def test_fingerprints_follow_imports(self):
        """Each fingerprint covers what its files import, so measurement cannot come to
        depend on report-only code. benchpress.py imports both sides to dispatch them, and
        nothing else."""
        both = {*scenarios.SOURCE_FILES, *report.SOURCE_FILES}
        for files in (scenarios.SOURCE_FILES, report.SOURCE_FILES):
            for name in files:
                if not name.endswith(".py"):
                    continue
                imported = set(imported_modules(ROOT / name))
                needed = {relative(path) for path in PYTHON_FILES if module(path) in imported}
                listed = both if name == "benchpress.py" else set(files)
                self.assertLessEqual(needed, listed, f"{name} imports an unlisted file")

    def test_cli_reaches_report_code_only_to_report(self):
        """benchpress.py is measurement source, yet it imports report-only code."""
        report_only = {
            module(ROOT / name) for name in set(report.SOURCE_FILES) - set(scenarios.SOURCE_FILES)
        }
        cli = tree(ROOT / "benchpress.py")
        names = {
            alias.asname or alias.name
            for node in ast.walk(cli)
            if isinstance(node, ast.Import | ast.ImportFrom)
            for alias in node.names
            if (getattr(node, "module", None) or alias.name).split(".")[0] in report_only
        }
        (branch,) = (
            node.body
            for node in ast.walk(cli)
            if isinstance(node, ast.If) and ast.unparse(node.test) == "args.action == 'report'"
        )

        def uses(nodes):
            found = (node for top in nodes for node in ast.walk(top))
            return [
                node.lineno for node in found if isinstance(node, ast.Name) and node.id in names
            ]

        self.assertEqual(uses([cli]), uses(branch))
        self.assertTrue(uses(branch), "the report command no longer reaches report code")

    def test_vocabulary_modules_are_pure(self):
        """domain.py and constants.py are data: no I/O, clocks, or harness imports."""
        allowed = {"domain": {"enum"}, "constants": {"domain"}}
        for name, permitted in allowed.items():
            imports = set(imported_modules(ROOT / f"{name}.py"))
            self.assertLessEqual(imports, permitted, f"{name}.py must stay pure")

    def test_report_and_stats_run_offline(self):
        """Reports are rebuilt from saved rows; they must never reach providers,
        sessions, or the journal."""
        offline = {"constants", "domain", "source", "stats", "report"}
        for path in SOURCES:
            if module(path) not in {"source", "stats", "report"}:
                continue
            local = set(imported_modules(path)) & LOCAL_MODULES
            self.assertLessEqual(local, offline, f"{relative(path)} imports {local - offline}")

    def test_phase_and_cleanup_names_come_from_domain(self):
        """Bare strings drift: a typo in a phase name silently bypasses the cleanup
        gate. Use domain.Phase / domain.Cleanup members."""
        offenders = []
        for path in SOURCES:
            if path.name == "domain.py":
                continue
            for node in ast.walk(tree(path)):
                if (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and node.value in RESERVED_LITERALS
                ):
                    offenders.append(f"{relative(path)}:{node.lineno} {node.value!r}")
        self.assertEqual(offenders, [])

    def test_only_allocation_writes_phase(self):
        """Phase changes go through Allocation.allocated/cleaned/committed, which
        check domain.TRANSITIONS. No other module may pass phase=."""
        offenders = []
        for path in SOURCES:
            if path.name == "allocation.py":
                continue
            for node in ast.walk(tree(path)):
                if isinstance(node, ast.Call) and any(
                    k.arg in ("phase", "_phase") for k in node.keywords
                ):
                    offenders.append(f"{relative(path)}:{node.lineno}")
        self.assertEqual(offenders, [])

    def test_enforcement_ledger_points_at_real_checks(self):
        """docs/enforcement.md may only cite checks that exist, so the ledger cannot
        claim an enforcement that was deleted."""
        ledger = (ROOT / "docs/enforcement.md").read_text()
        cited = set(re.findall(r"`(test_\w+\.py)::(\w+)`", ledger))
        self.assertTrue(cited, "the ledger cites no checks")
        for filename, name in sorted(cited):
            source = (ROOT / filename).read_text()
            self.assertRegex(source, rf"\b(def|class) {name}\b", f"{filename}::{name}")

    def test_hook_and_ci_run_the_gate(self):
        """Git skips a hook that is not executable."""
        hook = ROOT / ".githooks/pre-push"
        self.assertTrue(os.access(hook, os.X_OK), "chmod +x .githooks/pre-push")
        for path in (hook, ROOT / ".github/workflows/ci.yml"):
            self.assertRegex(path.read_text(), r"(?m)^\s*(- run: )?scripts/check\.sh$")


class PhaseMachine(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def allocation(self, phase):
        journal = type("Journal", (), {"path": self.root})()
        return allocation.Allocation(
            journal,
            {"allocation_id": "a" * 32, "phase": phase, "box_id": "box"},
        )

    def test_transition_table_is_total_and_ends_in_proven_cleanup(self):
        self.assertEqual(set(TRANSITIONS), set(Phase))
        for phase, targets in TRANSITIONS.items():
            if phase in CLEANUP_PROVEN:
                self.assertLessEqual(targets, CLEANUP_PROVEN, f"{phase} may not reopen")

    def test_save_refuses_phase_changes(self):
        with self.assertRaises(TypeError):
            self.allocation(Phase.CREATE_PENDING).save(phase=Phase.RESULT_COMMITTED)

    def test_illegal_transitions_block(self):
        moves = {
            Phase.ALLOCATED: lambda entry: entry.allocated("box"),
            Phase.CLEANUP_CONFIRMED: lambda entry: entry.cleaned(),
            Phase.RESULT_COMMITTED: lambda entry: entry.committed(),
        }
        for source in Phase:
            for target, move in moves.items():
                with self.subTest(source=source, target=target):
                    entry = self.allocation(source)
                    if target in TRANSITIONS[source]:
                        move(entry)
                        self.assertEqual(entry.state["phase"], target)
                    else:
                        with self.assertRaises(allocation.RecoveryBlocked):
                            move(entry)
                        self.assertEqual(entry.state["phase"], source)


if __name__ == "__main__":
    unittest.main()
