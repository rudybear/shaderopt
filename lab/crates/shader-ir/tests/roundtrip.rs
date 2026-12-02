//! M1 gate: load + re-assemble reproduces the body word for word.

mod common;

use shader_ir::lift::Lifted;
use shader_ir::lift::roundtrip;
use shader_ir::passes;

fn check(words: &[u32], what: &str) {
    let (lifted, out, rt) = roundtrip(words).unwrap();
    assert!(
        rt.body_identical,
        "{what}: body differs at word {:?}",
        rt.first_diff_word
    );
    assert_eq!(rt.words_in, rt.words_out, "{what}: length");
    // Only the generator word may differ.
    for i in [0usize, 1, 3, 4] {
        assert_eq!(rt.header_in[i], rt.header_out[i], "{what}: header word {i}");
    }
    let diff = rt.header_diff();
    assert!(diff.len() <= 1, "{what}: header diff {diff:?}");
    if let Some(d) = diff.first() {
        assert!(d.starts_with("header word 2 (generator)"), "{what}: {d}");
    }
    // Re-analysis of a re-loaded module is stable.
    let again = Lifted::load(&out).unwrap();
    assert_eq!(again.assemble(), out, "{what}: second round trip");
    assert_eq!(again.opcode_histogram(), lifted.opcode_histogram());
    if let Some(ok) = common::validate(&out) {
        assert!(ok, "{what}: spirv-val rejected the re-assembled module");
    }
}

#[test]
fn fixture_roundtrip() {
    for strip in [false, true] {
        let Some(words) = common::compile_file(&common::fixture(), strip) else {
            return;
        };
        check(&words, &format!("tonemap.frag strip={strip}"));
    }
}

#[test]
fn corpus_roundtrip() {
    let dir = common::corpus_dir();
    if !dir.is_dir() {
        eprintln!("SKIP: no corpus directory {}", dir.display());
        return;
    }
    let mut n = 0;
    let mut entries: Vec<_> = std::fs::read_dir(dir)
        .unwrap()
        .filter_map(|e| e.ok())
        .map(|e| e.path())
        .collect();
    entries.sort();
    for p in entries {
        if p.extension().is_some_and(|e| e == "frag") {
            let Some(words) = common::compile_file(&p, true) else {
                return;
            };
            check(&words, &p.display().to_string());
            n += 1;
        }
    }
    eprintln!("corpus: {n} shaders round-tripped");
}

#[test]
fn validate_accepts_valid_and_reports_spirv_val_diagnostic() {
    let Some(words) = common::compile_file(&common::fixture(), false) else {
        return;
    };
    let spirv_val = common::spirv_val();
    if !spirv_val.is_file() {
        eprintln!("SKIP: spirv-val not found at {}", spirv_val.display());
        return;
    }
    passes::validate_with(&spirv_val, &words)
        .unwrap_or_else(|e| panic!("tonemap.frag rejected: {e:#}"));
    // Header word 3 is the id bound; 1 is below every id the module uses.
    let mut bad = words;
    bad[3] = 1;
    let msg = format!("{:#}", passes::validate_with(&spirv_val, &bad).unwrap_err());
    assert!(
        msg.starts_with("spirv-val: ") && msg.contains("must be less than the ID bound"),
        "{msg}"
    );
}

#[test]
fn validate_names_a_missing_validator() {
    let missing = common::tmp_dir().join("no-such-spirv-val");
    let header = [spirv::MAGIC_NUMBER, 0x0001_0000, 0, 1, 0];
    let msg = format!(
        "{:#}",
        passes::validate_with(&missing, &header).unwrap_err()
    );
    assert!(
        msg.contains("no-such-spirv-val") && msg.contains("LAB_SPIRV_VAL"),
        "{msg}"
    );
}

#[test]
fn header_diff_is_reported() {
    let Some(words) = common::compile_file(&common::fixture(), true) else {
        return;
    };
    let (_, _, rt) = roundtrip(&words).unwrap();
    assert_eq!(rt.header_in[2], 0x8000b, "glslang generator magic");
    assert_eq!(
        rt.header_diff(),
        vec!["header word 2 (generator): 0x8000b -> 0xf0000".to_string()]
    );
}
