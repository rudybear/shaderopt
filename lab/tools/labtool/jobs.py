from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import numpy as np

from .build import baseline_spv
from .formats import LDR_FORMATS, quantize
from .generators import generate
from .images import to_exr, to_png
from .paths import (
    INPUTS_DIR,
    JOBS_DIR,
    output_path,
    path_component,
    require,
    RESULTS_DIR,
    run,
    RUNNER,
    tool_versions,
    VARIANTS,
)
from .scenarios import Scenario


def input_npy_name(inp: dict) -> str:
    """Cache file name of an input: the format is part of the name unless it is the RGBA32F default, so caches
    written before per-input formats existed (and inputs whose format changes) never collide."""
    name = path_component(inp["name"])
    fmt = inp.get("format", "RGBA32F")
    return f"{name}.npy" if fmt == "RGBA32F" else f"{name}.{fmt}.npy"


# ---- execution target: set once from the CLI (--android/--inflight/--iterations/--warmup); every driver inherits it ----
TARGET = {"android": None, "inflight": 3, "iterations": 8, "warmup": 5}


def set_target(
    android: str | None = None,
    inflight: int | None = None,
    iterations: int | None = None,
    warmup: int | None = None,
) -> None:
    if android is not None:
        TARGET["android"] = android
    if inflight is not None:
        TARGET["inflight"] = int(inflight)
    if iterations is not None:
        TARGET["iterations"] = int(iterations)
    if warmup is not None:
        TARGET["warmup"] = int(warmup)


def ran_on_android(res: dict) -> bool:
    """Whether run_job routed this result through adb: it records the effective serial (argument or TARGET) as `_android`."""
    return bool(res.get("_android"))


def gen_inputs(sc: Scenario, force: bool = False) -> dict[str, Path]:
    """Generates (or loads) every input of the scenario and saves it as float32 .npy, quantized to the input's
    declared format (formats.quantize), so the CPU model and the GPU upload see identical values."""
    out = {}
    name = path_component(sc.name)
    d = output_path(INPUTS_DIR, name)
    d.mkdir(parents=True, exist_ok=True)
    for inp in sc.inputs:
        p = output_path(INPUTS_DIR, name, input_npy_name(inp))
        if force or not p.exists():
            if "file" in inp and inp["file"].startswith("__extra__/"):
                continue  # supplied by make_job(extra_inputs=...)
            if "file" in inp:
                from .paths import INPUT_IMAGES

                cand = Path(inp["file"]).expanduser()
                src = (
                    cand
                    if cand.is_absolute()
                    else (
                        (INPUT_IMAGES / cand)
                        if INPUT_IMAGES and (INPUT_IMAGES / cand).exists()
                        else (sc.path.parent / cand)
                    ).resolve()
                )
                if src.suffix.lower() in (
                    ".png",
                    ".jpg",
                    ".jpeg",
                    ".exr",
                    ".hdr",
                    ".tif",
                    ".tiff",
                ):
                    import imageio.v3 as iio

                    raw = iio.imread(src)
                    img = np.asarray(raw).astype(np.float32)
                    if raw.dtype == np.uint8:
                        img /= 255.0
                    elif raw.dtype == np.uint16:
                        img /= 65535.0
                    if img.ndim == 2:
                        img = np.stack([img, img, img, np.ones_like(img)], -1)
                    if img.shape[-1] == 3:
                        img = np.concatenate([img, np.ones_like(img[..., :1])], -1)
                    if inp.get("srgb", src.suffix.lower() in (".png", ".jpg", ".jpeg")):
                        from .formats import srgb_decode

                        img[..., :3] = srgb_decode(img[..., :3])
                    if img.shape[:2] != (sc.height, sc.width):
                        import cv2  # @manual=fbsource//third-party/pypi/opencv-python-headless:opencv-python-headless

                        img = cv2.resize(
                            img, (sc.width, sc.height), interpolation=cv2.INTER_AREA
                        ).astype(np.float32)
                    img = np.ascontiguousarray(img[..., :4])
                else:
                    img = np.load(src).astype(np.float32)
                if img.shape[:2] != (sc.height, sc.width):
                    raise SystemExit(
                        f"input {src} is {img.shape[:2]}, scenario is {(sc.height, sc.width)}"
                    )
            else:
                img = generate(
                    inp["generator"],
                    sc.width,
                    sc.height,
                    int(inp.get("seed", 0)),
                    inp.get("params", {}),
                )
            np.save(p, quantize(inp.get("format", "RGBA32F"), img))
        out[inp["name"]] = p
    return out


def scenario_toml(sc: Scenario) -> str:
    import toml

    d = {
        "scenario": {
            "name": sc.name,
            "split": sc.split,
            "width": sc.width,
            "height": sc.height,
        },
        "inputs": [{**i, "format": i.get("format", "RGBA32F")} for i in sc.inputs],
        "passes": [
            {
                "name": p.name,
                "shader": p.shader,
                "samplers": p.samplers,
                "uniforms": p.uniforms,
                "output": {"format": p.format, "scale": p.scale},
                "load": p.load,
                "store": p.store,
                "sampler": p.sampler,
            }
            for p in sc.passes
        ],
        "quality": {"outputs": sc.quality_outputs},
    }
    return toml.dumps(d)


