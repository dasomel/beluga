//! Access-log (접속기록) record schema and tamper-evident SHA-256 hash chain.
//!
//! Ported in spirit from `EgovAccessLogRecord` / `EgovAccessLogIntegrityChainer`
//! of dasomel/egovframe-boot-starter-access-log (Apache-2.0), with the record
//! content of Beluga `docs/privileged-access-logging.md` section 4.1 and a
//! segment manifest partially aligned with `docs/audit-retention.md` section
//! 4.3 (no sequence number, manifest chaining or signing).
//!
//! Differences from the Java chainer (see README.md):
//! * the hash input is a length-prefixed, versioned encoding instead of a
//!   `|` join, so a field that contains `|` cannot shift bytes into its
//!   neighbour and an absent optional field differs from an empty one;
//! * the genesis `prev_hash` is 64 zeros instead of `null`/`""`;
//! * empty strings are rejected (absent optional fields must be omitted or
//!   `null`), timestamps must be RFC 3339 UTC with `Z`, unknown JSON fields
//!   are rejected;
//! * `verify`, segment start anchors and a segment manifest exist (the Java
//!   starter only computes hashes and leaves verification to the caller).
//!
//! The chain needs a single serialised writer, and a wholesale rewrite of a
//! segment is not detectable without an external anchor (a separately stored
//! or signed manifest). Signing is out of scope.

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fmt;
use time::OffsetDateTime;
use time::format_description::well_known::Rfc3339;

/// Version tag that is the first element of every hash input.
pub const HASH_DOMAIN: &str = "beluga-access-log-chain/v1";

/// Format tag carried by every segment manifest.
pub const MANIFEST_FORMAT: &str = "beluga-access-log-segment-manifest/v1";

/// `prev_hash` of the first record of a chain (64 lowercase hex zeros).
pub const GENESIS_PREV_HASH: &str =
    "0000000000000000000000000000000000000000000000000000000000000000";

/// Outcome of the recorded action (Beluga 4.1: success/denied/error).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Outcome {
    Success,
    Denied,
    Error,
}

impl Outcome {
    pub fn as_str(self) -> &'static str {
        match self {
            Outcome::Success => "success",
            Outcome::Denied => "denied",
            Outcome::Error => "error",
        }
    }
}

/// One access-log record without chain fields (the input of `append`).
///
/// There is no dedicated payload field. Keeping request bodies, row values,
/// SQL bind parameters, Secret contents and personal data out of the free-text
/// fields is the producer's responsibility; nothing here checks their content.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RecordFields {
    /// Identity of the person or service that acted (처리자).
    pub actor_id: String,
    /// How the actor authenticated (e.g. `oidc`, `kubeconfig-cert`, `password`).
    pub auth_method: String,
    /// When the action happened (처리일시): RFC 3339, UTC, `Z` suffix only.
    pub accessed_at: String,
    /// Source address or host (접속지). Absent when the system has none.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub client_addr: Option<String>,
    /// System that was accessed (e.g. `trino`, `postgres`, `kubernetes`).
    pub target_system: String,
    /// Object within the system (table, resource, realm, route).
    pub target_object: String,
    /// Data subject (정보주체) or a dataset-level subject. Optional; for Trino
    /// it is coarse (a table or dataset), not a row-level person identifier.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub subject_id: Option<String>,
    /// Purpose of the work (수행업무).
    pub task: String,
    /// The action performed (e.g. `SELECT`, `ROLE_GRANT`, `get secrets`).
    pub action: String,
    pub outcome: Outcome,
    /// Correlation id propagated across gateway, application and database
    /// where the system allows it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub correlation_id: Option<String>,
}

/// One chained access-log record (a JSONL line of a segment).
///
/// The fields are repeated rather than `#[serde(flatten)]`ed because serde
/// does not support `deny_unknown_fields` together with `flatten`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ChainedRecord {
    pub actor_id: String,
    pub auth_method: String,
    pub accessed_at: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub client_addr: Option<String>,
    pub target_system: String,
    pub target_object: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub subject_id: Option<String>,
    pub task: String,
    pub action: String,
    pub outcome: Outcome,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub correlation_id: Option<String>,
    pub prev_hash: String,
    pub record_hash: String,
}

impl ChainedRecord {
    pub fn fields(&self) -> RecordFields {
        RecordFields {
            actor_id: self.actor_id.clone(),
            auth_method: self.auth_method.clone(),
            accessed_at: self.accessed_at.clone(),
            client_addr: self.client_addr.clone(),
            target_system: self.target_system.clone(),
            target_object: self.target_object.clone(),
            subject_id: self.subject_id.clone(),
            task: self.task.clone(),
            action: self.action.clone(),
            outcome: self.outcome,
            correlation_id: self.correlation_id.clone(),
        }
    }

