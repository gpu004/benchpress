import json
import shutil
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

import e2b
import modal

import providers
from lifecycle import NODE, PING, run_mode


class ModalSandboxTests(unittest.TestCase):
    def test_resume_mode_creates_and_terminates_a_persistent_sandbox(self):
        def exec_command(*argv, **kwargs):
            token = argv[-1]
            output = (
                f"BENCHPRESS_PING {token}"
                if PING in argv
                else "BENCHPRESS_RESULT "
                + json.dumps({"workload": "token", "token": token, "node": NODE})
            )
            process = Mock()
            process.stdout.read.return_value = output
            process.wait.return_value = 0
            return process

        handle = Mock(object_id="sb-test")
        handle.exec.side_effect = exec_command
        with (
            patch.object(modal.App, "lookup"),
            patch.object(modal.Image, "from_id"),
            patch.object(modal.Sandbox, "create", return_value=handle) as create,
        ):
            settings = {"app": "test-app", "image": "im-test"}
            row = run_mode("modal", settings, "resume", block=0)
            options = create.call_args.kwargs
            self.assertTrue(options["_experimental_persistent"])
            self.assertIsNone(options["timeout"])
            self.assertIsNone(options.get("name"))
            for phase in ("cold", "resume", "warm"):
                self.assertEqual(row[phase]["status"], "ok", row[phase])
            self.assertEqual(row["cleanup"], "removed")
            handle._experimental_pause.assert_called_once_with()
            handle._experimental_resume.assert_called_once_with()
            handle.terminate.assert_called_once_with(wait=True)

            box = providers.Sandbox("modal", settings, "ordinary-trial")
            box.launch(30)
            self.assertEqual(create.call_args.kwargs["name"], "ordinary-trial")
            self.assertEqual(create.call_args.kwargs["timeout"], providers.TTL)
            self.assertFalse(create.call_args.kwargs.get("_experimental_persistent"))

    def test_unconfirmed_persistent_create_skips_name_lookup(self):
        with (
            patch.object(modal.App, "lookup"),
            patch.object(modal.Image, "from_id"),
            patch.object(modal.Sandbox, "create", side_effect=TimeoutError),
            patch.object(modal.Sandbox, "from_name") as lookup,
        ):
            settings = {"app": "test-app", "image": "im-test"}
            row = run_mode("modal", settings, "resume", block=0)
        self.assertEqual(row["cold"]["status"], "timeout")
        self.assertEqual(row["cleanup"], "creation_unconfirmed")
        lookup.assert_not_called()


class OwnershipTests(unittest.TestCase):
    """A box is removed only when it is provably the one this attempt created."""

    def test_namespace_not_found_does_not_prove_removal(self):
        def run(argv, **kwargs):
            if argv[1] == "create":
                raise TimeoutError("lost response")
            if argv[1] == "expire":
                raise RuntimeError("devbox exited 1: rpc error: code = NotFound")
            return "test"

        with (
            patch.object(providers, "cli", return_value="devbox"),
            patch.object(providers, "command", side_effect=run),
        ):
            settings = {"image": "test", "size": "s"}
            row = run_mode("namespace", settings, "standard", workload="token", block=0)
        self.assertEqual(row["cold"]["status"], "timeout")
        self.assertEqual(row["cleanup"], "creation_unconfirmed")

    def test_e2b_removes_nothing_unless_one_box_matches(self):
        for matches in ([], [Mock(sandbox_id="one"), Mock(sandbox_id="two")]):
            with (
                self.subTest(matches=len(matches)),
                patch.object(providers, "e2b_key", return_value="test"),
                patch.object(e2b.Sandbox, "create", side_effect=TimeoutError),
                patch.object(e2b.Sandbox, "list") as lookup,
                patch.object(e2b.Sandbox, "kill") as remove,
            ):
                lookup.return_value.next_items.return_value = matches
                row = run_mode("e2b", {"template": "t"}, "standard", workload="token", block=0)
                self.assertEqual(row["cleanup"], "creation_unconfirmed")
                remove.assert_not_called()

    def test_tesser_rejects_a_box_that_existed_before_launch(self):
        def run(argv, **kwargs):
            return '[{"boxId": "box_abc"}]' if argv[1] == "ls" else "box_abc\n"

        with (
            patch.object(providers, "cli", return_value="tesser"),
            patch.object(providers, "command", side_effect=run) as command,
        ):
            settings = {"size": "standard", "snapshot": "test"}
            row = run_mode("tesser", settings, "standard", workload="token", block=0)
        self.assertIn("did not return a new box ID", row["cold"]["error"])
        self.assertEqual(row["cleanup"], "creation_unconfirmed")
        self.assertNotIn("rm", [call.args[0][1] for call in command.call_args_list])

    def test_smoke_keeps_an_existing_box_but_trusts_no_unknown_cleanup_result(self):
        def run(argv, **kwargs):
            return f"BENCHPRESS_SMOKE {argv[-1]} 42" if argv[1] == "exec" else "test"

        def smoke():
            return run_mode("namespace", {}, "standard", workload="smoke", existing="b", smoke=True)

        with (
            patch.object(providers, "cli", return_value="devbox"),
            patch.object(providers, "command", side_effect=run),
        ):
            row = smoke()
            self.assertEqual((row["cold"]["status"], row["cleanup"]), ("ok", "existing_box_kept"))
            with patch.object(providers.Sandbox, "close", return_value="gone"):
                row = smoke()
            self.assertEqual(row["cleanup"], "failed")
            self.assertIn("Unexpected cleanup result: 'gone'", row["cleanup_error"])


