"""labtool.paths toolchain resolution: oss defaults, buck resources, LAB_* overrides.

paths resolves everything at import time, so each case imports it in a fresh interpreter with a controlled environment.
Run: python3 -m unittest discover -s lab/tools/tests
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_PACKAGE = importlib.util.find_spec("labtool")
TOOLS = (
    Path(_PACKAGE.origin).resolve().parents[1]
    if _PACKAGE is not None and _PACKAGE.origin
    else Path(__file__).resolve().parents[1]
)
LAB = TOOLS.parent
IMPORT_TOOLS = (
    Path(_PACKAGE.origin).absolute().parents[1]
    if _PACKAGE is not None and _PACKAGE.origin
    else TOOLS
)
EXE = ".exe" if os.name == "nt" else ""
KEYS = [
    "TOOLCHAIN",
    "SOURCE_ROOT",
    "INPUT_IMAGES",
    "BUDGETS",
    "LAB",
    "IGL",
    "GLSLANG",
    "SPIRV_VAL",
    "SPIRV_OPT",
    "SPIRV_DIS",
    "SPIRV_CROSS",
    "RUNNER",
    "RUNNER_ANDROID",
    "SHADER_IR",
    "SHADERS",
    "OUT",
    "BUILD",
    "RESULTS_DIR",
    "RESULTS_JSONL",
    "VARIANTS",
]


def resolve(**env) -> dict:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("LAB_")}
    code = (
        "import json; from labtool import paths; "
        f"print(json.dumps({{k: str(getattr(paths, k)) for k in {KEYS!r}}}))"
    )
    r = subprocess.run(
        [sys.executable, "-c", code],
        cwd=IMPORT_TOOLS,
        env={**clean, **env},
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise AssertionError(r.stderr or r.stdout)
    return {
        k: v if k == "TOOLCHAIN" else Path(v) for k, v in json.loads(r.stdout).items()
    }


def child_env(var: str, **env) -> str:
    """`var` as seen by a child process that labtool starts through paths.run."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("LAB_")}
    inner = f"import os; print(os.environ[{json.dumps(var)}], end='')"
    code = (
        "import sys; from labtool import paths; "
        f"print(paths.run([sys.executable, '-c', {inner!r}]).stdout, end='')"
    )
    r = subprocess.run(
        [sys.executable, "-c", code],
        cwd=IMPORT_TOOLS,
        env={**clean, **env},
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise AssertionError(r.stderr or r.stdout)
    return r.stdout


class PathsTest(unittest.TestCase):
    def test_output_override_leaves_inputs_at_the_source_root(self):
        p = resolve(LAB_ROOT="/source/lab", LAB_OUT="/output/lab")
        self.assertEqual(p["LAB"], Path("/source/lab"))
        self.assertEqual(p["SHADERS"], Path("/source/lab/shaders"))
        self.assertEqual(p["OUT"], Path("/output/lab"))
        self.assertEqual(p["BUILD"], Path("/output/lab/build"))
        self.assertEqual(p["RESULTS_DIR"], Path("/output/lab/results"))
        self.assertEqual(p["RESULTS_JSONL"], Path("/output/lab/results.jsonl"))
        self.assertEqual(p["VARIANTS"], Path("/output/lab/variants"))

    def test_output_defaults_preserve_the_oss_layout(self):
        p = resolve()
        self.assertEqual(p["OUT"], p["LAB"])
        self.assertEqual(p["BUILD"], p["LAB"] / "build")

    def test_oss_defaults_are_repo_relative(self):
        p = resolve()
        self.assertEqual(p["TOOLCHAIN"], "oss")
        self.assertEqual(p["LAB"], LAB)
        self.assertEqual(p["IGL"], LAB.parent.parent / "igl")
        self.assertEqual(
            p["GLSLANG"],
            p["IGL"] / f"third-party/deps/src/glslang/build/StandAlone/glslang{EXE}",
        )
        self.assertEqual(
            p["SPIRV_VAL"],
            p["IGL"]
            / f"third-party/deps/src/glslang/build/External/spirv-tools/tools/spirv-val{EXE}",
        )
        self.assertEqual(p["RUNNER"], LAB / f"runner/build/shaderlab-runner{EXE}")
        self.assertEqual(
            p["RUNNER_ANDROID"], LAB / "runner/build-android/shaderlab-runner"
        )
        self.assertEqual(
            p["SHADER_IR"], LAB / f"crates/shader-ir/target/release/shader-ir{EXE}"
        )
        self.assertEqual(p["SHADERS"], LAB / "shaders")

    def test_no_user_specific_paths(self):
        for k, v in resolve().items():
            self.assertNotIn("rudybear", str(v), k)

    def test_buck_resolves_from_tool_dir(self):
        tool_dir = Path("/opt/buck-resources/bin")
        p = resolve(LAB_TOOLCHAIN="buck", LAB_TOOL_DIR=str(tool_dir))
        self.assertEqual(p["TOOLCHAIN"], "buck")
        for key, name in [
            ("GLSLANG", "glslang"),
            ("SPIRV_VAL", "spirv-val"),
            ("SPIRV_OPT", "spirv-opt"),
            ("SPIRV_DIS", "spirv-dis"),
            ("SPIRV_CROSS", "spirv-cross"),
            ("RUNNER", "shaderlab-runner"),
            ("SHADER_IR", "shader-ir"),
        ]:
            self.assertEqual(p[key], tool_dir / f"{name}{EXE}", key)
        self.assertEqual(
            p["RUNNER_ANDROID"], tool_dir / "android-arm64/shaderlab-runner"
        )

    def test_buck_default_tool_dir_is_package_bin(self):
        p = resolve(LAB_TOOLCHAIN="buck")
        self.assertEqual(p["SHADER_IR"], TOOLS / f"labtool/bin/shader-ir{EXE}")

    def test_env_overrides_win_in_both_toolchains(self):
        for tc in ("oss", "buck"):
            p = resolve(
                LAB_TOOLCHAIN=tc,
                LAB_SHADER_IR="/x/shader-ir",
                LAB_RUNNER="/x/runner",
                LAB_RUNNER_ANDROID="/x/arm64/runner",
                LAB_GLSLANG="/x/glslang",
                LAB_SPIRV_VAL="/x/spirv-val",
            )
            self.assertEqual(p["SHADER_IR"], Path("/x/shader-ir"), tc)
            self.assertEqual(p["RUNNER"], Path("/x/runner"), tc)
            self.assertEqual(p["RUNNER_ANDROID"], Path("/x/arm64/runner"), tc)
            self.assertEqual(p["GLSLANG"], Path("/x/glslang"), tc)
            self.assertEqual(p["SPIRV_VAL"], Path("/x/spirv-val"), tc)

    def test_lab_root_and_igl_dir_overrides(self):
        p = resolve(LAB_ROOT="/data/lab", LAB_IGL_DIR="/src/igl")
        self.assertEqual(p["LAB"], Path("/data/lab"))
        self.assertEqual(p["SHADERS"], Path("/data/lab/shaders"))
        self.assertEqual(p["RUNNER"], LAB / f"runner/build/shaderlab-runner{EXE}")
        self.assertEqual(
            p["GLSLANG"],
            Path(
                f"/src/igl/third-party/deps/src/glslang/build/StandAlone/glslang{EXE}"
            ),
        )

    def test_data_root_does_not_relocate_source_tools(self):
        p = resolve(LAB_ROOT="/data/lab")
        self.assertEqual(p["LAB"], Path("/data/lab"))
        self.assertEqual(p["SHADERS"], Path("/data/lab/shaders"))
        self.assertEqual(p["SOURCE_ROOT"], LAB.parent)
        self.assertEqual(p["IGL"], LAB.parent.parent / "igl")
        self.assertEqual(p["RUNNER"], LAB / f"runner/build/shaderlab-runner{EXE}")
        self.assertEqual(
            p["RUNNER_ANDROID"], LAB / "runner/build-android/shaderlab-runner"
        )
        self.assertEqual(
            p["SHADER_IR"], LAB / f"crates/shader-ir/target/release/shader-ir{EXE}"
        )

    def test_relative_directory_roots_are_absolute(self):
        p = resolve(
            LAB_ROOT="lab", LAB_OUT="out", LAB_IGL_DIR="../igl", LAB_TOOL_DIR="bin"
        )
        self.assertEqual(p["LAB"], IMPORT_TOOLS / "lab")
        self.assertEqual(p["OUT"], IMPORT_TOOLS / "out")
        self.assertEqual(p["IGL"], Path(os.path.abspath(IMPORT_TOOLS / "../igl")))
        self.assertEqual(p["SHADERS"], IMPORT_TOOLS / "lab/shaders")
        self.assertEqual(p["SOURCE_ROOT"], LAB.parent)
        self.assertEqual(p["RUNNER"], LAB / f"runner/build/shaderlab-runner{EXE}")
        buck = resolve(
            LAB_TOOLCHAIN="buck", LAB_TOOL_DIR="bin", LAB_RUNNER="custom-runner"
        )
        self.assertEqual(buck["SPIRV_VAL"], IMPORT_TOOLS / f"bin/spirv-val{EXE}")
        self.assertEqual(buck["RUNNER"], Path("custom-runner"))

    def test_project_paths_share_the_data_project_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lab = root / "lab"
            lab.mkdir()
            (lab / "project.toml").write_text(
                '[project]\ninputs = "images"\nbudgets = "lab/custom-budgets.toml"\n'
                'shaders = ["extra-shaders"]\n'
            )
            p = resolve(LAB_ROOT=str(lab))
            self.assertEqual(p["INPUT_IMAGES"], root / "images")
            self.assertEqual(p["BUDGETS"], lab / "custom-budgets.toml")
            self.assertEqual(p["SOURCE_ROOT"], LAB.parent)

    def test_run_hands_children_the_resolved_spirv_val(self):
        # shader-ir validates through LAB_SPIRV_VAL, so it must match the spirv-val labtool uses.
        tool_dir = Path("/opt/buck-resources/bin")
        self.assertEqual(
            child_env(
                "LAB_SPIRV_VAL", LAB_TOOLCHAIN="buck", LAB_TOOL_DIR=str(tool_dir)
            ),
            str(tool_dir / f"spirv-val{EXE}"),
        )
        self.assertEqual(
            child_env("LAB_SPIRV_VAL", LAB_SPIRV_VAL="/x/spirv-val"), "/x/spirv-val"
        )

    def test_unknown_toolchain_is_rejected(self):
        with self.assertRaises(AssertionError) as cm:
            resolve(LAB_TOOLCHAIN="bazel")
        self.assertIn("LAB_TOOLCHAIN", str(cm.exception))
