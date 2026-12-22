//! Library-level golden vector and tamper tests.

use access_log_chain::{
    ErrorKind, GENESIS_PREV_HASH, MAX_LINE_BYTES, Manifest, append, build_manifest,
    canonical_bytes, parse_manifest, parse_unchained, to_hex, to_jsonl, verify_segment,
    verify_segment_allow_empty, verify_with_manifest,
};

const RECORDS: &str = include_str!("fixtures/golden/records.jsonl");
const CHAINED: &str = include_str!("fixtures/golden/chained.jsonl");
const MANIFEST: &str = include_str!("fixtures/golden/manifest.json");
const RECORD0_HEX: &str = include_str!("fixtures/golden/record0.canonical.hex");

fn lines() -> Vec<String> {
    CHAINED.lines().map(str::to_string).collect()
}

fn join(lines: &[String]) -> Vec<u8> {
    let mut s = lines.join("\n");
    s.push('\n');
    s.into_bytes()
}

fn manifest() -> Manifest {
    serde_json::from_str(MANIFEST).unwrap()
}

#[test]
fn golden_append_reproduces_committed_chain() {
    let records = parse_unchained(RECORDS.as_bytes()).unwrap();
    let chained = append(GENESIS_PREV_HASH, records.clone()).unwrap();
    assert_eq!(to_jsonl(&chained).unwrap(), CHAINED);
    assert_eq!(
        to_hex(&canonical_bytes(GENESIS_PREV_HASH, &records[0]).unwrap()),
        RECORD0_HEX.trim()
    );
}

#[test]
fn golden_manifest_reproduces_committed_manifest() {
    let m = build_manifest(CHAINED.as_bytes(), GENESIS_PREV_HASH).unwrap();
    assert_eq!(m, manifest());
    let s = verify_with_manifest(CHAINED.as_bytes(), &manifest()).unwrap();
    assert_eq!(s.record_count, 4);
    // min/max come from the instants, not from record order or string order.
    assert_eq!(m.min_accessed_at, "2026-07-03T00:59:59Z");
    assert_eq!(m.max_accessed_at, "2026-07-03T01:02:00.000001Z");
}

#[test]
fn modification_is_detected_at_the_modified_record() {
    let mut l = lines();
    l[2] = l[2].replace("\"outcome\":\"error\"", "\"outcome\":\"success\"");
    let err = verify_segment(&join(&l), GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.index, Some(2));
    assert_eq!(err.kind, ErrorKind::RecordHashMismatch);
}

#[test]
fn rehashing_a_modified_record_breaks_the_next_link() {
    // An attacker who recomputes record_hash of record 1 still breaks record 2.
    let mut l = lines();
    let mut rec: access_log_chain::ChainedRecord = serde_json::from_str(&l[1]).unwrap();
    rec.task = "harmless".into();
    rec.record_hash = access_log_chain::compute_record_hash(&rec.prev_hash, &rec.fields()).unwrap();
    l[1] = serde_json::to_string(&rec).unwrap();
    let err = verify_segment(&join(&l), GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.index, Some(2));
    assert_eq!(err.kind, ErrorKind::PrevHashMismatch);
}

#[test]
fn deletion_is_detected() {
    let mut l = lines();
    l.remove(1);
    let err = verify_segment(&join(&l), GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.index, Some(1));
    assert_eq!(err.kind, ErrorKind::PrevHashMismatch);
}

#[test]
fn deleting_the_first_record_is_detected() {
    let mut l = lines();
    l.remove(0);
    let err = verify_segment(&join(&l), GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.index, Some(0));
    assert_eq!(err.kind, ErrorKind::PrevHashMismatch);
}

#[test]
fn insertion_is_detected() {
    let mut l = lines();
    let dup = l[1].clone();
    l.insert(2, dup);
    let err = verify_segment(&join(&l), GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.index, Some(2));
    assert_eq!(err.kind, ErrorKind::PrevHashMismatch);
}

#[test]
fn reordering_is_detected() {
    let mut l = lines();
    l.swap(1, 2);
    let err = verify_segment(&join(&l), GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.index, Some(1));
    assert_eq!(err.kind, ErrorKind::PrevHashMismatch);
}

#[test]
fn truncated_tail_passes_without_manifest_but_fails_with_it() {
    let mut l = lines();
    l.pop();
    let data = join(&l);
    // Documented limit: the chain alone cannot see a missing tail.
    let s = verify_segment(&data, GENESIS_PREV_HASH).unwrap();
    assert_eq!(s.record_count, 3);
    let err = verify_with_manifest(&data, &manifest()).unwrap_err();
    assert_eq!(err.index, None);
    assert_eq!(err.kind, ErrorKind::ManifestMismatch);
    assert_eq!(err.field, Some("record_count"));
}