def variant_spv(shader: str, variant_id: str) -> Path:
    path_component(shader)
    path_component(variant_id)
    if variant_id == "baseline":
        return baseline_spv(shader)
    p = VARIANTS / shader / variant_id / f"{shader}.spv"
    if not p.exists():
        raise SystemExit(f"variant spv not found: {p}")
    return p


def make_job(
    sc: Scenario,
    variant_id: str = "baseline",
    per_pass_variant: dict | None = None,
    samples: int = 30,
    iterations: int | None = None,
    warmup: int | None = None,
    readback: str = "last",
    tag: str | None = None,
    extra_inputs: dict | None = None,
    inflight: int | None = None,
) -> Path:
    """per_pass_variant maps pass name -> variant id (default: variant_id for every pass whose shader has it, else baseline).
    iterations/warmup/inflight default to the execution TARGET (set from the CLI) so every driver measures the same way."""
    iterations = TARGET["iterations"] if iterations is None else iterations
    warmup = TARGET["warmup"] if warmup is None else warmup
    inflight = TARGET["inflight"] if inflight is None else inflight
    name = path_component(sc.name)
    path_component(variant_id)
    jid = path_component(tag or variant_id)
    for p in sc.passes:
        path_component(p.name)
        path_component(p.shader)
    for vid in (per_pass_variant or {}).values():
        path_component(vid)
    for inp in sc.inputs:
        path_component(inp["name"])
    for key in extra_inputs or {}:
        path_component(key)
    jd = output_path(JOBS_DIR, name, jid)
    inputs = gen_inputs(sc)
    if jd.exists():
        shutil.rmtree(jd)
    (jd / "spv").mkdir(parents=True)
    (jd / "inputs").mkdir()
    passes = {}
    for p in sc.passes:
        vid = (per_pass_variant or {}).get(p.name, variant_id)
        if vid != "baseline" and not (VARIANTS / p.shader / vid).exists():
            vid = "baseline"
        src = variant_spv(p.shader, vid)
        dst = jd / "spv" / f"{p.name}.spv"
        shutil.copyfile(src, dst)
        passes[p.name] = f"spv/{p.name}.spv"
    ins = {}
    for name, p in inputs.items():
        dst = jd / "inputs" / f"{name}.npy"
        os.symlink(p.resolve(), dst)
        ins[name] = f"inputs/{name}.npy"
    for name, arr in (extra_inputs or {}).items():
        dst = jd / "inputs" / f"{name}.npy"
        np.save(dst, np.asarray(arr, dtype=np.float32))
        ins[name] = f"inputs/{name}.npy"
    # Always serialize the Scenario object we were given: derived scenarios (formats, resolution, extra inputs) must reach the runner.
    (jd / "scenario.toml").write_text(scenario_toml(sc))
    job = {
        "schema": 1,
        "scenario": "scenario.toml",
        "variant_id": variant_id,
        "passes": passes,
        "inputs": ins,
        "samples": samples,
        "iterations": iterations,
        "warmup": warmup,
        "inflight": inflight,
        "readback": readback,
    }
    (jd / "job.json").write_text(json.dumps(job, indent=2))
    return jd


def run_job(
    job_dir: Path,
    sc: Scenario,
    variant_id: str,
    out_dir: Path | None = None,
    device: int | None = None,
    android: str | None = None,
) -> tuple[dict, Path]:
    """Run a job bundle on the desktop runner, or on an Android device (adb serial) through labtool.android."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = out_dir or output_path(
        RESULTS_DIR, path_component(sc.name), path_component(variant_id), stamp
    )
    out.mkdir(parents=True, exist_ok=True)
    if android is None:
        android = TARGET["android"]
    if android:
        from .android import run_job_android

        r = run_job_android(job_dir, out, android, device_index=device)
    else:
        require(RUNNER, "runner binary (build lab/runner first)")
        cmd = [RUNNER, "--job", job_dir / "job.json", "--out", out]
        if device is not None:
            cmd += ["--device", str(device)]
        r = run(cmd)
    (out / "runner.stdout").write_text(r.stdout)
    (out / "runner.stderr").write_text(r.stderr)
    rj = out / "result.json"
    if not rj.exists():
        raise SystemExit(
            f"runner produced no result.json (exit {r.returncode}); see {out}/runner.stderr"
        )
    res = json.loads(rj.read_text())
    res["_dir"] = str(out)
    res["_tools"] = tool_versions()
    if android:
        res["_android"] = android
    if res.get("ok"):
        for pname, rel in res.get("images", {}).items():
            img = np.load(out / rel)
            fmt = next(p.format for p in sc.passes if p.name == pname)
            to_png(img, out / f"{pname}.png", hdr=fmt not in LDR_FORMATS)
            if os.environ.get("LAB_WRITE_EXR"):
                try:
                    to_exr(img, out / f"{pname}.exr")
                except Exception as e:  # EXR is for humans; never fail a run on it
                    (out / f"{pname}.exr.error").write_text(str(e))
    return res, out


def drop_images(*results: dict) -> None:
    """Delete the raw image dumps of finished runs (they are reproducible and 33 MB each at 1080p); PNGs stay."""
    for res in results:
        d = Path(res.get("_dir", ""))
        if d.is_dir():
            for f in list(d.glob("*.npy")) + list(d.glob("*.exr")):
                f.unlink(missing_ok=True)


def load_result_images(res: dict) -> dict[str, np.ndarray]:
    d = Path(res["_dir"])
    return {k: np.load(d / v) for k, v in res.get("images", {}).items()}
