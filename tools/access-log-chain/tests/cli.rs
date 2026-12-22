//! CLI tests through `std::process::Command` (no extra test dependencies).

use std::path::{Path, PathBuf};
use std::process::{Command, Output};

const FIXTURES: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/golden");

fn bin() -> Command {
    Command::new(env!("CARGO_BIN_EXE_access-log-chain"))
}

fn fixture(name: &str) -> String {
    format!("{FIXTURES}/{name}")
}

fn tmp(name: &str, content: &[u8]) -> PathBuf {
    let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join("cli-tests");
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join(name);
    std::fs::write(&path, content).unwrap();
    path
}

fn run(args: &[&str]) -> Output {
    bin().args(args).output().unwrap()
}

fn json(out: &Output) -> serde_json::Value {
    serde_json::from_slice(&out.stdout).unwrap()
}

fn chained_lines() -> Vec<String> {
    std::fs::read_to_string(fixture("chained.jsonl"))
        .unwrap()
        .lines()
        .map(str::to_string)
        .collect()
}

fn joined(lines: &[String]) -> Vec<u8> {
    format!("{}\n", lines.join("\n")).into_bytes()
}

#[test]
fn append_matches_golden_chain() {
    let out = run(&["append", &fixture("records.jsonl")]);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    assert_eq!(out.stdout, std::fs::read(fixture("chained.jsonl")).unwrap());
}