    fn from_fields(fields: RecordFields, prev_hash: String, record_hash: String) -> Self {
        ChainedRecord {
            actor_id: fields.actor_id,
            auth_method: fields.auth_method,
            accessed_at: fields.accessed_at,
            client_addr: fields.client_addr,
            target_system: fields.target_system,
            target_object: fields.target_object,
            subject_id: fields.subject_id,
            task: fields.task,
            action: fields.action,
            outcome: fields.outcome,
            correlation_id: fields.correlation_id,
            prev_hash,
            record_hash,
        }
    }
}

/// Maximum bytes of one JSONL line (and so of any single field), excluding
/// the newline. Longer lines are rejected as `malformed`, both when reading
/// and when a chained line would be written.
pub const MAX_LINE_BYTES: usize = 64 * 1024;

const RECORD_FIELD_NAMES: &[&str] = &[
    "actor_id",
    "auth_method",
    "accessed_at",
    "client_addr",
    "target_system",
    "target_object",
    "subject_id",
    "task",
    "action",
    "outcome",
    "correlation_id",
];

const CHAIN_FIELD_NAMES: &[&str] = &["prev_hash", "record_hash"];

const MANIFEST_FIELD_NAMES: &[&str] = &[
    "format",
    "start_prev_hash",
    "record_count",
    "first_record_hash",
    "last_record_hash",
    "min_accessed_at",
    "max_accessed_at",
    "sha256",
];

/// Why a record or a segment was rejected.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ErrorKind {
    /// The line is not a JSON object of the expected shape (syntax, unknown
    /// or missing field, wrong type, duplicate key, blank line, not UTF-8,
    /// longer than [`MAX_LINE_BYTES`]), or the manifest is malformed.
    Malformed,
    /// A field value violates the schema (empty string, bad timestamp, hash
    /// not 64 lowercase hex, disallowed `outcome`).
    InvalidField,
    /// `prev_hash` does not equal the expected previous hash: a record was
    /// deleted, inserted or reordered before this point, or the segment does
    /// not start where expected.
    PrevHashMismatch,
    /// `record_hash` does not match the recomputed hash: the record content
    /// (or its `prev_hash`) was modified.
    RecordHashMismatch,
    /// The segment disagrees with its manifest (count, first/last hash, time
    /// range, file digest, start anchor), e.g. a truncated tail.
    ManifestMismatch,
    /// The segment has no records (allowed only on explicit request).
    EmptySegment,
}

impl ErrorKind {
    pub fn as_str(&self) -> &'static str {
        match self {
            ErrorKind::Malformed => "malformed",
            ErrorKind::InvalidField => "invalid_field",
            ErrorKind::PrevHashMismatch => "prev_hash_mismatch",
            ErrorKind::RecordHashMismatch => "record_hash_mismatch",
            ErrorKind::ManifestMismatch => "manifest_mismatch",
            ErrorKind::EmptySegment => "empty_segment",
        }
    }
}

/// A verification failure.
///
/// Error output never repeats input values: `detail` is a fixed message, and
/// `field` is only ever a name from the schema (an unknown key is reported
/// as "unknown field" without the key, because a key can hold personal data).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChainError {
    /// 0-based record index (= 0-based line index) of the first broken
    /// record, or `None` for a segment-level failure.
    pub index: Option<usize>,
    pub kind: ErrorKind,
    /// Schema field name concerned, when known.
    pub field: Option<&'static str>,
    /// 1-based column within the line, for JSON errors.
    pub column: Option<usize>,
    pub detail: &'static str,
}

impl ChainError {
    fn at(
        index: usize,
        kind: ErrorKind,
        field: Option<&'static str>,
        detail: &'static str,
    ) -> Self {
        ChainError {
            index: Some(index),
            kind,
            field,
            column: None,
            detail,
        }
    }

    fn segment(kind: ErrorKind, field: Option<&'static str>, detail: &'static str) -> Self {
        ChainError {
            index: None,
            kind,
            field,
            column: None,
            detail,
        }
    }

    fn from_field(index: Option<usize>, e: FieldError) -> Self {
        ChainError {
            index,
            kind: ErrorKind::InvalidField,
            field: Some(e.field),
            column: None,
            detail: e.reason,
        }
    }
}

impl fmt::Display for ChainError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self.index {
            Some(i) => write!(f, "line {}", i + 1)?,
            None => write!(f, "segment")?,
        }
        if let Some(c) = self.column {
            write!(f, " column {c}")?;
        }
        write!(f, ": {}", self.kind.as_str())?;
        if let Some(name) = self.field {
            write!(f, " ({name})")?;
        }
        write!(f, ": {}", self.detail)
    }
}

