"""M3 precision demotion: single sites and greedy cumulative sets, relaxed and explicit f16, measured per device."""

from __future__ import annotations

import json
from pathlib import Path

from .jobs import TARGET as _TARGET


def _mobile() -> bool:
    """On mobile every scenario, holdout included, gets the full round count: paired rounds are the only estimator that survives DVFS drift."""
    return bool(_TARGET.get("android"))


import numpy as np

from .classify import _eval, _pass_inputs
from .experiment import (
    budgets,
    evaluate_gates,
    measure_variant,
    record,
    scenarios_for_shader,
    write_variant,
)
from .formats import quantize
from .jobs import gen_inputs, make_job, run_job
from .metrics import flip_metrics, kind_for
from .paths import OUT, require, run, SHADER_IR, SPV_DIR, variant_path
from .report import write_shader_report


def predict_variant(shader: str, variant_spv: Path, device=None) -> dict:
    """Evaluate the transformed module itself in the CPU f32 model against the baseline module on the first train scenario.
    This captures operand/constant conversions that the per-site `--f16-sites` model does not."""
    sc = scenarios_for_shader(shader, "train")[0]
    jd = make_job(sc, "baseline", samples=1, iterations=1, warmup=0, tag="demote_pred")
    res, _ = run_job(jd, sc, "baseline", device=device)
    inputs = gen_inputs(sc)
    out = {}
    for p in sc.passes:
        if p.shader != shader:
            continue
        w, h = sc.pass_size(p)
        sm = _pass_inputs(sc, p, res, inputs)
        a = variant_spv.parent / "pred_base.npy"
        b = variant_spv.parent / "pred_var.npy"
        _eval(
            SPV_DIR / f"{shader}.spv",
            w,
            h,
            sm,
            p.uniforms,
            a,
            [],
            nearest=(p.sampler == "nearest"),
        )
        _eval(
            variant_spv, w, h, sm, p.uniforms, b, [], nearest=(p.sampler == "nearest")
        )
        kind = kind_for(p.name, p.format, budgets())
        out[p.name] = flip_metrics(
            quantize(p.format, np.load(a)), quantize(p.format, np.load(b)), kind
        )
        a.unlink()
        b.unlink()
    return out


ANALYSIS = OUT / "analysis"


def tolerance_for(
    shader: str, pass_name: str, fmt: str, bud: dict
) -> tuple[dict | None, str]:
    """Effective tolerance via the precedence chain (site/shader annotations not yet supported): budgets.toml -> pipeline default."""
    if not bud.get("pipeline", {}).get("allow_lossy", False):
        return None, "none"
    kind = kind_for(pass_name, fmt, bud)
    t = dict(bud.get("defaults", {}).get(kind, {}))
    t.update(bud.get("targets", {}).get(pass_name, {}))
    t["min_speedup"] = bud["pipeline"].get("min_speedup", 0.0)
    return t, "budgets"


def demote_variant(
    shader: str, sites: list[int], mode: str, vid: str
) -> tuple[Path, list]:
    d = variant_path(shader, vid)
    d.mkdir(parents=True, exist_ok=True)
    out = d / f"{shader}.spv"
    ops = d / "ops.json"
    cmd = [
        SHADER_IR,
        "demote",
        "--spv",
        SPV_DIR / f"{shader}.spv",
        "--out",
        out,
        "--sites",
        ",".join(map(str, sites)),
        "--mode",
        mode,
        "--ops",
        ops,
    ]
    if mode == "f16":
        cmd.append("--group-converts")
    r = run(cmd)
    if r.returncode != 0:
        raise RuntimeError(
            f"demote failed ({shader} {mode} {len(sites)} sites): {r.stdout}{r.stderr}".strip()
        )
    return out, json.loads(ops.read_text())


def rejected_sites(shader: str, sites: list[int], mode: str) -> set[int]:
    """Probe: ask demote for all sites and collect the ids it rejects (interface loads, image ops, call results...)."""
    import re
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        cmd = [
            SHADER_IR,
            "demote",
            "--spv",
            SPV_DIR / f"{shader}.spv",
            "--out",
            Path(td) / "o.spv",
            "--sites",
            ",".join(map(str, sites)),
            "--mode",
            mode,
            "--ops",
            Path(td) / "o.json",
        ]
        r = run(cmd)
    if r.returncode == 0:
        return set()
    return {int(m) for m in re.findall(r"^\s+%(\d+):", r.stdout + r.stderr, flags=re.M)}


def close_variable_loads(
    shader: str,
    sites: list[int],
    universe: set[int],
    mode: str,
    spv: Path | None = None,
) -> list[int]:
    """The f16 transform demotes a Function variable only if EVERY load of it is listed. Iterate: add the missing loads
    when they are candidates, otherwise drop the offending site."""
    import re
    import tempfile

    sites = list(sites)
    for _ in range(8):
        if not sites:
            return sites
        with tempfile.TemporaryDirectory() as td:
            r = run(
                [
                    SHADER_IR,
                    "demote",
                    "--spv",
                    spv or (SPV_DIR / f"{shader}.spv"),
                    "--out",
                    Path(td) / "o.spv",
                    "--sites",
                    ",".join(map(str, sites)),
                    "--mode",
                    mode,
                    "--ops",
                    Path(td) / "o.json",
                ]
            )
        if r.returncode == 0:
            return sites
        msg = r.stdout + r.stderr
        changed = False
        for site, loads in re.findall(
            r"^\s+%(\d+): variable %\d+ \(\"[^\"]*\"\): loads ([^:]*?) are not listed",
            msg,
            flags=re.M,
        ):
            missing = [int(x) for x in re.findall(r"%(\d+)", loads)]
            if all(m in universe for m in missing):
                for m in missing:
                    if m not in sites:
                        sites.append(m)
                        changed = True
            else:
                if int(site) in sites:
                    sites.remove(int(site))
                    changed = True
        for site in re.findall(r"^\s+%(\d+): (?!variable)", msg, flags=re.M):
            if int(site) in sites:
                sites.remove(int(site))
                changed = True
        if not changed:
            return []
    return sites


