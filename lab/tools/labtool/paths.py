from __future__ import annotations

import hashlib
import os
import platform
import subprocess
from pathlib import Path, PureWindowsPath

# Toolchain resolution. Every binary can be overridden with its LAB_* environment variable. Otherwise:
#   oss  (default) the CMake/cargo build outputs in this tree and IGL's vendored tools in a sibling IGL checkout
#   buck           binaries shipped as Buck resources under LAB_TOOL_DIR (default: <labtool package>/bin)
TOOLCHAIN = os.environ.get("LAB_TOOLCHAIN", "oss")
if TOOLCHAIN not in ("oss", "buck"):
    raise SystemExit(f"LAB_TOOLCHAIN must be 'oss' or 'buck', got {TOOLCHAIN!r}")
EXE = ".exe" if os.name == "nt" else ""


def _env_path(var: str, default: Path) -> Path:
    v = os.environ.get(var)
    return Path(v).expanduser() if v else default


def _dir_env(var: str, default: Path) -> Path:
    return Path(os.path.abspath(_env_path(var, default)))


SOURCE_LAB = Path(__file__).resolve().parents[2]
SOURCE_ROOT = SOURCE_LAB.parent
LAB = _dir_env("LAB_ROOT", SOURCE_LAB)
ROOT = LAB.parent
OUT = _dir_env("LAB_OUT", LAB)
IGL = _dir_env(
    "LAB_IGL_DIR", SOURCE_ROOT.parent / "igl"
)  # IGL cloned next to this repo (lab/TOOLS.md pin)
TOOL_DIR = _dir_env("LAB_TOOL_DIR", Path(__file__).resolve().parent / "bin")


def _tool(var: str, name: str, oss_default: Path) -> Path:
    """`name` resolved through LAB_<var>, then the toolchain: an exe under TOOL_DIR (buck) or oss_default (oss)."""
    return _env_path(
        var,
        TOOL_DIR / f"{name}{EXE}"
        if TOOLCHAIN == "buck"
        else oss_default.with_name(oss_default.name + EXE),
    )


GLSLANG_BUILD = IGL / "third-party/deps/src/glslang/build"
SPIRV_TOOLS = GLSLANG_BUILD / "External/spirv-tools/tools"
GLSLANG = _tool("LAB_GLSLANG", "glslang", GLSLANG_BUILD / "StandAlone/glslang")
SPIRV_VAL = _tool("LAB_SPIRV_VAL", "spirv-val", SPIRV_TOOLS / "spirv-val")
SPIRV_OPT = _tool("LAB_SPIRV_OPT", "spirv-opt", SPIRV_TOOLS / "spirv-opt")
SPIRV_DIS = _tool("LAB_SPIRV_DIS", "spirv-dis", SPIRV_TOOLS / "spirv-dis")
SPIRV_CROSS = _tool(
    "LAB_SPIRV_CROSS",
    "spirv-cross",
    IGL / "third-party/deps/src/SPIRV-Cross/build/spirv-cross",
)
RUNNER = _tool(
    "LAB_RUNNER", "shaderlab-runner", SOURCE_LAB / "runner/build/shaderlab-runner"
)
# arm64-v8a, pushed to the device by labtool.android; always a Linux ELF, so no host .exe suffix
RUNNER_ANDROID = _env_path(
    "LAB_RUNNER_ANDROID",
    TOOL_DIR / "android-arm64/shaderlab-runner"
    if TOOLCHAIN == "buck"
    else SOURCE_LAB / "runner/build-android/shaderlab-runner",
)
SHADER_IR = _tool(
    "LAB_SHADER_IR",
    "shader-ir",
    SOURCE_LAB / "crates/shader-ir/target/release/shader-ir",
)
SHADERS = LAB / "shaders"


def _project() -> dict:
    """Optional lab/project.toml: external shader directories, an input-image directory and a budgets file."""
    import tomllib

    f = LAB / "project.toml"
    return tomllib.loads(f.read_text()).get("project", {}) if f.exists() else {}