#[test]
fn append_reads_stdin() {
    use std::io::Write;
    use std::process::Stdio;
    let mut child = bin()
        .args(["append", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(&std::fs::read(fixture("records.jsonl")).unwrap())
        .unwrap();
    let out = child.wait_with_output().unwrap();
    assert!(out.status.success());
    assert_eq!(out.stdout, std::fs::read(fixture("chained.jsonl")).unwrap());
}

#[test]
fn manifest_matches_golden_manifest() {
    let out = run(&["manifest", &fixture("chained.jsonl")]);
    assert!(out.status.success());
    let got: serde_json::Value = serde_json::from_slice(&out.stdout).unwrap();
    let want: serde_json::Value =
        serde_json::from_slice(&std::fs::read(fixture("manifest.json")).unwrap()).unwrap();
    assert_eq!(got, want);
}

#[test]
fn verify_ok_with_and_without_manifest() {
    let out = run(&["verify", &fixture("chained.jsonl")]);
    assert_eq!(out.status.code(), Some(0));
    let v = json(&out);
    assert_eq!(v["ok"], true);
    assert_eq!(v["record_count"], 4);
    assert_eq!(v["tail_truncation_detectable"], false);

    let out = run(&[
        "verify",
        "--manifest",
        &fixture("manifest.json"),
        &fixture("chained.jsonl"),
    ]);
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(json(&out)["manifest_checked"], true);
}

fn verify_tampered(name: &str, lines: &[String]) -> serde_json::Value {
    let path = tmp(name, &joined(lines));
    let out = run(&["verify", path.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(1), "{name}");
    let v = json(&out);
    assert_eq!(v["ok"], false);
    v
}

#[test]
fn verify_reports_first_broken_index_and_reason() {
    let mut modified = chained_lines();
    modified[1] = modified[1].replace("nightly export", "nightly backup");
    let v = verify_tampered("modified.jsonl", &modified);
    assert_eq!(v["index"], 1);
    assert_eq!(v["reason"], "record_hash_mismatch");

    let mut deleted = chained_lines();
    deleted.remove(2);
    let v = verify_tampered("deleted.jsonl", &deleted);
    assert_eq!(v["index"], 2);
    assert_eq!(v["reason"], "prev_hash_mismatch");

    let mut inserted = chained_lines();
    let extra = inserted[0].clone();
    inserted.insert(1, extra);
    let v = verify_tampered("inserted.jsonl", &inserted);
    assert_eq!(v["index"], 1);
    assert_eq!(v["reason"], "prev_hash_mismatch");

    let mut reordered = chained_lines();
    reordered.swap(2, 3);
    let v = verify_tampered("reordered.jsonl", &reordered);
    assert_eq!(v["index"], 2);
    assert_eq!(v["reason"], "prev_hash_mismatch");
}

#[test]
fn truncated_tail_needs_the_manifest() {
    let mut l = chained_lines();
    l.truncate(2);
    let path = tmp("truncated.jsonl", &joined(&l));
    let p = path.to_str().unwrap();

    let out = run(&["verify", p]);
    assert_eq!(
        out.status.code(),
        Some(0),
        "chain alone cannot see a missing tail"
    );

    let out = run(&["verify", "--manifest", &fixture("manifest.json"), p]);
    assert_eq!(out.status.code(), Some(1));
    let v = json(&out);
    assert_eq!(v["reason"], "manifest_mismatch");
    assert_eq!(v["index"], serde_json::Value::Null);
}

#[test]
fn verify_prev_contradicting_manifest_is_integrity_failure() {
    let zeros_but_one = format!("{}1", "0".repeat(63));
    let out = run(&[
        "verify",
        "--prev",
        &zeros_but_one,
        "--manifest",
        &fixture("manifest.json"),
        &fixture("chained.jsonl"),
    ]);
    assert_eq!(out.status.code(), Some(1));
    assert_eq!(json(&out)["reason"], "manifest_mismatch");
}

#[test]
fn append_rejects_offset_timestamp_and_unknown_field() {
    let records = std::fs::read_to_string(fixture("records.jsonl")).unwrap();
    let first = records.lines().next().unwrap();

    let offset = first.replace("2026-07-03T01:00:00Z", "2026-07-03T10:00:00+09:00");
    let path = tmp("offset.jsonl", format!("{offset}\n").as_bytes());
    let out = run(&["append", path.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(1));
    assert_eq!(json(&out)["reason"], "invalid_field");

    let local = first.replace("2026-07-03T01:00:00Z", "2026-07-03T10:00:00");
    let path = tmp("local.jsonl", format!("{local}\n").as_bytes());
    let out = run(&["append", path.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(1));

    let payload = first.replacen('{', "{\"payload\":\"row data\",", 1);
    let path = tmp("payload.jsonl", format!("{payload}\n").as_bytes());
    let out = run(&["append", path.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(1));
    let v = json(&out);
    assert_eq!(v["reason"], "malformed");
    assert!(!String::from_utf8_lossy(&out.stdout).contains("payload"));
    assert!(!String::from_utf8_lossy(&out.stderr).contains("payload"));
}

#[test]
fn append_continues_from_prev() {
    let out = run(&[
        "append",
        "--prev",
        "a2a882b7572f2da584bd6f8645b3bd2b9e3d5c4017826f310cf39fd47257ecd7",
        &fixture("records.jsonl"),
    ]);
    assert!(out.status.success());
    let first: serde_json::Value = serde_json::from_str(
        std::str::from_utf8(&out.stdout)
            .unwrap()
            .lines()
            .next()
            .unwrap(),
    )
    .unwrap();
    assert_eq!(
        first["prev_hash"],
        "a2a882b7572f2da584bd6f8645b3bd2b9e3d5c4017826f310cf39fd47257ecd7"
    );
}

#[test]
fn usage_errors_exit_2() {
    assert_eq!(run(&[]).status.code(), Some(2));
    assert_eq!(run(&["bogus", "x"]).status.code(), Some(2));
    assert_eq!(run(&["verify"]).status.code(), Some(2));
    assert_eq!(run(&["verify", "--nope", "x"]).status.code(), Some(2));
    assert_eq!(
        run(&["manifest", "--manifest", "m", "x"]).status.code(),
        Some(2)
    );
    assert_eq!(
        run(&["verify", "/nonexistent/segment.jsonl"]).status.code(),
        Some(2)
    );
    assert_eq!(run(&["--help"]).status.code(), Some(0));
}

#[test]
fn bad_prev_hash_is_rejected() {
    let out = run(&["verify", "--prev", "XYZ", &fixture("chained.jsonl")]);
    assert_eq!(out.status.code(), Some(1));
    assert_eq!(json(&out)["reason"], "invalid_field");
}

/// Personal-data-like value (a resident-registration-number shape).
const PII: &str = "900101-1234567";

fn assert_no_echo(name: &str, out: &Output) {
    let stdout = String::from_utf8_lossy(&out.stdout);
    let stderr = String::from_utf8_lossy(&out.stderr);
    for needle in [PII, "900101", "1234567"] {
        assert!(
            !stdout.contains(needle),
            "{name}: stdout echoes input: {stdout}"
        );
        assert!(
            !stderr.contains(needle),
            "{name}: stderr echoes input: {stderr}"
        );
    }
}

#[test]
fn error_output_never_echoes_input_values() {
    let records = std::fs::read_to_string(fixture("records.jsonl")).unwrap();
    let first = records.lines().next().unwrap().to_string();
    let key = format!("\"{PII}\"");
    let unchained_cases: Vec<(&str, String, &str)> = vec![
        (
            "unknown key",
            first.replacen('{', &format!("{{{key}:\"x\","), 1),
            "malformed",
        ),
        (
            "unknown field value",
            first.replacen('{', &format!("{{\"note\":{key},"), 1),
            "malformed",
        ),
        (
            "bad outcome",
            first.replace("\"success\"", &key),
            "invalid_field",
        ),
        (
            "bad timestamp",
            first.replace("\"2026-07-03T01:00:00Z\"", &key),
            "invalid_field",
        ),
        (
            "timestamp with offset",
            first.replace("01:00:00Z", &format!("01:00:00+09:00 {PII}")),
            "invalid_field",
        ),
        (
            "wrong type",
            first.replace(
                "\"subject_id\":\"lakekeeper.lake.customers\"",
                &format!("\"subject_id\":{{\"rrn\":{key}}}"),
            ),
            "malformed",
        ),
        (
            "number instead of string",
            first.replace("\"task\":\"회원정보 조회\"", "\"task\":9001011234567"),
            "malformed",
        ),
        (
            "duplicate field",
            first.replacen('{', &format!("{{\"task\":{key},"), 1),
            "malformed",
        ),
        (
            "syntax error",
            format!("{{\"actor_id\":{key} garbage}}"),
            "malformed",
        ),
        (
            "truncated JSON",
            format!("{{\"actor_id\":{key}"),
            "malformed",
        ),
        ("not an object", format!("[{key}]"), "malformed"),
        ("bare string", key.clone(), "malformed"),
        (
            "overlong line",
            first.replace("hong.gildong", &format!("{PII}{}", "x".repeat(70_000))),
            "malformed",
        ),
    ];
    for (name, line, reason) in &unchained_cases {
        let path = tmp(
            &format!("pii-{}.jsonl", name.replace(' ', "-")),
            format!("{line}\n").as_bytes(),
        );
        let out = run(&["append", path.to_str().unwrap()]);
        assert_eq!(out.status.code(), Some(1), "{name}");
        assert_eq!(json(&out)["reason"], *reason, "{name}");
        assert_eq!(json(&out)["line"], 1, "{name}");
        assert_no_echo(name, &out);
    }

    let mut bytes = format!("{{\"actor_id\":\"{PII}").into_bytes();
    bytes.extend_from_slice(b"\xff\"}\n");
    let path = tmp("pii-not-utf8.jsonl", &bytes);
    let out = run(&["append", path.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(1));
    assert_no_echo("not utf-8", &out);

    // Chained-segment paths: tampered value, hash mismatch, bad prev_hash.
    let mut l = chained_lines();
    l[1] = l[1].replace("nightly export", PII);
    let path = tmp("pii-modified.jsonl", &joined(&l));
    let out = run(&["verify", path.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(1));
    assert_eq!(json(&out)["reason"], "record_hash_mismatch");
    assert_no_echo("modified record", &out);

    let mut l = chained_lines();
    l[0] = l[0].replacen('{', &format!("{{{key}:1,"), 1);
    let path = tmp("pii-chained-unknown.jsonl", &joined(&l));
    let out = run(&["verify", path.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(1));
    assert_no_echo("chained unknown key", &out);

    // Manifest paths: malformed value and unknown key.
    let manifest = std::fs::read_to_string(fixture("manifest.json")).unwrap();
    for (name, bad) in [
        (
            "manifest bad type",
            manifest.replace("\"record_count\": 4", &format!("\"record_count\": {key}")),
        ),
        (
            "manifest unknown key",
            manifest.replacen('{', &format!("{{{key}: 1,"), 1),
        ),
        (
            "manifest bad format",
            manifest.replace("beluga-access-log-segment-manifest/v1", PII),
        ),
        ("manifest syntax", format!("{{{key}")),
    ] {
        let mpath = tmp(&format!("{}.json", name.replace(' ', "-")), bad.as_bytes());
        let out = run(&[
            "verify",
            "--manifest",
            mpath.to_str().unwrap(),
            &fixture("chained.jsonl"),
        ]);
        assert_eq!(out.status.code(), Some(1), "{name}");
        assert_no_echo(name, &out);
    }
}

#[test]
fn empty_segment_fails_unless_allow_empty() {
    let path = tmp("empty.jsonl", b"");
    let p = path.to_str().unwrap();
    let out = run(&["verify", p]);
    assert_eq!(out.status.code(), Some(1));
    assert_eq!(json(&out)["reason"], "empty_segment");
    let out = run(&["verify", "--allow-empty", p]);
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(json(&out)["record_count"], 0);
    assert_eq!(run(&["manifest", p]).status.code(), Some(1));
    assert_eq!(run(&["append", "--allow-empty", p]).status.code(), Some(2));
}

#[test]
fn help_is_only_a_flag_outside_option_values() {
    let out = run(&["verify", "--prev", "--help", &fixture("chained.jsonl")]);
    assert_eq!(
        out.status.code(),
        Some(1),
        "--help consumed as the --prev value"
    );
    assert_eq!(json(&out)["reason"], "invalid_field");
    let out = run(&["verify", &fixture("chained.jsonl"), "--help"]);
    assert_eq!(out.status.code(), Some(0));
    assert!(String::from_utf8_lossy(&out.stdout).starts_with("usage:"));
}

#[test]
fn append_output_at_the_line_limit_verifies_and_over_it_fails() {
    let records = std::fs::read_to_string(fixture("records.jsonl")).unwrap();
    let first = records.lines().next().unwrap();
    let plain = tmp("limit-probe.jsonl", format!("{first}\n").as_bytes());
    let probe = run(&["append", plain.to_str().unwrap()]);
    let pad = 65536 - (probe.stdout.len() - 1);
    let padded = |n: usize| {
        let mut v: serde_json::Value = serde_json::from_str(first).unwrap();
        let task = format!("{}{}", v["task"].as_str().unwrap(), "x".repeat(n));
        v["task"] = task.into();
        format!("{v}\n").into_bytes()
    };

    let fits = tmp("limit-fits.jsonl", &padded(pad));
    let out = run(&["append", fits.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(0));
    let segment = tmp("limit-segment.jsonl", &out.stdout);
    let verified = run(&["verify", segment.to_str().unwrap()]);
    assert_eq!(verified.status.code(), Some(0));
    let manifest = run(&["manifest", segment.to_str().unwrap()]);
    assert_eq!(manifest.status.code(), Some(0));

    let over = tmp("limit-over.jsonl", &padded(pad + 1));
    let out = run(&["append", over.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(1));
    let report = json(&out);
    assert_eq!(report["reason"], "malformed");
    assert_eq!(report["line"], 1);
}

#[test]
fn repeated_prev_or_manifest_is_a_usage_error() {
    let zero = "0".repeat(64);
    let segment = fixture("chained.jsonl");
    let manifest = fixture("manifest.json");
    for args in [
        vec!["verify", "--prev", &zero, "--prev", &zero, &segment],
        vec![
            "verify",
            "--manifest",
            &manifest,
            "--manifest",
            &manifest,
            &segment,
        ],
        vec!["manifest", "--prev", &zero, "--prev", &zero, &segment],
    ] {
        let out = run(&args);
        assert_eq!(out.status.code(), Some(2), "{args:?}");
        assert!(out.stdout.is_empty());
    }
}