def demote(
    shader: str,
    rounds: int = 2,
    samples: int = 20,
    singles: int = 6,
    modes=("f16", "relaxed"),
    device=None,
) -> dict:
    require(SHADER_IR, "shader-ir")
    an = json.loads((ANALYSIS / f"{shader}.json").read_text())
    sens = {k: v for k, v in an["sensitivity"].items() if k != "all"}
    if not sens:
        raise SystemExit(f"no sensitivity data for {shader}; run lab classify first")
    ranked = sorted(
        sens.items(), key=lambda kv: (kv[1]["flip_p99"], kv[1]["flip_mean"])
    )
    # drop the sites the f16 transform cannot demote (interface loads, image results, call results, pointer-param loads)
    rej = rejected_sites(shader, [int(k) for k, _ in ranked], "f16")
    ranked = [(k, v) for k, v in ranked if int(k) not in rej]
    if not ranked:
        raise SystemExit(f"{shader}: no demotable candidate sites")
    bud = budgets()
    ctx = an["sensitivity_context"]
    tol, tol_src = tolerance_for(shader, ctx["pass"], ctx["format"], bud)
    p99_budget = (tol or {}).get("p99_max", 0.05)
    sets = {}
    zero = [int(k) for k, v in ranked if v["flip_p99"] == 0.0 and v["flip_mean"] == 0.0]
    if zero:
        sets["zero"] = zero
    for frac, name in ((0.25, "q4"), (0.5, "q2"), (1.0, "q1")):
        s = [int(k) for k, v in ranked if v["flip_p99"] <= p99_budget * frac]
        if s and s not in sets.values():
            sets[name] = s
    allc = [int(k) for k, _ in ranked]
    if allc not in sets.values():
        sets["all"] = allc
    for k, _ in ranked[:singles]:
        sets[f"s{k}"] = [int(k)]
    results = []
    scs_train = scenarios_for_shader(shader, "train")
    scs_hold = scenarios_for_shader(shader, "holdout")
    for mode in modes:
        for name, sites in sets.items():
            if mode == "relaxed" and name.startswith("s"):
                continue  # single-site RelaxedPrecision is not worth GPU time on desktop
            vid = f"demote_{mode}_{name}"
            universe = {int(k) for k, _ in ranked}
            sites = close_variable_loads(shader, sites, universe, mode)
            if not sites:
                results.append(
                    {
                        "variant_id": vid,
                        "mode": mode,
                        "set": name,
                        "sites": [],
                        "error": "no demotable sites after closing variable loads",
                    }
                )
                continue
            try:
                spv, ops = demote_variant(shader, sites, mode, vid)
            except RuntimeError as e:
                results.append(
                    {
                        "variant_id": vid,
                        "mode": mode,
                        "set": name,
                        "sites": sites,
                        "error": str(e)[:400],
                    }
                )
                continue
            pred = {
                "flip_p99": max(sens[str(s)]["flip_p99"] for s in sites),
                "flip_mean_max_site": max(sens[str(s)]["flip_mean"] for s in sites),
            }
            if mode == "f16":
                pm = predict_variant(shader, spv, device=device)
                pred["module_flip_p99"] = max(v["flip_p99"] for v in pm.values())
                pred["module_flip_mean"] = max(v["flip_mean"] for v in pm.values())
            write_variant(
                shader,
                vid,
                spv,
                ops,
                extra={"mode": mode, "set": name, "sites": sites, "predicted": pred},
            )
            entry = {
                "variant_id": vid,
                "mode": mode,
                "set": name,
                "sites": sites,
                "n_sites": len(sites),
                "predicted": pred,
                "ops": len(ops),
                "runs": [],
            }
            for sc in scs_train + scs_hold:
                m = measure_variant(
                    shader,
                    vid,
                    sc,
                    rounds=rounds if (sc.split == "train" or _mobile()) else 1,
                    samples=samples,
                    device=device,
                )
                if not m.get("ok"):
                    entry["runs"].append({"scenario": sc.name, "error": m.get("error")})
                    continue
                g_strict = evaluate_gates(m, shader, sc, None)
                g_bud = evaluate_gates(m, shader, sc, tol)
                record(
                    m,
                    g_bud,
                    ops,
                    tol_src,
                    tol,
                    extra={
                        "mode": mode,
                        "set": name,
                        "sites": sites,
                        "gates_strict": g_strict,
                        "predicted": pred,
                    },
                )
                entry["runs"].append(
                    {
                        "scenario": sc.name,
                        "split": sc.split,
                        "gates": g_bud,
                        "gates_strict": g_strict,
                        "timing": {
                            k: v for k, v in m["timing"].items() if v["touched"]
                        },
                        "metrics": m["metrics"],
                    }
                )
            results.append(entry)
    out = {
        "shader": shader,
        "tolerance": tol,
        "tolerance_source": tol_src,
        "sets": sets,
        "rejected_sites": sorted(rej),
        "results": results,
    }
    ANALYSIS.mkdir(parents=True, exist_ok=True)
    (ANALYSIS / f"{shader}.demote.json").write_text(json.dumps(out, indent=1))
    write_shader_report(shader)
    return out
