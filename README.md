# shaderopt: a measurement-driven shader optimization lab

shaderopt finds faster versions of fullscreen post-processing shaders and proves them on real GPUs. It lifts the compiled SPIR-V into an editable IR, runs static analysis, exact rewrites, AI-proposed semantic rewrites and lossy transforms on it, predicts the effect of every candidate in a CPU model, and then measures the survivors on the actual devices, interleaved with the baseline, behind a fixed set of acceptance gates. The output per shader and device class is a Pareto frontier of GPU time versus image error and a list of accepted variants with evidence.

Drivers never change what a shader computes; this lab is allowed to, within a quality budget you control. That is where the wins come from: on an RTX PRO 6000 and on a Mali-G720 the accepted variants are algorithmic rewrites (fewer texture fetches) and, on mobile only, precision demotion; every exact compiler-style rewrite measured within noise because the drivers already do them. See `lab/reports/FINAL.md`.

## What is in the box

| piece | path |
|---|---|
| The brief and design | `AXIOM_SHADER_LAB.md` |
| Plugging in your own shaders, images, devices | `docs/ONBOARDING.md` |
| File formats and CLI contracts | `lab/CONTRACTS.md` |
| Headless GPU runner (C++/IGL, desktop Vulkan and Android arm64) | `lab/runner/` |
| Shader IR, interpreter, analyses, transforms (Rust) | `lab/crates/shader-ir/` |
| Orchestration CLI | `lab/lab` (Python, `lab/tools/labtool/`) |
| Shader corpus, scenarios, budgets, hypotheses | `lab/shaders/`, `lab/scenarios/`, `lab/budgets.toml`, `lab/hypotheses/` |
| Reports and the results log | `lab/reports/`, `lab/results.jsonl` |
| How to reproduce every accepted result | `VERIFY.md` |

## Quick start (desktop, Linux, NVIDIA or any Vulkan 1.3 GPU)

Prerequisites: a Vulkan driver, `cmake`, `ninja`, a C++20 compiler, Rust (`cargo`), Python 3.12 with `uv`, and Meta IGL cloned next to this repo (`../igl`, pinned in `lab/TOOLS.md`; elsewhere set `LAB_IGL_DIR` and `IGL_DIR`) with its dependencies deployed (`python3 deploy_deps.py` inside IGL). IGL's dependency bootstrap vendors glslang, SPIRV-Tools, SPIRV-Cross and SPIRV-Reflect; the lab builds them from that tree (`lab/TOOLS.md` has the exact paths and versions).

```bash
uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python numpy imageio opencv-python-headless OpenEXR flip-evaluator toml
(cd lab/runner && cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release && ninja -C build)
(cd lab/crates/shader-ir && cargo build --release)
./lab/lab build            # compile + validate the shader corpus with the pinned glslang
./lab/lab verify           # runner smoke test + round trip of every shader
./lab/lab aa bloom_hdr_gradient   # A/A noise floor for this device and session
./lab/lab baseline         # baseline timings and images for every scenario
./lab/lab classify         # rate, sinks, ranges, sensitivity, pass graph  -> lab/reports/<shader>.classification.md
./lab/lab hypo             # measure every hypothesis in lab/hypotheses     -> lab/reports/<shader>.md
./lab/lab demote           # precision demotion sets (relaxed / explicit f16)
./lab/lab search           # composed edit-op search, predicted then measured
./lab/lab report           # per-shader Pareto frontier, accepted and rejected
```

Tool locations: by default the lab expects IGL next to this repo and uses its own build outputs. Every path can be overridden through the environment, which is how other checkouts, Windows hosts and the Buck build plug in:

| Variable | Overrides | Default |
|---|---|---|
| `LAB_TOOLCHAIN` | where binaries come from | `oss` (this tree + IGL's vendored tools); `buck` reads them from `LAB_TOOL_DIR` |
| `LAB_TOOL_DIR` | Buck resource directory (`buck` only) | `lab/tools/labtool/bin` |
| `LAB_ROOT` | read-only lab inputs: shaders, scenarios, budgets and hypotheses | `lab/` |
| `LAB_OUT` | generated builds, inputs, variants, analysis, reports and results | `LAB_ROOT` (preserves the OSS layout) |
| `LAB_IGL_DIR` | IGL checkout | `../igl` next to this repo |
| `LAB_GLSLANG`, `LAB_SPIRV_VAL`, `LAB_SPIRV_OPT`, `LAB_SPIRV_DIS`, `LAB_SPIRV_CROSS` | pinned tools | IGL's vendored builds (`lab/TOOLS.md`) |
| `LAB_RUNNER`, `LAB_RUNNER_ANDROID`, `LAB_SHADER_IR` | lab binaries | `lab/runner/build/`, `lab/runner/build-android/`, `lab/crates/shader-ir/target/release/` |
| `LAB_ADB` | adb | `~/Android/platform-tools/adb` |
| `LAB_PYTHON` | Python for the runner selftest | `.venv/bin/python` |
| `LAB_SELFTEST_OUT` | writable runner selftest workspace | `lab/runner/build/selftest` |
| `LAB_SOURCE_REVISION`, `LAB_IGL_REVISION` | source revisions for packaged builds without a checkout | discovered from Git or Sapling when a checkout is available |

Directory overrides (`LAB_ROOT`, `LAB_OUT`, `LAB_IGL_DIR`, `LAB_TOOL_DIR`) are made absolute relative to the caller's working directory. Changing `LAB_ROOT` selects data only: source build defaults, the sibling IGL checkout and code-revision discovery stay anchored to the source checkout. Explicit executable overrides are preserved as supplied. Relative shader, image and budget paths in `project.toml` use the data project's root (the parent of `LAB_ROOT`).

`IGL_DIR` (environment or `-DIGL_DIR=`) does the same for the runner's CMake build and `build-android.sh`. The `shader-ir` integration tests and `lab/runner/selftest/run_selftest.sh` read the same `LAB_*` variables, and every `tools` block in `results.jsonl` and the build manifest records the toolchain in use. `python3 -m unittest discover -s lab/tools/tests` checks the resolution.

Android: `./lab/lab android devices`, `./lab/lab android push`, then add `--android SERIAL --inflight 3 --iterations 32 --warmup 20` to any command above. `docs/ONBOARDING.md` has the device setup.

## How a variant is judged

Every variant is compiled to SPIR-V, validated, predicted in the CPU model against the original shader on every scenario (train and holdout), then measured on the device interleaved with the baseline (B, V, B, V). It is accepted for a device class only if all gates hold: validation passes and adds no new messages; quality on every judged output is within the effective tolerance on train and holdout; the speedup exceeds max(2%, the session's A/A noise floor, the budget's minimum) with a bootstrap 95% CI excluding zero. With no tolerance configured only exact rewrites and within-noise variants pass. Nothing is ever applied to your app by the lab; accepted variants are proposals with evidence.

## Status

Desktop (RTX PRO 6000, driver 580) and one Android device class (Samsung Tab S10 Ultra, Mali-G720) are measured; see `lab/reports/`. iOS is designed but unbuilt. axiom-compute integration is through a guardian process (`lab/AXIOM_REQUESTS.md`). The lab uses the rspirv data representation rather than a second IR; direct typed integration requires aligning crate versions. This import uses rspirv 0.13 and does not change axiom-compute.

## License

See `LICENSE`. Third-party headers under `lab/runner/third_party/` keep their own licenses (toml++ MIT, nlohmann/json MIT).