class PrepareTests(unittest.TestCase):
    def test_every_image_ships_exactly_the_payload_files(self):
        shipped = set()

        def ship(context, names, dest=""):
            for name in names:
                path = context / name
                found = [p for p in path.rglob("*") if p.is_file()] if path.is_dir() else [path]
                base = path if path.is_dir() else path.parent
                shipped.update(dest + str(p.relative_to(base)) for p in found)

        def devbox(argv, **kwargs):
            ship(Path(argv[3]), ["."])

        image = Mock()
        image.apt_install.return_value = image
        image.run_commands.return_value.build.return_value.object_id = "im-test"
        image.add_local_dir.side_effect = lambda path, *_, **__: ship(path, ["."]) or image

        def template(file_context_path):
            def copy(names, dest, **kwargs):
                names = [names] if isinstance(names, str) else names
                ship(file_context_path, names, dest.removeprefix("/opt/benchpress-payload/"))
                return builder

            builder = Mock()
            builder.from_image.return_value = builder
            builder.copy.side_effect = copy
            return builder

        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "payload"
            shutil.copytree(providers.PAYLOAD, source)
            (source / ".DS_Store").write_text("Finder")
            with (
                patch.object(providers, "PAYLOAD", source),
                patch.object(providers, "cli", return_value="devbox"),
                patch.object(providers, "command", side_effect=devbox),
                patch.object(providers, "e2b_key", return_value="test"),
                patch.object(modal.App, "lookup"),
                patch.object(modal.Image, "from_registry", return_value=image),
                patch.object(e2b, "Template", side_effect=template) as builds,
            ):
                builds.build.return_value.template_id = "t-test"
                for provider in ("namespace", "modal", "e2b"):
                    with self.subTest(provider=provider):
                        shipped.clear()
                        providers.prepare(provider, {"app": "test"}, "test")
                        self.assertEqual(shipped, {*providers.PAYLOAD_FILES, ".benchpress-variant"})

    def test_overlapping_prepares_keep_their_own_variant_until_build_finishes(self):
        large_started = Event()
        default_finished = Event()
        contexts = {}

        def build(argv, **kwargs):
            context, name = Path(argv[3]), argv[5]
            contexts[name] = context
            if name == "large":
                large_started.set()
                self.assertTrue(default_finished.wait(5))
            self.assertEqual((context / ".benchpress-variant").read_text().strip(), name)

        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "payload"
            shutil.copytree(providers.PAYLOAD, source)
            with (
                patch.object(providers, "PAYLOAD", source),
                patch.object(providers, "cli", return_value="devbox"),
                patch.object(providers, "command", side_effect=build),
                ThreadPoolExecutor(max_workers=1) as pool,
            ):
                large = pool.submit(providers.prepare, "namespace", {}, "large", variant="large")
                try:
                    self.assertTrue(large_started.wait(5))
                    default = providers.prepare("namespace", {}, "default")
                    self.assertEqual(default["variant"], "default")
                finally:
                    default_finished.set()
                self.assertEqual(large.result()["variant"], "large")
                self.assertFalse((source / ".benchpress-variant").exists())
        self.assertNotEqual(contexts["large"], contexts["default"])
        self.assertTrue(all(not context.exists() for context in contexts.values()))

    def test_large_tesser_snapshot_reads_the_marker_from_a_private_commit(self):
        origin = "https://github.com/example/benchpress.git"
        git = providers.command

        def snapshot(cwd):
            self.assertNotEqual(Path(cwd), root)
            self.assertEqual(git(["git", "remote", "get-url", "origin"], cwd=cwd).strip(), origin)
            marker = git(["git", "show", "HEAD:payload/.benchpress-variant"], cwd=cwd)
            self.assertEqual(marker, "large\n")
            self.assertEqual(git(["git", "rev-parse", "HEAD^"], cwd=cwd).strip(), head)
            return "snap-test"

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = root / "payload"
            payload.mkdir()
            (payload / "prepare.sh").write_text("#!/bin/sh\n")
            git(["git", "init", "--quiet", "--initial-branch=main"], cwd=root)
            git(["git", "remote", "add", "origin", origin], cwd=root)
            git(["git", "add", "payload"], cwd=root)
            git(
                [
                    "git",
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.com",
                    "-c",
                    "core.hooksPath=/dev/null",
                    "commit",
                    "--no-gpg-sign",
                    "-qm",
                    "Fixture",
                ],
                cwd=root,
            )
            head = git(["git", "rev-parse", "HEAD"], cwd=root).strip()
            with (
                patch.object(providers, "ROOT", root),
                patch.object(providers, "PAYLOAD", payload),
                patch.object(providers, "_tesser_snapshot", side_effect=snapshot) as build,
            ):
                result = providers.prepare("tesser", {}, "benchpress-test", variant="large")
            self.assertEqual(result, {"snapshot": "snap-test", "variant": "large"})
            self.assertEqual(git(["git", "rev-parse", "HEAD"], cwd=root).strip(), head)
            self.assertEqual(git(["git", "status", "--porcelain"], cwd=root), "")
            self.assertFalse(Path(build.call_args.args[0]).exists())
