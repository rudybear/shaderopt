//! Shared helpers for the integration tests: compile GLSL with the pinned glslang, skip when
//! the tools are missing.

#![allow(dead_code)]

use std::path::Path;
use std::path::PathBuf;
use std::process::Command;

use shader_ir::interp::EvalConfig;
use shader_ir::interp::EvalOutput;
use shader_ir::interp::Filter;
use shader_ir::interp::Mode;
use shader_ir::interp::SamplerSpec;
use shader_ir::interp::{self};
use shader_ir::lift::Lifted;
use shader_ir::npy::Image;

/// `var` from the environment when set, else `default`. The variables are the ones labtool reads (paths.py).
fn env_path(var: &str, default: PathBuf) -> PathBuf {
    std::env::var_os(var).map(PathBuf::from).unwrap_or(default)
}

/// The CLI's runtime path under Buck, or Cargo's compile-time executable path.
pub fn shader_ir_binary() -> PathBuf {
    std::env::var_os("CARGO_BIN_EXE_shader-ir")
        .map(PathBuf::from)
        .or_else(|| option_env!("CARGO_BIN_EXE_shader-ir").map(PathBuf::from))
        .expect("shader-ir tests require CARGO_BIN_EXE_shader-ir")
}

/// The tonemap test shader: SHADER_IR_FIXTURE (set by Buck), else this crate's `fixtures/`.
pub fn fixture() -> PathBuf {
    env_path(
        "SHADER_IR_FIXTURE",
        Path::new(env!("CARGO_MANIFEST_DIR")).join("fixtures/tonemap.frag"),
    )
}

/// The lab directory (shaders, build outputs): LAB_ROOT, else two levels above this crate.
pub fn lab_dir() -> PathBuf {
    env_path(
        "LAB_ROOT",
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."),
    )
}

/// IGL's vendored tool build: LAB_IGL_DIR, else IGL cloned next to this repo (lab/TOOLS.md pin).
fn glslang_build() -> PathBuf {
    env_path(
        "LAB_IGL_DIR",
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../../igl"),
    )
    .join("third-party/deps/src/glslang/build")
}

pub fn glslang() -> PathBuf {
    let exe = format!("glslang{}", std::env::consts::EXE_SUFFIX);
    env_path("LAB_GLSLANG", glslang_build().join("StandAlone").join(exe))
}

pub fn spirv_val() -> PathBuf {
    let exe = format!("spirv-val{}", std::env::consts::EXE_SUFFIX);
    env_path(
        "LAB_SPIRV_VAL",
        glslang_build().join("External/spirv-tools/tools").join(exe),
    )
}

pub fn spirv_opt() -> PathBuf {
    let exe = format!("spirv-opt{}", std::env::consts::EXE_SUFFIX);
    env_path(
        "LAB_SPIRV_OPT",
        glslang_build().join("External/spirv-tools/tools").join(exe),
    )
}

pub fn corpus_dir() -> PathBuf {
    lab_dir().join("shaders")
}

/// `lab build` output: the compiled corpus.
pub fn spv_dir() -> PathBuf {
    lab_dir().join("build/spv")
}

/// Scratch space under cargo's `CARGO_TARGET_TMPDIR`, else the system temp directory (Buck sets no
/// cargo variables).
pub fn tmp_dir() -> PathBuf {
    let base = option_env!("CARGO_TARGET_TMPDIR").map_or_else(std::env::temp_dir, PathBuf::from);
    let d = base.join(format!("t{}", std::process::id()));
    std::fs::create_dir_all(&d).unwrap();
    d
}

pub fn glslang_available() -> bool {
    if glslang().is_file() {
        true
    } else {
        eprintln!("SKIP: glslang not found at {}", glslang().display());
        false
    }
}

pub fn spirv_opt_available() -> bool {
    if spirv_opt().is_file() {
        true
    } else {
        eprintln!("SKIP: spirv-opt not found at {}", spirv_opt().display());
        false
    }
}

/// `glslang -V -o out frag` (the CONTRACTS.md compile line); panics on a compile error.
pub fn glslang_compile(frag: &Path, out: &Path) {
    let st = Command::new(glslang())
        .arg("-V")
        .arg("-o")
        .arg(out)
        .arg(frag)
        .output()
        .expect("run glslang");
    assert!(
        st.status.success(),
        "glslang failed on {}:\n{}{}",
        frag.display(),
        String::from_utf8_lossy(&st.stdout),
        String::from_utf8_lossy(&st.stderr)
    );
}