PROJECT = _project()


def _project_path(value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else ROOT / path


SHADER_DIRS = [SHADERS] + [_project_path(d) for d in PROJECT.get("shaders", [])]
INPUT_IMAGES = _project_path(PROJECT["inputs"]) if PROJECT.get("inputs") else None
SCENARIOS = LAB / "scenarios"
VARIANTS = OUT / "variants"
BUILD = OUT / "build"
SPV_DIR = BUILD / "spv"
INPUTS_DIR = BUILD / "inputs"
JOBS_DIR = BUILD / "jobs"
RESULTS_DIR = OUT / "results"
RESULTS_JSONL = OUT / "results.jsonl"
BUDGETS = (
    _project_path(PROJECT["budgets"])
    if PROJECT.get("budgets")
    else LAB / "budgets.toml"
)


def prepare_workspace() -> None:
    for directory in (
        BUILD,
        INPUTS_DIR,
        JOBS_DIR,
        RESULTS_DIR,
        VARIANTS,
        OUT / "analysis",
        OUT / "reports",
    ):
        directory.mkdir(parents=True, exist_ok=True)


def path_component(name: str) -> str:
    if (
        not isinstance(name, str)
        or not name
        or name in (".", "..")
        or any(c in name for c in ("/", "\\", "\0"))
        or PureWindowsPath(name).drive
    ):
        raise ValueError(f"unsafe filesystem identifier: {name!r}")
    return name


def output_path(root: Path, *parts: str) -> Path:
    path = root.joinpath(*parts)
    base = root.resolve()
    resolved = path.resolve()
    if resolved == base or not resolved.is_relative_to(base):
        raise ValueError(f"output path escapes its writable root: {path}")
    return path


def variant_path(shader: str, variant_id: str) -> Path:
    return output_path(VARIANTS, path_component(shader), path_component(variant_id))


def output_file(*parts: str) -> Path:
    path = output_path(OUT, *parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd, **kw) -> subprocess.CompletedProcess:
    # shader-ir validates what it writes with LAB_SPIRV_VAL: hand it the spirv-val resolved here.
    env = {**kw.pop("env", os.environ), "LAB_SPIRV_VAL": str(SPIRV_VAL)}
    return subprocess.run(
        [str(c) for c in cmd], capture_output=True, text=True, env=env, **kw
    )


def git_commit(repo: Path) -> str:
    for command in (
        ["git", "-C", repo, "rev-parse", "HEAD"],
        ["sl", "--cwd", repo, "log", "-r", ".", "-T", "{node}"],
    ):
        try:
            r = run(command)
        except FileNotFoundError:
            continue
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return "unknown"


def tool_versions() -> dict:
    v = {}
    r = run([GLSLANG, "--version"])
    v["glslang"] = r.stdout.splitlines()[0].strip() if r.returncode == 0 else "missing"
    r = run([SPIRV_VAL, "--version"])
    v["spirv-tools"] = r.stdout.strip() if r.returncode == 0 else "missing"
    v["toolchain"] = TOOLCHAIN
    v["igl_commit"] = os.environ.get("LAB_IGL_REVISION") or git_commit(IGL)
    v["lab_commit"] = os.environ.get("LAB_SOURCE_REVISION") or git_commit(SOURCE_ROOT)
    v["runner"] = sha256_file(RUNNER)[:16] if RUNNER.exists() else "missing"
    v["runner_android"] = (
        sha256_file(RUNNER_ANDROID)[:16] if RUNNER_ANDROID.exists() else "missing"
    )
    v["shader_ir"] = sha256_file(SHADER_IR)[:16] if SHADER_IR.exists() else "missing"
    v["os"] = f"{platform.system()} {platform.release()}"
    return v


def require(p: Path, what: str):
    if not p.exists():
        raise SystemExit(f"missing {what}: {p}")
