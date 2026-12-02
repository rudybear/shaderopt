"""labtool pipeline logic: fresh output trees, source revisions, and the gate-2 validation rule.

Every runner, adb and source-control command here is mocked. These are logic tests of labtool's bookkeeping and gates;
they never run a GPU and produce no performance or quality measurement.
Run: python3 -m unittest discover -s lab/tools/tests
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


@contextlib.contextmanager
def fresh_labtool(**env):
    """Import labtool anew under `env` (LAB_* variables cleared first): paths resolves every directory at import time.
    The previously imported labtool modules are restored afterwards."""
    saved = {
        k: m
        for k, m in sys.modules.items()
        if k == "labtool" or k.startswith("labtool.")
    }
    for k in saved:
        del sys.modules[k]
    clean = {k: v for k, v in os.environ.items() if not k.startswith("LAB_")}
    try:
        with mock.patch.dict(os.environ, {**clean, **env}, clear=True):
            yield SimpleNamespace(
                paths=importlib.import_module("labtool.paths"),
                cli=importlib.import_module("labtool.__main__"),
                canon=importlib.import_module("labtool.canon"),
                experiment=importlib.import_module("labtool.experiment"),
                graphexp=importlib.import_module("labtool.graphexp"),
                report=importlib.import_module("labtool.report"),
                search=importlib.import_module("labtool.search"),
            )
    finally:
        for k in [k for k in sys.modules if k == "labtool" or k.startswith("labtool.")]:
            del sys.modules[k]
        sys.modules.update(saved)


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


class FreshOutputTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="labtool-out-"))
        self.lab = self.tmp / "src" / "lab"
        for d in ("shaders", "scenarios", "hypotheses"):
            (self.lab / d).mkdir(parents=True)
        self.out = self.tmp / "fresh" / "nested" / "out"
        for p in [self.lab, *self.lab.iterdir()]:
            p.chmod(stat.S_IRUSR | stat.S_IXUSR)

    def tearDown(self):
        for p in [self.lab, *self.lab.iterdir()]:
            p.chmod(stat.S_IRWXU)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_each_direct_api_write_creates_a_fresh_out_and_leaves_a_readonly_lab_untouched(
        self,
    ):
        m = {
            "scenario": "sc",
            "split": "train",
            "variant_id": "v",
            "shader": "s",
            "device": {},
            "timing": {},
            "metrics": {},
            "result_dir": "",
            "tools": {},
        }
        search = {
            "space": 0,
            "measured": {},
            "gpu_budget": 0,
            "tolerance": None,
            "predicted": [],
        }
        writers = [
            (
                "analysis/probe.json",
                lambda lt: lt.paths.output_file("analysis", "probe.json").write_text(
                    "{}"
                ),
            ),
            (
                "reports/s.canonical.md",
                lambda lt: lt.canon.write_canonical_report(
                    {"shader": "s", "variants": {}}
                ),
            ),
            (
                "reports/sc.graph.md",
                lambda lt: lt.graphexp.write_graph_report("sc", []),
            ),
            (
                "reports/s.search.md",
                lambda lt: lt.search.write_search_report("s", search),
            ),
            ("reports/s.md", lambda lt: lt.report.write_shader_report("s")),
            (
                "results.jsonl",
                lambda lt: lt.cli.append_result({"variant_id": "baseline"}),
            ),
            ("results.jsonl", lambda lt: lt.experiment.record(m, {}, [], "none", None)),
        ]
        before = _tree(self.lab)
        for i, (rel, write) in enumerate(writers):
            with self.subTest(rel, writer=i):
                out = self.out / str(i)
                self.assertFalse(out.exists())
                with fresh_labtool(LAB_ROOT=str(self.lab), LAB_OUT=str(out)) as lt:
                    self.assertEqual(lt.paths.LAB, self.lab)
                    self.assertEqual(lt.paths.OUT, out)
                    write(lt)
                self.assertTrue((out / rel).is_file())
                self.assertEqual(_tree(self.lab), before)
        self.assertEqual(
            [
                json.loads(x)["variant_id"]
                for x in (self.out / "6" / "results.jsonl").read_text().splitlines()
            ],
            ["v"],
        )

    def test_cli_prepare_workspace_creates_every_output_directory(self):
        with fresh_labtool(LAB_ROOT=str(self.lab), LAB_OUT=str(self.out)) as lt:
            lt.paths.prepare_workspace()
        for rel in (
            "build",
            "build/inputs",
            "build/jobs",
            "results",
            "variants",
            "analysis",
            "reports",
        ):
            self.assertTrue((self.out / rel).is_dir(), rel)
        self.assertEqual(_tree(self.lab), ["hypotheses", "scenarios", "shaders"])


class OutputPathSafetyTest(unittest.TestCase):
    @contextlib.contextmanager
    def environment(self):
        with tempfile.TemporaryDirectory(prefix="labtool-safe-") as tmp:
            root = Path(tmp)
            with fresh_labtool(
                LAB_ROOT=str(root / "lab"), LAB_OUT=str(root / "out")
            ) as lt:
                jobs = importlib.import_module("labtool.jobs")
                scenarios = importlib.import_module("labtool.scenarios")
                sc = scenarios.Scenario(
                    name="safe",
                    split="train",
                    width=1,
                    height=1,
                    inputs=[],
                    passes=[],
                    quality_outputs=[],
                    path=root / "scenario.toml",
                )
                yield root, lt, jobs, scenarios, sc

    def test_loader_rejects_noncomponent_identifiers(self):
        with self.environment() as (root, lt, jobs, scenarios, sc):
            for field in ("scenario", "pass", "shader", "input", "quality"):
                for bad in (
                    "",
                    ".",
                    "..",
                    "../outside",
                    "/absolute",
                    "a\\b",
                    "C:relative",
                    "a\0b",
                ):
                    with self.subTest(field=field, name=bad):
                        d = {
                            "scenario": {"name": "safe", "width": 1, "height": 1},
                            "passes": [
                                {
                                    "name": "render",
                                    "shader": "copy",
                                    "output": {"format": "RGBA32F"},
                                }
                            ],
                            "inputs": [{"name": "scene"}],
                            "quality": {"outputs": ["render"]},
                        }
                        if field == "scenario":
                            d["scenario"]["name"] = bad
                        elif field == "pass":
                            d["passes"][0]["name"] = bad
                        elif field == "shader":
                            d["passes"][0]["shader"] = bad
                        elif field == "input":
                            d["inputs"][0]["name"] = bad
                        else:
                            d["quality"]["outputs"] = [bad]
                        sc.path.write_text(
                            "[scenario]\nname="
                            + json.dumps(d["scenario"]["name"])
                            + "\nwidth=1\nheight=1\n[[passes]]\nname="
                            + json.dumps(d["passes"][0]["name"])
                            + "\nshader="
                            + json.dumps(d["passes"][0]["shader"])
                            + '\n[passes.output]\nformat="RGBA32F"\n[[inputs]]\nname='
                            + json.dumps(d["inputs"][0]["name"])
                            + "\n[quality]\noutputs="
                            + json.dumps(d["quality"]["outputs"])
                        )
                        with self.assertRaises(ValueError, msg=f"{field}: {bad!r}"):
                            scenarios.load_scenario(str(sc.path))
            self.assertFalse(lt.paths.OUT.exists())

    def test_job_rejects_bad_names_and_tags_before_any_output(self):
        with self.environment() as (root, lt, jobs, scenarios, sc):
            outside = root / "outside"
            outside.mkdir()
            marker = outside / "keep.txt"
            marker.write_text("untouched")
            for field in ("scenario", "tag", "variant"):
                for bad in ("..", "../outside", str(outside), "a\\b", "C:relative"):
                    with self.subTest(field=field, name=bad):
                        sc.name = bad if field == "scenario" else "safe"
                        tag = bad if field == "tag" else "valid"
                        variant = bad if field == "variant" else "baseline"
                        with self.assertRaises(ValueError):
                            jobs.make_job(sc, variant_id=variant, tag=tag)
                        self.assertEqual(marker.read_text(), "untouched")
                        self.assertFalse(lt.paths.OUT.exists())

    def test_job_rejects_a_symlink_escape_without_deleting_target(self):
        with self.environment() as (root, lt, jobs, scenarios, sc):
            target = root / "outside" / "job"
            target.mkdir(parents=True)
            marker = target / "keep.txt"
            marker.write_text("untouched")
            lt.paths.JOBS_DIR.mkdir(parents=True)
            (lt.paths.JOBS_DIR / sc.name).symlink_to(
                target.parent, target_is_directory=True
            )
            with self.assertRaises(ValueError):
                jobs.make_job(sc, tag="job")
            self.assertEqual(marker.read_text(), "untouched")
            self.assertFalse(lt.paths.INPUTS_DIR.exists())

    def test_valid_unicode_names_preserve_the_job_path_and_cleanup(self):
        with self.environment() as (root, lt, jobs, scenarios, sc):
            sc.name = "Creative demo ✨"
            target = lt.paths.JOBS_DIR / sc.name / "job"
            target.mkdir(parents=True)
            marker = target / "stale.txt"
            marker.write_text("old job")
            result = jobs.make_job(sc, tag="job")
            self.assertEqual(result, target)
            self.assertFalse(marker.exists())
            self.assertTrue((target / "job.json").is_file())
            self.assertEqual(
                json.loads((target / "job.json").read_text())["scenario"],
                "scenario.toml",
            )

    def test_direct_writer_rejects_escape_and_sibling_prefix(self):
        with self.environment() as (root, lt, jobs, scenarios, sc):
            for bad in (
                "../outside/probe.json",
                str(root / "out-sibling" / "probe.json"),
            ):
                with self.subTest(path=bad), self.assertRaises(ValueError):
                    lt.paths.output_file(bad)
            self.assertFalse((root / "outside").exists())
            self.assertFalse((root / "out-sibling").exists())
            self.assertFalse(lt.paths.OUT.exists())

    def test_variant_directory_rejects_identifier_and_symlink_escapes(self):
        with self.environment() as (root, lt, jobs, scenarios, sc):
            for shader, variant in (("../outside", "v"), ("safe", "../outside")):
                with (
                    self.subTest(shader=shader, variant=variant),
                    self.assertRaises(ValueError),
                ):
                    lt.paths.variant_path(shader, variant)
            outside = root / "outside"
            outside.mkdir()
            marker = outside / "keep.txt"
            marker.write_text("untouched")
            lt.paths.VARIANTS.mkdir(parents=True)
            (lt.paths.VARIANTS / "safe").symlink_to(outside, target_is_directory=True)
            with self.assertRaises(ValueError):
                lt.paths.variant_path("safe", "v")
            self.assertEqual(marker.read_text(), "untouched")
            self.assertFalse((outside / "v").exists())

    def test_hypothesis_rejects_an_unsafe_id_before_creating_a_variant(self):
        with self.environment() as (root, lt, jobs, scenarios, sc):
            hdir = root / "hypothesis"
            hdir.mkdir()
            (hdir / "hypothesis.toml").write_text('[hypothesis]\nid="../outside"\n')
            hypo = importlib.import_module("labtool.hypo")
            with self.assertRaises(ValueError):
                hypo.run_hypothesis("copy", hdir)
            self.assertFalse(lt.paths.OUT.exists())


class SourceRevisionTest(unittest.TestCase):
    def setUp(self):
        from labtool import paths

        self.paths = paths
        self.repo = Path("/no/such/checkout")
        self.calls = []

    def _fake(self, outcomes):
        def run(cmd, **kw):
            self.calls.append([str(c) for c in cmd])
            o = outcomes[cmd[0]]
            if isinstance(o, BaseException):
                raise o
            return subprocess.CompletedProcess(cmd, o[0], stdout=o[1], stderr="")

        return run

    def test_sapling_fallback_when_git_is_missing(self):
        fake = self._fake({"git": FileNotFoundError("git"), "sl": (0, "abc123\n")})
        with mock.patch.object(self.paths, "run", side_effect=fake):
            self.assertEqual(self.paths.git_commit(self.repo), "abc123")
        self.assertEqual(
            self.calls[1],
            ["sl", "--cwd", str(self.repo), "log", "-r", ".", "-T", "{node}"],
        )

    def test_sapling_fallback_when_the_checkout_is_not_git(self):
        fake = self._fake({"git": (128, ""), "sl": (0, "def456\n")})
        with mock.patch.object(self.paths, "run", side_effect=fake):
            self.assertEqual(self.paths.git_commit(self.repo), "def456")
        self.assertEqual([c[0] for c in self.calls], ["git", "sl"])

    def test_git_wins_without_running_sapling(self):
        fake = self._fake({"git": (0, "0123abcd\n"), "sl": (0, "unused\n")})
        with mock.patch.object(self.paths, "run", side_effect=fake):
            self.assertEqual(self.paths.git_commit(self.repo), "0123abcd")
        self.assertEqual(
            self.calls, [["git", "-C", str(self.repo), "rev-parse", "HEAD"]]
        )

    def test_unknown_when_neither_tool_answers(self):
        for outcomes in (
            {"git": FileNotFoundError("git"), "sl": FileNotFoundError("sl")},
            {"git": (128, ""), "sl": (255, "")},
            {"git": (0, ""), "sl": (0, "  \n")},
        ):
            self.calls = []
            with mock.patch.object(self.paths, "run", side_effect=self._fake(outcomes)):
                self.assertEqual(self.paths.git_commit(self.repo), "unknown", outcomes)


MISSING = object()


class ValidationGateTest(unittest.TestCase):
    """Gate 2 over mocked runner results. A desktop run must prove the validation layer was active; Android is exempt
    only when labtool actually routed the run through adb (CONTRACTS.md: gate 2 is desktop-only)."""

    def setUp(self):
        from labtool import __main__ as cli, android, experiment, hypo, jobs

        self.cli, self.android, self.experiment, self.hypo, self.jobs = (
            cli,
            android,
            experiment,
            hypo,
            jobs,
        )
        self.saved_target = dict(jobs.TARGET)
        self.tmp = Path(tempfile.mkdtemp(prefix="labtool-gate-"))
        self.sc = SimpleNamespace(
            name="sc", split="train", passes=[], quality_outputs=[]
        )
        self.queue = []
        self.desktop_runs = 0
        self.android_runs = []
        self.patches = [
            mock.patch.object(jobs, "RESULTS_DIR", self.tmp / "results"),
            mock.patch.object(jobs, "require", lambda *a, **k: None),
            mock.patch.object(jobs, "run", side_effect=self._desktop_runner),
            mock.patch.object(jobs, "tool_versions", lambda: {}),
            mock.patch.object(
                android, "run_job_android", side_effect=self._android_runner
            ),
            mock.patch.object(experiment, "make_job", side_effect=self._make_job),
            mock.patch.object(experiment, "load_result_images", lambda res: {}),
            mock.patch.object(experiment, "tool_versions", lambda: {}),
            mock.patch.object(experiment, "budgets", lambda: {}),
            mock.patch.object(hypo, "make_job", side_effect=self._make_job),
            mock.patch.object(hypo, "load_result_images", lambda res: {}),
            mock.patch.object(hypo, "budgets", lambda: {}),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.jobs.TARGET.clear()
        self.jobs.TARGET.update(self.saved_target)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_job(self, sc, variant_id, **kw):
        d = self.tmp / "jobs" / (kw.get("tag") or variant_id)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _result(self, out: Path, android: bool) -> None:
        active, errors = self.queue.pop(0)
        device = {"name": "android-gpu" if android else "desktop-gpu"}
        if active is not MISSING:
            device["validation_layer_active"] = active
        res = {
            "schema": 1,
            "ok": True,
            "error": None,
            "device": device,
            "state": {"source": "android" if android else "desktop"},
            "validation": {"errors": errors, "warnings": 0, "messages": []},
            "timings_ns": {},
            "images": {},
        }
        (out / "result.json").write_text(json.dumps(res))

    def _desktop_runner(self, cmd, **kw):
        self.desktop_runs += 1
        self._result(Path(str(cmd[cmd.index("--out") + 1])), android=False)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def _android_runner(self, job_dir, out, serial, device_index=None):
        self.android_runs.append(serial)
        # The device runner is invoked with --no-validation, so the layer is never active there.
        self._result(Path(out), android=True)
        return subprocess.CompletedProcess([], 0, stdout="", stderr="")

    def _measure(self, runs, rounds=1, android=None, derived=False):
        """`runs`: (validation_layer_active, errors) per runner invocation, in B, V, B, V... order."""
        self.queue = list(runs)
        if derived:
            m = self.hypo.measure_variant_derived(
                "s", "v", self.sc, self.sc, {}, rounds=rounds, samples=1, device=None
            )
        else:
            m = self.experiment.measure_variant(
                "s", "v", self.sc, rounds=rounds, samples=1, android=android
            )
        self.assertEqual(self.queue, [])
        self.assertTrue(m["ok"], m)
        return m, self.experiment.evaluate_gates(m, "s", self.sc, None)

    def test_desktop_without_validation_evidence_is_rejected(self):
        for derived in (False, True):
            m, g = self._measure([(MISSING, 0), (MISSING, 0)], derived=derived)
            self.assertTrue(m["validation_required"], derived)
            self.assertIs(g["2"], False, derived)

    def test_desktop_with_inactive_validation_is_rejected(self):
        for runs in (
            [(False, 0), (False, 0)],
            [(True, 0), (False, 0)],
            [(False, 0), (True, 0)],
        ):
            for derived in (False, True):
                _, g = self._measure(runs, derived=derived)
                self.assertIs(g["2"], False, (runs, derived))

    def test_desktop_with_active_baseline_and_variant_is_accepted(self):
        for derived in (False, True):
            m, g = self._measure([(True, 0), (True, 0)], derived=derived)
            self.assertTrue(m["validation"]["active"])
            self.assertTrue(m["validation_baseline"]["active"])
            self.assertIs(g["2"], True, derived)
        self.assertEqual(self.android_runs, [])

    def test_every_round_must_have_been_validated(self):
        _, g = self._measure([(True, 0), (True, 0), (True, 0), (MISSING, 0)], rounds=2)
        self.assertIs(g["2"], False)

    def test_desktop_new_validation_errors_are_rejected(self):
        _, g = self._measure([(True, 0), (True, 1)])
        self.assertIs(g["2"], False)

    def test_android_selected_globally_is_exempt(self):
        self.jobs.set_target(android="SERIAL1")
        for derived in (False, True):
            self.android_runs = []
            m, g = self._measure(
                [(False, 0), (False, 0)], android=None, derived=derived
            )
            self.assertEqual(self.android_runs, ["SERIAL1", "SERIAL1"], derived)
            self.assertFalse(m["validation_required"], derived)
            self.assertIs(g["2"], True, derived)
        self.assertEqual(self.desktop_runs, 0)

    def test_android_selected_per_call_is_exempt(self):
        m, g = self._measure([(MISSING, 0), (MISSING, 0)], android="SERIAL2")
        self.assertEqual(self.android_runs, ["SERIAL2", "SERIAL2"])
        self.assertFalse(m["validation_required"])
        self.assertIs(g["2"], True)

    def test_android_exemption_still_compares_validation_errors(self):
        self.jobs.set_target(android="SERIAL1")
        _, g = self._measure([(False, 0), (False, 1)])
        self.assertIs(g["2"], False)

    def test_measurements_without_the_flag_default_to_required(self):
        m = {
            "ok": True,
            "validation": {"errors": 0},
            "validation_baseline": {"errors": 0},
            "timing": {},
            "metrics": {},
        }
        self.assertIs(self.experiment.evaluate_gates(m, "s", self.sc, None)["2"], False)

    def test_single_run_gate_follows_the_same_rule(self):
        def res(active, android=None):
            r = {"ok": True, "device": {}, "validation": {"errors": 0}}
            if active is not MISSING:
                r["device"]["validation_layer_active"] = active
            if android:
                r["_android"] = android
            return r

        self.assertIs(self.cli.gates_1_2(res(MISSING))["2"], False)
        self.assertIs(self.cli.gates_1_2(res(False))["2"], False)
        self.assertIs(self.cli.gates_1_2(res(True))["2"], True)
        self.assertIs(self.cli.gates_1_2(res(False, android="SERIAL1"))["2"], True)


class FlipBindingTest(unittest.TestCase):
    def test_native_evaluator_reports_zero_for_identical_images(self):
        import numpy as np
        from labtool.metrics import flip_metrics

        image = np.full((16, 16, 4), 0.5, dtype=np.float32)
        result = flip_metrics(image, image.copy(), "color")
        self.assertEqual(result["flip_max"], 0.0)
        self.assertEqual(result["abs_max"], 0.0)
        self.assertEqual(result["masked_pixels"], 0)

    def test_native_evaluator_detects_changed_pixels(self):
        import numpy as np
        from labtool.metrics import flip_metrics

        reference = np.full((16, 16, 4), 0.5, dtype=np.float32)
        changed = reference.copy()
        changed[4:12, 4:12, :3] = 0.0
        result = flip_metrics(reference, changed, "color")
        self.assertGreater(result["flip_max"], 0.0)
        self.assertTrue(np.isfinite(result["flip_mean"]))
        self.assertEqual(result["masked_pixels"], 0)


class AndroidRecoveryTest(unittest.TestCase):
    def test_missing_runner_recovery_matches_the_toolchain_before_any_adb_call(self):
        from labtool import android

        for toolchain, recovery in (
            ("buck", "LAB_RUNNER_ANDROID"),
            ("oss", "build-android.sh"),
        ):
            with self.subTest(toolchain=toolchain):
                with (
                    mock.patch.object(android, "TOOLCHAIN", toolchain),
                    mock.patch.object(
                        android, "RUNNER_ANDROID", Path("/no/such/android-runner")
                    ),
                    mock.patch.object(android, "shell") as shell,
                ):
                    with self.assertRaisesRegex(android.AdbError, recovery):
                        android.push_runner("TEST_SERIAL")
                    shell.assert_not_called()


if __name__ == "__main__":
    unittest.main()