/// `spirv-opt <args> input -o out`; panics if spirv-opt fails. glslang's `-g0` and `-Os` run the same
/// SPIRV-Tools passes (`--strip-debug`, `-Os`), but only in a glslang built with its optimizer.
pub fn run_spirv_opt(input: &Path, out: &Path, args: &[&str]) {
    let st = Command::new(spirv_opt())
        .args(args)
        .arg(input)
        .arg("-o")
        .arg(out)
        .output()
        .expect("run spirv-opt");
    assert!(
        st.status.success(),
        "spirv-opt {args:?} failed on {}:\n{}{}",
        input.display(),
        String::from_utf8_lossy(&st.stdout),
        String::from_utf8_lossy(&st.stderr)
    );
}

/// Compiles a GLSL fragment shader; `strip` then removes the debug names (`spirv-opt --strip-debug`).
/// Returns `None` when a tool is absent (the caller skips), panics on a compile error.
pub fn compile_file(frag: &Path, strip: bool) -> Option<Vec<u32>> {
    if !glslang_available() || (strip && !spirv_opt_available()) {
        return None;
    }
    let stem = frag.file_stem().unwrap().to_string_lossy();
    if !strip {
        let out = tmp_dir().join(format!("{stem}.spv"));
        glslang_compile(frag, &out);
        return Some(shader_ir::read_spv(&out).unwrap());
    }
    let named = tmp_dir().join(format!("{stem}_g0_named.spv"));
    let out = tmp_dir().join(format!("{stem}_g0.spv"));
    glslang_compile(frag, &named);
    run_spirv_opt(&named, &out, &["--strip-debug"]);
    Some(shader_ir::read_spv(&out).unwrap())
}

pub fn compile_src(name: &str, src: &str, strip: bool) -> Option<Vec<u32>> {
    let p = tmp_dir().join(format!("{name}.frag"));
    std::fs::write(&p, src).unwrap();
    compile_file(&p, strip)
}

/// `passes::validate_with` this suite's spirv-val; panics on a validation error, skips when the
/// tool is missing.
pub fn assert_valid(words: &[u32]) {
    if !spirv_val().is_file() {
        eprintln!("SKIP: spirv-val not found at {}", spirv_val().display());
        return;
    }
    shader_ir::passes::validate_with(&spirv_val(), words)
        .unwrap_or_else(|e| panic!("validation failed: {e:#}"));
}

/// Runs spirv-val on words; returns None when the tool is missing.
pub fn validate(words: &[u32]) -> Option<bool> {
    if !spirv_val().is_file() {
        eprintln!("SKIP: spirv-val not found at {}", spirv_val().display());
        return None;
    }
    let p = tmp_dir().join("val.spv");
    std::fs::write(&p, shader_ir::bytes_from_words(words)).unwrap();
    let st = Command::new(spirv_val())
        .arg(&p)
        .output()
        .expect("run spirv-val");
    if !st.status.success() {
        eprintln!("spirv-val: {}", String::from_utf8_lossy(&st.stderr));
    }
    Some(st.status.success())
}

pub struct Run {
    pub cfg: EvalConfig,
}

impl Run {
    pub fn new(w: usize, h: usize, mode: Mode) -> Self {
        Run {
            cfg: EvalConfig::new(w, h, mode),
        }
    }
    pub fn uniform(mut self, name: &str, value: &str) -> Self {
        self.cfg.uniforms.push((name.into(), value.into()));
        self
    }
    pub fn sampler(mut self, name: &str, image: Image, filter: Filter) -> Self {
        self.cfg.samplers.push(SamplerSpec {
            name: name.into(),
            image,
            filter,
        });
        self
    }
    pub fn eval(self, words: &[u32]) -> anyhow::Result<EvalOutput> {
        let lifted = Lifted::load(words)?;
        interp::evaluate(&lifted, &self.cfg)
    }
    pub fn eval_ok(self, words: &[u32]) -> EvalOutput {
        self.eval(words)
            .unwrap_or_else(|e| panic!("eval failed: {e:#}"))
    }
}

pub fn px(out: &EvalOutput, x: usize, y: usize) -> [f32; 4] {
    out.outputs[&0].texel(x, y)
}

pub fn assert_close(actual: [f32; 4], expected: [f32; 4], tol: f32, what: &str) {
    for i in 0..4 {
        let (a, e) = (actual[i], expected[i]);
        assert!(
            (a - e).abs() <= tol || (a.is_nan() && e.is_nan()),
            "{what}: channel {i}: got {a}, expected {e} (tol {tol}); full {actual:?} vs {expected:?}"
        );
    }
}

/// The standard preamble for the tiny test shaders.
pub const PRELUDE: &str =
    "#version 450\nlayout(location = 0) in vec2 uv;\nlayout(location = 0) out vec4 o;\n";