impl std::error::Error for ChainError {}

/// A schema violation of one field. Carries no input value.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FieldError {
    pub field: &'static str,
    pub reason: &'static str,
}

fn field_error(field: &'static str, reason: &'static str) -> FieldError {
    FieldError { field, reason }
}

fn known_name(candidate: &str, allowed: &[&'static str]) -> Option<&'static str> {
    allowed.iter().copied().find(|n| *n == candidate)
}

fn backticked<'a>(msg: &'a str, prefix: &str) -> Option<&'a str> {
    msg.strip_prefix(prefix)?.split('`').next()
}

/// Finds the first schema field whose JSON type is wrong (names only).
fn mistyped_field(src: &str, allowed: &[&'static str]) -> Option<&'static str> {
    let value: serde_json::Value = serde_json::from_str(src).ok()?;
    let obj = value.as_object()?;
    allowed.iter().copied().find(|name| match obj.get(*name) {
        None => false,
        Some(v) if *name == "record_count" => v.as_u64().is_none(),
        Some(v) => !(v.is_string() || v.is_null()),
    })
}

/// Maps a serde_json error to a category, a schema field name and a column.
/// The serde_json message itself is never exposed: it can quote input.
fn json_error(
    index: Option<usize>,
    err: &serde_json::Error,
    src: &str,
    allowed: &[&'static str],
) -> ChainError {
    use serde_json::error::Category;
    let (kind, field, detail) = match err.classify() {
        Category::Io | Category::Syntax | Category::Eof => {
            (ErrorKind::Malformed, None, "invalid JSON syntax")
        }
        Category::Data => {
            let msg = err.to_string();
            if msg.starts_with("unknown field") {
                (ErrorKind::Malformed, None, "unknown field (name not shown)")
            } else if let Some(f) = backticked(&msg, "missing field `") {
                (
                    ErrorKind::Malformed,
                    known_name(f, allowed),
                    "missing required field",
                )
            } else if let Some(f) = backticked(&msg, "duplicate field `") {
                (
                    ErrorKind::Malformed,
                    known_name(f, allowed),
                    "duplicate field",
                )
            } else if msg.starts_with("unknown variant") {
                (
                    ErrorKind::InvalidField,
                    known_name("outcome", allowed),
                    "value is not one of success, denied, error",
                )
            } else if serde_json::from_str::<serde_json::Value>(src)
                .map(|v| !v.is_object())
                .unwrap_or(false)
            {
                (ErrorKind::Malformed, None, "not a JSON object")
            } else {
                (
                    ErrorKind::Malformed,
                    mistyped_field(src, allowed),
                    "wrong JSON type or value",
                )
            }
        }
    };
    ChainError {
        index,
        kind,
        field,
        column: Some(err.column()),
        detail,
    }
}

/// Parses `src` as one JSON object. serde also accepts an array of values in
/// declaration order for a struct, so arrays are rejected first.
fn parse_object<T: serde::de::DeserializeOwned>(
    index: Option<usize>,
    src: &str,
    allowed: &[&'static str],
) -> Result<T, ChainError> {
    if src.trim_start().starts_with('[') {
        return Err(ChainError {
            index,
            kind: ErrorKind::Malformed,
            field: None,
            column: None,
            detail: "not a JSON object",
        });
    }
    serde_json::from_str(src).map_err(|e| json_error(index, &e, src, allowed))
}

const TIMESTAMP_RULE: &str =
    "must be RFC 3339 UTC YYYY-MM-DDTHH:MM:SS[.1-9 digits]Z, year 0001-9999, no leap second";

/// Checks that `value` is RFC 3339, UTC, of the exact form
/// `YYYY-MM-DDTHH:MM:SS[.f]Z` with 1 to 9 fractional digits, upper-case `T`
/// and `Z`, year 0001-9999, seconds 00-59 (leap seconds `:60` are rejected)
/// and a real calendar date. Offsets (including `+00:00`), local times and
/// lower-case `t`/`z` are rejected. Returns the parsed instant.
pub fn parse_accessed_at(value: &str) -> Result<OffsetDateTime, FieldError> {
    let err = field_error("accessed_at", TIMESTAMP_RULE);
    let b = value.as_bytes();
    if b.len() < 20 || b.len() > 30 {
        return Err(err);
    }
    let digits = |r: std::ops::Range<usize>| b[r].iter().all(u8::is_ascii_digit);
    let shape = digits(0..4)
        && b[4] == b'-'
        && digits(5..7)
        && b[7] == b'-'
        && digits(8..10)
        && b[10] == b'T'
        && digits(11..13)
        && b[13] == b':'
        && digits(14..16)
        && b[16] == b':'
        && digits(17..19);
    let tail = &b[19..];
    let fraction_ok = match tail {
        [b'Z'] => true,
        [b'.', frac @ .., b'Z'] => {
            (1..=9).contains(&frac.len()) && frac.iter().all(u8::is_ascii_digit)
        }
        _ => false,
    };
    if !shape || !fraction_ok || &b[0..4] == b"0000" || &b[17..19] == b"60" {
        return Err(err);
    }
    OffsetDateTime::parse(value, &Rfc3339).map_err(|_| err)
}

fn is_hash(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// Checks a hash string: exactly 64 lowercase hex characters.
pub fn check_hash(name: &'static str, value: &str) -> Result<(), FieldError> {
    if is_hash(value) {
        Ok(())
    } else {
        Err(field_error(name, "must be 64 lowercase hex characters"))
    }
}

/// Validates the schema rules serde cannot express.
pub fn validate_fields(fields: &RecordFields) -> Result<(), FieldError> {
    let required = [
        ("actor_id", &fields.actor_id),
        ("auth_method", &fields.auth_method),
        ("accessed_at", &fields.accessed_at),
        ("target_system", &fields.target_system),
        ("target_object", &fields.target_object),
        ("task", &fields.task),
        ("action", &fields.action),
    ];
    for (name, value) in required {
        if value.is_empty() {
            return Err(field_error(name, "must not be empty"));
        }
        if value.len() > MAX_LINE_BYTES {
            return Err(field_error(name, "longer than 65536 bytes"));
        }
    }
    let optional = [
        ("client_addr", &fields.client_addr),
        ("subject_id", &fields.subject_id),
        ("correlation_id", &fields.correlation_id),
    ];
    for (name, value) in optional {
        match value {
            Some(v) if v.is_empty() => {
                return Err(field_error(
                    name,
                    "must be omitted or null when absent, not an empty string",
                ));
            }
            Some(v) if v.len() > MAX_LINE_BYTES => {
                return Err(field_error(name, "longer than 65536 bytes"));
            }
            _ => {}
        }
    }
    parse_accessed_at(&fields.accessed_at)?;
    Ok(())
}

fn push_present(out: &mut Vec<u8>, name: &'static str, value: &str) -> Result<(), FieldError> {
    let len = u32::try_from(value.len())
        .map_err(|_| field_error(name, "longer than the u32 length prefix allows"))?;
    out.push(0x01);
    out.extend_from_slice(&len.to_be_bytes());
    out.extend_from_slice(value.as_bytes());
    Ok(())
}

fn push_optional(
    out: &mut Vec<u8>,
    name: &'static str,
    value: Option<&str>,
) -> Result<(), FieldError> {
    match value {
        Some(v) => push_present(out, name, v),
        None => {
            out.push(0x00);
            Ok(())
        }
    }
}

/// The exact bytes that are hashed for a record.
///
/// Every element is encoded as `0x01 || u32 big-endian byte length || UTF-8
/// bytes`, an absent optional field as the single byte `0x00`, in this fixed
/// order: [`HASH_DOMAIN`], `prev_hash`, `actor_id`, `auth_method`,
/// `accessed_at`, `client_addr`, `target_system`, `target_object`,
/// `subject_id`, `task`, `action`, `outcome` (`success`/`denied`/`error`),
/// `correlation_id`. Strings are hashed as given (no Unicode normalisation).
pub fn canonical_bytes(prev_hash: &str, fields: &RecordFields) -> Result<Vec<u8>, FieldError> {
    let mut out = Vec::with_capacity(256);
    push_present(&mut out, "hash_domain", HASH_DOMAIN)?;
    push_present(&mut out, "prev_hash", prev_hash)?;
    push_present(&mut out, "actor_id", &fields.actor_id)?;
    push_present(&mut out, "auth_method", &fields.auth_method)?;
    push_present(&mut out, "accessed_at", &fields.accessed_at)?;
    push_optional(&mut out, "client_addr", fields.client_addr.as_deref())?;
    push_present(&mut out, "target_system", &fields.target_system)?;
    push_present(&mut out, "target_object", &fields.target_object)?;
    push_optional(&mut out, "subject_id", fields.subject_id.as_deref())?;
    push_present(&mut out, "task", &fields.task)?;
    push_present(&mut out, "action", &fields.action)?;
    push_present(&mut out, "outcome", fields.outcome.as_str())?;
    push_optional(&mut out, "correlation_id", fields.correlation_id.as_deref())?;
    Ok(out)
}

/// Lowercase hex encoding.
pub fn to_hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        s.push(DIGITS[(b >> 4) as usize] as char);
        s.push(DIGITS[(b & 0x0f) as usize] as char);
    }
    s
}

/// Lowercase hex SHA-256 of `bytes`.
pub fn sha256_hex(bytes: &[u8]) -> String {
    to_hex(&Sha256::digest(bytes))
}

/// `record_hash = lowercase_hex(SHA-256(canonical_bytes(prev_hash, fields)))`.
pub fn compute_record_hash(prev_hash: &str, fields: &RecordFields) -> Result<String, FieldError> {
    Ok(sha256_hex(&canonical_bytes(prev_hash, fields)?))
}

/// Chains `records` starting after `prev_hash` (use [`GENESIS_PREV_HASH`]
/// for a new chain, or the `record_hash` of the last stored record to
/// continue one). Fails on the first invalid record, including one whose
/// chained line would be longer than [`MAX_LINE_BYTES`].
pub fn append(
    prev_hash: &str,
    records: Vec<RecordFields>,
) -> Result<Vec<ChainedRecord>, ChainError> {
    check_hash("prev_hash", prev_hash).map_err(|e| ChainError::from_field(None, e))?;
    let mut prev = prev_hash.to_string();
    let mut out = Vec::with_capacity(records.len());
    for (i, fields) in records.into_iter().enumerate() {
        validate_fields(&fields).map_err(|e| ChainError::from_field(Some(i), e))?;
        let hash =
            compute_record_hash(&prev, &fields).map_err(|e| ChainError::from_field(Some(i), e))?;
        let record = ChainedRecord::from_fields(fields, prev, hash.clone());
        chained_line(i, &record)?;
        out.push(record);
        prev = hash;
    }
    Ok(out)
}

/// Splits JSONL into lines (one optional trailing `\n`), enforcing UTF-8 and
/// [`MAX_LINE_BYTES`] per line.
fn split_lines(data: &[u8]) -> Result<Vec<&str>, ChainError> {
    if data.is_empty() {
        return Ok(Vec::new());
    }
    let body = data.strip_suffix(b"\n").unwrap_or(data);
    let mut out = Vec::new();
    for (i, line) in body.split(|b| *b == b'\n').enumerate() {
        if line.len() > MAX_LINE_BYTES {
            return Err(ChainError::at(
                i,
                ErrorKind::Malformed,
                None,
                "line longer than 65536 bytes",
            ));
        }
        let text = std::str::from_utf8(line)
            .map_err(|_| ChainError::at(i, ErrorKind::Malformed, None, "line is not UTF-8"))?;
        out.push(text);
    }
    Ok(out)
}

/// Parses unchained JSONL (one [`RecordFields`] object per line).
pub fn parse_unchained(data: &[u8]) -> Result<Vec<RecordFields>, ChainError> {
    let mut out = Vec::new();
    for (i, line) in split_lines(data)?.into_iter().enumerate() {
        out.push(parse_object(Some(i), line, RECORD_FIELD_NAMES)?);
    }
    Ok(out)
}

/// The JSONL line of one record (no newline), rejected if a reader would
/// refuse it for its length.
fn chained_line(index: usize, record: &ChainedRecord) -> Result<String, ChainError> {
    let line = serde_json::to_string(record).map_err(|_| {
        ChainError::at(
            index,
            ErrorKind::Malformed,
            None,
            "record cannot be serialised",
        )
    })?;
    if line.len() > MAX_LINE_BYTES {
        return Err(ChainError::at(
            index,
            ErrorKind::Malformed,
            None,
            "chained line would be longer than 65536 bytes",
        ));
    }
    Ok(line)
}

/// Serialises records as JSONL (one compact object per line, trailing newline).
/// Fails on a record whose line would be longer than [`MAX_LINE_BYTES`].
pub fn to_jsonl(records: &[ChainedRecord]) -> Result<String, ChainError> {
    let mut s = String::new();
    for (i, r) in records.iter().enumerate() {
        s.push_str(&chained_line(i, r)?);
        s.push('\n');
    }
    Ok(s)
}

/// Result of a successful segment verification.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SegmentSummary {
    pub start_prev_hash: String,
    pub record_count: usize,
    pub first_record_hash: Option<String>,
    pub last_record_hash: Option<String>,
    pub min_accessed_at: Option<String>,
    pub max_accessed_at: Option<String>,
    pub sha256: String,
}

/// Verifies a chained JSONL segment whose first record must carry
/// `expected_prev_hash`. Detects modification (record hash mismatch) and
/// deletion, insertion or reordering (prev hash mismatch) and returns the
/// first broken index. An empty segment is an error. A truncated tail is NOT
/// detectable here; use [`verify_with_manifest`].
pub fn verify_segment(data: &[u8], expected_prev_hash: &str) -> Result<SegmentSummary, ChainError> {
    verify_inner(data, expected_prev_hash, false)
}

/// Like [`verify_segment`] but an empty segment verifies (count 0).
pub fn verify_segment_allow_empty(
    data: &[u8],
    expected_prev_hash: &str,
) -> Result<SegmentSummary, ChainError> {
    verify_inner(data, expected_prev_hash, true)
}

fn verify_inner(
    data: &[u8],
    expected_prev_hash: &str,
    allow_empty: bool,
) -> Result<SegmentSummary, ChainError> {
    check_hash("prev_hash", expected_prev_hash).map_err(|e| ChainError::from_field(None, e))?;
    let lines = split_lines(data)?;
    if lines.is_empty() && !allow_empty {
        return Err(ChainError::segment(
            ErrorKind::EmptySegment,
            None,
            "segment has no records",
        ));
    }
    let mut prev = expected_prev_hash.to_string();
    let mut count = 0usize;
    let mut first = None;
    let mut min: Option<(OffsetDateTime, String)> = None;
    let mut max: Option<(OffsetDateTime, String)> = None;
    let allowed: Vec<&'static str> = RECORD_FIELD_NAMES
        .iter()
        .chain(CHAIN_FIELD_NAMES)
        .copied()
        .collect();
    for (i, line) in lines.into_iter().enumerate() {
        let rec: ChainedRecord = parse_object(Some(i), line, &allowed)?;
        let fields = rec.fields();
        validate_fields(&fields).map_err(|e| ChainError::from_field(Some(i), e))?;
        check_hash("prev_hash", &rec.prev_hash)
            .and_then(|_| check_hash("record_hash", &rec.record_hash))
            .map_err(|e| ChainError::from_field(Some(i), e))?;
        if rec.prev_hash != prev {
            return Err(ChainError::at(
                i,
                ErrorKind::PrevHashMismatch,
                Some("prev_hash"),
                "does not equal the expected previous hash (record deleted, inserted or reordered before this point, or wrong start anchor)",
            ));
        }
        let recomputed = compute_record_hash(&rec.prev_hash, &fields)
            .map_err(|e| ChainError::from_field(Some(i), e))?;
        if recomputed != rec.record_hash {
            return Err(ChainError::at(
                i,
                ErrorKind::RecordHashMismatch,
                Some("record_hash"),
                "does not equal the recomputed hash (record modified)",
            ));
        }
        let at =
            parse_accessed_at(&rec.accessed_at).map_err(|e| ChainError::from_field(Some(i), e))?;
        if min.as_ref().is_none_or(|(m, _)| at < *m) {
            min = Some((at, rec.accessed_at.clone()));
        }
        if max.as_ref().is_none_or(|(m, _)| at > *m) {
            max = Some((at, rec.accessed_at.clone()));
        }
        if first.is_none() {
            first = Some(rec.record_hash.clone());
        }
        prev = rec.record_hash;
        count += 1;
    }
    Ok(SegmentSummary {
        start_prev_hash: expected_prev_hash.to_string(),
        record_count: count,
        last_record_hash: first.as_ref().map(|_| prev.clone()),
        first_record_hash: first,
        min_accessed_at: min.map(|(_, s)| s),
        max_accessed_at: max.map(|(_, s)| s),
        sha256: sha256_hex(data),
    })
}

/// Segment manifest, partially aligned with audit-retention 4.3: it has no
/// sequence number, no previous-manifest hash and no signature. It anchors a
/// segment only when it is stored apart from the writer or signed.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Manifest {
    pub format: String,
    /// The `prev_hash` the first record must carry (the previous segment's
    /// `last_record_hash`, or [`GENESIS_PREV_HASH`]).
    pub start_prev_hash: String,
    pub record_count: usize,
    pub first_record_hash: String,
    pub last_record_hash: String,
    pub min_accessed_at: String,
    pub max_accessed_at: String,
    /// Lowercase hex SHA-256 of the segment file bytes.
    pub sha256: String,
}

/// Parses a manifest strictly; errors carry no input values.
pub fn parse_manifest(data: &[u8]) -> Result<Manifest, ChainError> {
    let text = std::str::from_utf8(data)
        .map_err(|_| ChainError::segment(ErrorKind::Malformed, None, "manifest is not UTF-8"))?;
    parse_object(None, text, MANIFEST_FIELD_NAMES).map_err(|mut err| {
        err.kind = ErrorKind::Malformed;
        err
    })
}

/// Verifies a segment and builds its manifest. Empty segments are rejected.
pub fn build_manifest(data: &[u8], start_prev_hash: &str) -> Result<Manifest, ChainError> {
    let s = verify_segment(data, start_prev_hash)?;
    match (
        s.first_record_hash,
        s.last_record_hash,
        s.min_accessed_at,
        s.max_accessed_at,
    ) {
        (Some(first), Some(last), Some(min), Some(max)) => Ok(Manifest {
            format: MANIFEST_FORMAT.to_string(),
            start_prev_hash: s.start_prev_hash,
            record_count: s.record_count,
            first_record_hash: first,
            last_record_hash: last,
            min_accessed_at: min,
            max_accessed_at: max,
            sha256: s.sha256,
        }),
        _ => Err(ChainError::segment(
            ErrorKind::EmptySegment,
            None,
            "segment has no records",
        )),
    }
}

/// Verifies a segment against its manifest: the chain from the manifest's
/// start anchor, then every manifest field. Detects a truncated tail.
pub fn verify_with_manifest(
    data: &[u8],
    manifest: &Manifest,
) -> Result<SegmentSummary, ChainError> {
    let mismatch = |what: &'static str| {
        Err(ChainError::segment(
            ErrorKind::ManifestMismatch,
            Some(what),
            "differs between the segment and the manifest",
        ))
    };
    if manifest.format != MANIFEST_FORMAT {
        return mismatch("format");
    }
    let s = verify_segment(data, &manifest.start_prev_hash)?;
    if s.record_count != manifest.record_count {
        return mismatch("record_count");
    }
    let checks = [
        (
            "first_record_hash",
            &s.first_record_hash,
            &manifest.first_record_hash,
        ),
        (
            "last_record_hash",
            &s.last_record_hash,
            &manifest.last_record_hash,
        ),
        (
            "min_accessed_at",
            &s.min_accessed_at,
            &manifest.min_accessed_at,
        ),
        (
            "max_accessed_at",
            &s.max_accessed_at,
            &manifest.max_accessed_at,
        ),
    ];
    for (what, got, want) in checks {
        if got.as_ref() != Some(want) {
            return mismatch(what);
        }
    }
    if s.sha256 != manifest.sha256 {
        return mismatch("sha256");
    }
    Ok(s)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample() -> RecordFields {
        RecordFields {
            actor_id: "hong.gildong".into(),
            auth_method: "oidc".into(),
            accessed_at: "2026-07-03T01:00:00Z".into(),
            client_addr: Some("10.0.0.7".into()),
            target_system: "trino".into(),
            target_object: "lakekeeper.lake.customers".into(),
            subject_id: Some("member-1".into()),
            task: "회원정보 조회".into(),
            action: "SELECT".into(),
            outcome: Outcome::Success,
            correlation_id: Some("req-1".into()),
        }
    }

    #[test]
    fn hash_is_deterministic_and_lowercase_hex() {
        let a = compute_record_hash(GENESIS_PREV_HASH, &sample()).unwrap();
        let b = compute_record_hash(GENESIS_PREV_HASH, &sample()).unwrap();
        assert_eq!(a, b);
        assert!(is_hash(&a));
    }

    #[test]
    fn prev_hash_changes_record_hash() {
        let other = "1".repeat(64);
        assert_ne!(
            compute_record_hash(GENESIS_PREV_HASH, &sample()).unwrap(),
            compute_record_hash(&other, &sample()).unwrap()
        );
    }

    #[test]
    fn every_field_changes_record_hash() {
        let base = compute_record_hash(GENESIS_PREV_HASH, &sample()).unwrap();
        let mutations: [fn(&mut RecordFields); 11] = [
            |r| r.actor_id.push('x'),
            |r| r.auth_method.push('x'),
            |r| r.accessed_at = "2026-07-03T01:00:01Z".into(),
            |r| r.client_addr = None,
            |r| r.target_system.push('x'),
            |r| r.target_object.push('x'),
            |r| r.subject_id = Some("member-2".into()),
            |r| r.task.push('x'),
            |r| r.action.push('x'),
            |r| r.outcome = Outcome::Denied,
            |r| r.correlation_id = None,
        ];
        for (i, m) in mutations.iter().enumerate() {
            let mut r = sample();
            m(&mut r);
            assert_ne!(
                compute_record_hash(GENESIS_PREV_HASH, &r).unwrap(),
                base,
                "mutation {i}"
            );
        }
    }

    /// The Java starter's canonical string: fields joined by `|`, null as "".
    fn java_pipe_join(prev: &str, r: &RecordFields) -> String {
        let o = |v: &Option<String>| v.clone().unwrap_or_default();
        format!(
            "{prev}{}|{}|{}|{}|{}|{}|{}",
            r.actor_id,
            r.accessed_at,
            o(&r.client_addr),
            o(&r.subject_id),
            r.task,
            r.target_object,
            r.outcome.as_str()
        )
    }

    #[test]
    fn pipe_in_field_collides_under_java_join_but_not_here() {
        let mut a = sample();
        a.subject_id = Some("member-1|회원정보".into());
        a.task = "조회".into();
        let mut b = sample();
        b.subject_id = Some("member-1".into());
        b.task = "회원정보|조회".into();
        assert_ne!(a, b);
        assert_eq!(
            java_pipe_join(GENESIS_PREV_HASH, &a),
            java_pipe_join(GENESIS_PREV_HASH, &b),
            "the Java-style join is ambiguous for these two records"
        );
        assert_ne!(
            compute_record_hash(GENESIS_PREV_HASH, &a).unwrap(),
            compute_record_hash(GENESIS_PREV_HASH, &b).unwrap()
        );
    }

    #[test]
    fn absent_optional_differs_from_empty_and_empty_is_rejected() {
        let mut absent = sample();
        absent.client_addr = None;
        let mut empty = sample();
        empty.client_addr = Some(String::new());
        assert_eq!(
            java_pipe_join(GENESIS_PREV_HASH, &absent),
            java_pipe_join(GENESIS_PREV_HASH, &empty)
        );
        assert_ne!(
            canonical_bytes(GENESIS_PREV_HASH, &absent).unwrap(),
            canonical_bytes(GENESIS_PREV_HASH, &empty).unwrap()
        );
        assert!(validate_fields(&empty).is_err());
        assert!(validate_fields(&absent).is_ok());
    }

    #[test]
    fn required_empty_string_rejected() {
        let mut r = sample();
        r.actor_id.clear();
        assert_eq!(validate_fields(&r).unwrap_err().field, "actor_id");
    }

    #[test]
    fn timestamp_accepts_utc_z_only() {
        for ok in [
            "2026-07-03T01:00:00Z",
            "2026-07-03T01:00:00.123Z",
            "2024-02-29T23:59:59.999999Z",
            "2026-07-03T01:00:00.123456789Z",
            "0001-01-01T00:00:00Z",
            "9999-12-31T23:59:59.9Z",
        ] {
            assert!(parse_accessed_at(ok).is_ok(), "{ok}");
        }
        for bad in [
            "2026-07-03T10:00:00+09:00",
            "2026-07-03T01:00:00+00:00",
            "2026-07-03T01:00:00-00:00",
            "2026-07-03T01:00:00",
            "2026-07-03 01:00:00Z",
            "2026-07-03t01:00:00z",
            "2026-07-03T01:00:00z",
            "2026-02-30T01:00:00Z",
            "2025-02-29T01:00:00Z",
            "2026-07-03T25:00:00Z",
            "2026-07-03",
            "1751504400",
            "",
            "0000-01-01T00:00:00Z",
            "2026-07-03T01:00:00.1234567891Z",
            "2026-07-03T01:00:00.Z",
            "2016-12-31T23:59:60Z",
            "2016-12-31T23:59:60.5Z",
            "+2026-07-03T01:00:00Z",
            "2026-7-03T01:00:00Z",
            "２０２６-07-03T01:00:00Z",
        ] {
            let err = parse_accessed_at(bad).unwrap_err();
            assert_eq!(err.field, "accessed_at");
            assert!(!err.reason.contains(bad) || bad.is_empty(), "{bad}");
        }
    }

    #[test]
    fn deny_unknown_fields() {
        let mut v = serde_json::to_value(sample()).unwrap();
        v["payload"] = serde_json::json!("SELECT * FROM customers WHERE id = 1");
        let err = serde_json::from_value::<RecordFields>(v).unwrap_err();
        assert!(err.to_string().contains("unknown field `payload`"), "{err}");
    }

    #[test]
    fn missing_required_field_rejected_missing_optional_accepted() {
        let mut v = serde_json::to_value(sample()).unwrap();
        v.as_object_mut().unwrap().remove("subject_id");
        v["correlation_id"] = serde_json::Value::Null;
        assert!(serde_json::from_value::<RecordFields>(v.clone()).is_ok());
        v.as_object_mut().unwrap().remove("task");
        assert!(serde_json::from_value::<RecordFields>(v).is_err());
    }

    #[test]
    fn unknown_outcome_rejected() {
        let mut v = serde_json::to_value(sample()).unwrap();
        v["outcome"] = serde_json::json!("FAILURE");
        assert!(serde_json::from_value::<RecordFields>(v).is_err());
    }

    #[test]
    fn duplicate_key_rejected() {
        let line = serde_json::to_string(&sample()).unwrap();
        let dup = line.replacen('{', "{\"task\":\"x\",", 1);
        assert!(serde_json::from_str::<RecordFields>(&dup).is_err());
    }

    #[test]
    fn append_rejects_bad_prev_hash() {
        assert!(append("ABC", vec![sample()]).is_err());
        assert!(append(&"A".repeat(64), vec![sample()]).is_err());
    }
}