#[test]
fn manifest_detects_byte_level_change_that_keeps_the_chain() {
    // Reformatting JSON (extra whitespace) keeps every hash but changes the file.
    let mut l = lines();
    l[0] = l[0].replacen(',', ", ", 1);
    let data = join(&l);
    verify_segment(&data, GENESIS_PREV_HASH).unwrap();
    let err = verify_with_manifest(&data, &manifest()).unwrap_err();
    assert_eq!(err.field, Some("sha256"));
}

#[test]
fn segment_with_wrong_start_anchor_fails_at_index_zero() {
    let other = "f".repeat(64);
    let err = verify_segment(CHAINED.as_bytes(), &other).unwrap_err();
    assert_eq!(err.index, Some(0));
    assert_eq!(err.kind, ErrorKind::PrevHashMismatch);
}

#[test]
fn continuation_segment_verifies_from_previous_last_hash() {
    let records = parse_unchained(RECORDS.as_bytes()).unwrap();
    let first = append(GENESIS_PREV_HASH, records[..2].to_vec()).unwrap();
    let anchor = first.last().unwrap().record_hash.clone();
    let second = append(&anchor, records[2..].to_vec()).unwrap();
    // Two segments chained by anchor equal the single golden chain.
    let mut both = to_jsonl(&first).unwrap();
    both.push_str(&to_jsonl(&second).unwrap());
    assert_eq!(both, CHAINED);
    let m1 = build_manifest(to_jsonl(&first).unwrap().as_bytes(), GENESIS_PREV_HASH).unwrap();
    let m2 = build_manifest(to_jsonl(&second).unwrap().as_bytes(), &m1.last_record_hash).unwrap();
    assert_eq!(m2.start_prev_hash, m1.last_record_hash);
    assert_eq!(m2.last_record_hash, manifest().last_record_hash);
}

#[test]
fn unknown_field_in_chained_record_is_malformed() {
    let mut l = lines();
    l[3] = l[3].replacen('{', "{\"sql\":\"SELECT 1\",", 1);
    let err = verify_segment(&join(&l), GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.index, Some(3));
    assert_eq!(err.kind, ErrorKind::Malformed);
    assert!(err.detail.contains("unknown field"), "{}", err.detail);
}

#[test]
fn offset_timestamp_in_chained_record_is_invalid() {
    let mut l = lines();
    l[0] = l[0].replace("2026-07-03T01:00:00Z", "2026-07-03T10:00:00+09:00");
    let err = verify_segment(&join(&l), GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.index, Some(0));
    assert_eq!(err.kind, ErrorKind::InvalidField);
}

#[test]
fn uppercase_hash_is_invalid() {
    let mut l = lines();
    let upper = l[0]
        .split("\"record_hash\":\"")
        .nth(1)
        .unwrap()
        .trim_end_matches("\"}")
        .to_string();
    l[0] = l[0].replace(&upper, &upper.to_uppercase());
    let err = verify_segment(&join(&l), GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.kind, ErrorKind::InvalidField);
}

#[test]
fn blank_line_is_malformed() {
    let mut l = lines();
    l.insert(1, String::new());
    let err = verify_segment(&join(&l), GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.index, Some(1));
    assert_eq!(err.kind, ErrorKind::Malformed);
}

#[test]
fn append_rejects_records_that_already_carry_hashes() {
    let err = parse_unchained(CHAINED.as_bytes()).unwrap_err();
    assert_eq!(err.index, Some(0));
    assert!(err.detail.contains("unknown field"), "{}", err.detail);
}

#[test]
fn empty_segment_fails_unless_explicitly_allowed() {
    let err = verify_segment(b"", GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.kind, ErrorKind::EmptySegment);
    let s = verify_segment_allow_empty(b"", GENESIS_PREV_HASH).unwrap();
    assert_eq!(s.record_count, 0);
    let err = build_manifest(b"", GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.kind, ErrorKind::EmptySegment);
}

#[test]
fn overlong_line_is_malformed() {
    let mut l = lines();
    l[1] = l[1].replace("nightly export", &"x".repeat(MAX_LINE_BYTES));
    let err = verify_segment(&join(&l), GENESIS_PREV_HASH).unwrap_err();
    assert_eq!(err.index, Some(1));
    assert_eq!(err.kind, ErrorKind::Malformed);
}

#[test]
fn overlong_field_is_rejected_by_append_without_panicking() {
    let mut records = parse_unchained(RECORDS.as_bytes()).unwrap();
    records[0].task = "x".repeat(MAX_LINE_BYTES + 1);
    let err = append(GENESIS_PREV_HASH, records).unwrap_err();
    assert_eq!(err.field, Some("task"));
}

#[test]
fn malformed_manifest_is_reported_without_values() {
    let bad = MANIFEST.replace(
        "\"record_count\": 4",
        "\"record_count\": \"900101-1234567\"",
    );
    let err = parse_manifest(bad.as_bytes()).unwrap_err();
    assert_eq!(err.kind, ErrorKind::Malformed);
    assert_eq!(err.field, Some("record_count"));
    assert!(!format!("{err}").contains("900101"));
}
