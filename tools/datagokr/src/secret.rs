//! The data.go.kr `serviceKey`: loading, encoded/decoded normalisation, and redaction.
//!
//! Rules (Issue #77):
//! - The key is read from an environment variable or a file (a Kubernetes Secret mount),
//!   never from the command line.
//! - [`ServiceKey`] has no `Display`; its `Debug` prints `ServiceKey(REDACTED)`. Errors never
//!   carry the key or any part of it.
//! - The portal issues every key in two forms: the "Encoding" key (already percent-encoded,
//!   e.g. `abc%2Bdef%3D%3D`) and the "Decoding" key (`abc+def==`). Sending the encoded key
//!   through a client that encodes again yields `%252B` (double encoding); sending the decoded
//!   key unencoded makes the server read `+` as a space. Both fail with result code 30. This
//!   module always stores the decoded form and percent-encodes it exactly once on the wire.

use std::fmt;
use std::path::Path;

use zeroize::Zeroize;

/// Replacement text for anything secret in logs, errors and URLs.
pub const REDACTED: &str = "REDACTED";

/// Longest key accepted (data.go.kr keys are well under 200 characters).
const MAX_KEY_LEN: usize = 1024;

/// Which form the configured key is in.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum KeyForm {
    /// Contains `%` -> encoded, otherwise decoded. Unambiguous for portal keys: a decoded key
    /// is base64 or hex and never contains `%`, and an encoded key always escapes `+ / =`.
    Auto,
    /// The portal's "Encoding" key (percent-encoded once).
    Encoded,
    /// The portal's "Decoding" key (raw).
    Decoded,
}

impl KeyForm {
    pub fn parse(text: &str) -> Option<Self> {
        match text {
            "auto" => Some(Self::Auto),
            "encoded" => Some(Self::Encoded),
            "decoded" => Some(Self::Decoded),
            _ => None,
        }
    }
}

/// Why a key could not be loaded. Display never includes the key or a fragment of it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum KeyError {
    EnvMissing(String),
    EnvNotUnicode(String),
    FileUnreadable(std::io::ErrorKind),
    Empty,
    TooLong,
    /// Character outside visible ASCII at this 0-based position (the character is not shown).
    InvalidCharacter(usize),
    /// A `%` not followed by two hex digits.
    BadPercentEncoding,
    /// Still contains `%` after one decode: the key was encoded twice.
    DoubleEncoded,
    /// The declared form does not fit the value.
    FormMismatch(&'static str),
}

impl fmt::Display for KeyError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::EnvMissing(var) => write!(f, "service key environment variable {var} is not set"),
            Self::EnvNotUnicode(var) => {
                write!(
                    f,
                    "service key environment variable {var} is not valid unicode"
                )
            }
            Self::FileUnreadable(kind) => write!(f, "service key file is not readable ({kind:?})"),
            Self::Empty => write!(f, "service key is empty"),
            Self::TooLong => write!(f, "service key is longer than {MAX_KEY_LEN} characters"),
            Self::InvalidCharacter(pos) => write!(
                f,
                "service key has a character outside visible ASCII at position {pos}"
            ),
            Self::BadPercentEncoding => {
                write!(
                    f,
                    "service key has a '%' that is not followed by two hex digits"
                )
            }
            Self::DoubleEncoded => write!(
                f,
                "service key is percent-encoded twice; configure the portal's Encoding or Decoding key as issued"
            ),
            Self::FormMismatch(why) => write!(f, "service key form mismatch: {why}"),
        }
    }
}

impl std::error::Error for KeyError {}

/// A data.go.kr service key, held in decoded form and wiped on drop.
#[derive(Clone)]
pub struct ServiceKey {
    decoded: String,
}

impl fmt::Debug for ServiceKey {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "ServiceKey({REDACTED})")
    }
}

impl Drop for ServiceKey {
    fn drop(&mut self) {
        self.decoded.zeroize();
    }
}

impl ServiceKey {
    /// Builds a key from a value in the given form. Surrounding whitespace (for example the
    /// trailing newline of a Secret file) is removed first.
    pub fn new(value: &str, form: KeyForm) -> Result<Self, KeyError> {
        let value = value.trim();
        if value.is_empty() {
            return Err(KeyError::Empty);
        }
        if value.len() > MAX_KEY_LEN {
            return Err(KeyError::TooLong);
        }
        check_visible_ascii(value)?;
        let form = match form {
            KeyForm::Auto if value.contains('%') => KeyForm::Encoded,
            KeyForm::Auto => KeyForm::Decoded,
            other => other,
        };
        let decoded = match form {
            KeyForm::Decoded => {
                if value.contains('%') {
                    return Err(KeyError::FormMismatch(
                        "a decoded key cannot contain '%'; use the encoded form",
                    ));
                }
                value.to_string()
            }
            KeyForm::Encoded => {
                if value.bytes().any(|b| !is_unreserved(b) && b != b'%') {
                    return Err(KeyError::FormMismatch(
                        "an encoded key may hold only unreserved characters and %XX escapes",
                    ));
                }
                let decoded = percent_decode(value)?;
                check_visible_ascii(&decoded)?;
                // A decoded portal key never contains '%': one left after decoding means the
                // value was encoded twice (`%252B` -> `%2B`).
                if decoded.contains('%') {
                    return Err(KeyError::DoubleEncoded);
                }
                decoded
            }
            KeyForm::Auto => unreachable!("resolved above"),
        };
        Ok(Self { decoded })
    }

    /// Reads the key from an environment variable.
    pub fn from_env(var: &str, form: KeyForm) -> Result<Self, KeyError> {
        match std::env::var(var) {
            Ok(mut value) => {
                let key = Self::new(&value, form);
                value.zeroize();
                key
            }
            Err(std::env::VarError::NotPresent) => Err(KeyError::EnvMissing(var.to_string())),
            Err(std::env::VarError::NotUnicode(_)) => Err(KeyError::EnvNotUnicode(var.to_string())),
        }
    }

    /// Reads the key from a file, for example a Kubernetes Secret volume mount.
    pub fn from_file(path: &Path, form: KeyForm) -> Result<Self, KeyError> {
        let mut bytes = std::fs::read(path).map_err(|e| KeyError::FileUnreadable(e.kind()))?;
        let result = match std::str::from_utf8(&bytes) {
            Ok(text) => Self::new(text, form),
            Err(e) => Err(KeyError::InvalidCharacter(e.valid_up_to())),
        };
        bytes.zeroize();
        result
    }

    /// The key percent-encoded exactly once, for the query string.
    pub(crate) fn wire_value(&self) -> String {
        percent_encode(&self.decoded)
    }

    /// Replaces every occurrence of the key in `text` with `REDACTED`. See
    /// [`ServiceKey::scrub_bytes`] for exactly which spellings are recognised.
    pub fn scrub(&self, text: &str) -> String {
        // Only ASCII runs are replaced by ASCII, so the result stays valid UTF-8.
        String::from_utf8(self.scrub_bytes(text.as_bytes()))
            .unwrap_or_else(|_| REDACTED.to_string())
    }

    /// Replaces occurrences of the key in raw bytes (quarantined bodies) with `REDACTED`.
    ///
    /// A match is the whole key, character by character, where each character may appear as:
    /// - itself (the key's letters are case-sensitive and never case-folded);
    /// - a percent escape `%HH` with upper- or lower-case hex (`%2B`, `%2b`);
    /// - a double-encoded escape `%25HH`, either hex case (`%252B`, `%252b`);
    /// - for `/` also the JSON escape `\/`;
    /// - for `+` also a space (form decoding).
    ///
    /// Spellings may mix within one occurrence. Not recognised: JSON `\uXXXX` escapes, HTML
    /// entities, triple encoding, other transformations (base64, hashes) and partial keys.
    pub fn scrub_bytes(&self, data: &[u8]) -> Vec<u8> {
        let key = self.decoded.as_bytes();
        let mut out = Vec::with_capacity(data.len());
        let mut i = 0;
        while i < data.len() {
            match match_key_at(data, i, key) {
                Some(end) => {
                    out.extend_from_slice(REDACTED.as_bytes());
                    i = end;
                }
                None => {
                    out.push(data[i]);
                    i += 1;
                }
            }
        }
        out
    }
}

/// `%HH` (either hex case) encoding `byte` at `text[i..]`; returns the length matched.
fn escape_len(text: &[u8], i: usize, byte: u8) -> Option<usize> {
    if text.get(i) != Some(&b'%') {
        return None;
    }
    let hi = text.get(i + 1).copied().and_then(hex_value)?;
    let lo = text.get(i + 2).copied().and_then(hex_value)?;
    (hi << 4 | lo == byte).then_some(3)
}

/// One key byte at `text[i..]` in any recognised spelling; returns the length matched.
fn char_len(text: &[u8], i: usize, byte: u8) -> Option<usize> {
    let first = *text.get(i)?;
    if first == byte {
        return Some(1);
    }
    if first == b'%' {
        if let Some(n) = escape_len(text, i, byte) {
            return Some(n);
        }
        // %25HH: '%' itself encoded, then HH.
        if escape_len(text, i, b'%').is_some() {
            let hi = text.get(i + 3).copied().and_then(hex_value)?;
            let lo = text.get(i + 4).copied().and_then(hex_value)?;
            return (hi << 4 | lo == byte).then_some(5);
        }
        return None;
    }
    match (byte, first) {
        (b'/', b'\\') if text.get(i + 1) == Some(&b'/') => Some(2),
        (b'+', b' ') => Some(1),
        _ => None,
    }
}

/// End offset when the whole key starts at `text[i]`.
fn match_key_at(text: &[u8], mut i: usize, key: &[u8]) -> Option<usize> {
    if key.is_empty() {
        return None;
    }
    for &b in key {
        i += char_len(text, i, b)?;
    }
    Some(i)
}

fn check_visible_ascii(value: &str) -> Result<(), KeyError> {
    match value.bytes().position(|b| !(0x21..=0x7e).contains(&b)) {
        Some(pos) => Err(KeyError::InvalidCharacter(pos)),
        None => Ok(()),
    }
}

/// RFC 3986 unreserved characters: never escaped.
pub(crate) fn is_unreserved(b: u8) -> bool {
    b.is_ascii_alphanumeric() || matches!(b, b'-' | b'.' | b'_' | b'~')
}

/// Percent-encodes every byte that is not unreserved (upper-case hex, like the portal).
pub fn percent_encode(text: &str) -> String {
    let mut out = String::with_capacity(text.len() * 3);
    for &b in text.as_bytes() {
        if is_unreserved(b) {
            out.push(b as char);
        } else {
            out.push('%');
            out.push(char::from(b"0123456789ABCDEF"[usize::from(b >> 4)]));
            out.push(char::from(b"0123456789ABCDEF"[usize::from(b & 0x0f)]));
        }
    }
    out
}

fn hex_value(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn percent_decode(text: &str) -> Result<String, KeyError> {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' {
            let hi = bytes.get(i + 1).copied().and_then(hex_value);
            let lo = bytes.get(i + 2).copied().and_then(hex_value);
            match (hi, lo) {
                (Some(hi), Some(lo)) => out.push(hi << 4 | lo),
                _ => return Err(KeyError::BadPercentEncoding),
            }
            i += 3;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8(out).map_err(|e| KeyError::InvalidCharacter(e.utf8_error().valid_up_to()))
}

/// True for query parameter names that plausibly carry a credential. Heuristic: a name list,
/// not a guarantee. `keyword` (a common data.go.kr search parameter) is deliberately not matched.
pub fn is_sensitive_name(name: &str) -> bool {
    let flat: String = name
        .chars()
        .filter(|c| !matches!(c, '-' | '_' | '.' | ' '))
        .flat_map(char::to_lowercase)
        .collect();
    const EXACT: &[&str] = &["key", "sig", "auth", "pwd", "pass", "jwt", "sk", "ak"];
    const PARTS: &[&str] = &[
        "servicekey",
        "apikey",
        "authkey",
        "accesskey",
        "secretkey",
        "token",
        "secret",
        "password",
        "passwd",
        "signature",
        "credential",
        "bearer",
    ];
    EXACT.contains(&flat.as_str()) || PARTS.iter().any(|p| flat.contains(p))
}

/// Redacts a URL for logs and errors: drops userinfo and the fragment, replaces values of
/// credential-like query names with `REDACTED`, and replaces bare query items (no `=`).
/// It cannot see secrets under names the heuristic does not know or inside the path; the
/// fetch path therefore never puts the key anywhere but the `serviceKey` query value and
/// additionally scrubs every logged line with [`ServiceKey::scrub`].
pub fn redact_url(url: &str) -> String {
    let without_fragment = url.split('#').next().unwrap_or("");
    let (base, query) = match without_fragment.split_once('?') {
        Some((b, q)) => (b, Some(q)),
        None => (without_fragment, None),
    };
    let base = match base.split_once("://") {
        Some((scheme, rest)) => {
            let (authority, path) = match rest.find('/') {
                Some(i) => rest.split_at(i),
                None => (rest, ""),
            };
            let host = authority.rsplit('@').next().unwrap_or("");
            format!("{scheme}://{host}{path}")
        }
        None => base.to_string(),
    };
    match query {
        None => base,
        Some(q) => {
            let items: Vec<String> = q
                .split('&')
                .filter(|item| !item.is_empty())
                .map(|item| match item.split_once('=') {
                    Some((name, value)) => {
                        let decoded_name =
                            percent_decode(name).unwrap_or_else(|_| name.to_string());
                        if is_sensitive_name(&decoded_name) {
                            format!("{name}={REDACTED}")
                        } else {
                            format!("{name}={value}")
                        }
                    }
                    None => REDACTED.to_string(),
                })
                .collect();
            format!("{base}?{}", items.join("&"))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const DECODED: &str = "Ab3+x/Yz9==";
    const ENCODED: &str = "Ab3%2Bx%2FYz9%3D%3D";

    #[test]
    fn auto_detects_both_portal_forms_and_encodes_once() {
        let from_decoded = ServiceKey::new(DECODED, KeyForm::Auto).unwrap();
        let from_encoded = ServiceKey::new(ENCODED, KeyForm::Auto).unwrap();
        assert_eq!(from_decoded.wire_value(), ENCODED);
        assert_eq!(from_encoded.wire_value(), ENCODED);
        assert!(
            !from_encoded.wire_value().contains("%25"),
            "no double encoding"
        );
    }

    #[test]
    fn hex_key_is_identical_in_both_forms() {
        let hex = "0123456789abcdef0123456789abcdef";
        for form in [KeyForm::Auto, KeyForm::Encoded, KeyForm::Decoded] {
            assert_eq!(ServiceKey::new(hex, form).unwrap().wire_value(), hex);
        }
    }

    #[test]
    fn lower_case_hex_escapes_are_accepted() {
        let key = ServiceKey::new("Ab3%2bx%2fYz9%3d%3d", KeyForm::Encoded).unwrap();
        assert_eq!(key.wire_value(), ENCODED);
    }

    #[test]
    fn double_encoded_key_is_refused() {
        let err = ServiceKey::new("Ab3%252Bx", KeyForm::Auto).unwrap_err();
        assert_eq!(err, KeyError::DoubleEncoded);
        let err = ServiceKey::new("Ab3%25", KeyForm::Encoded).unwrap_err();
        assert_eq!(err, KeyError::DoubleEncoded);
    }

    #[test]
    fn form_mismatches_are_refused() {
        assert!(matches!(
            ServiceKey::new(ENCODED, KeyForm::Decoded),
            Err(KeyError::FormMismatch(_))
        ));
        assert!(matches!(
            ServiceKey::new(DECODED, KeyForm::Encoded),
            Err(KeyError::FormMismatch(_))
        ));
        assert_eq!(
            ServiceKey::new("abc%2", KeyForm::Encoded).unwrap_err(),
            KeyError::BadPercentEncoding
        );
    }

    #[test]
    fn whitespace_is_trimmed_and_inner_whitespace_refused() {
        let key = ServiceKey::new(&format!("{DECODED}\n"), KeyForm::Auto).unwrap();
        assert_eq!(key.wire_value(), ENCODED);
        assert_eq!(
            ServiceKey::new("ab cd", KeyForm::Auto).unwrap_err(),
            KeyError::InvalidCharacter(2)
        );
        assert_eq!(
            ServiceKey::new(" \n", KeyForm::Auto).unwrap_err(),
            KeyError::Empty
        );
    }

    #[test]
    fn debug_never_shows_the_key() {
        let key = ServiceKey::new(DECODED, KeyForm::Auto).unwrap();
        let debug = format!("{key:?} {:?}", Some(&key));
        assert_eq!(debug, "ServiceKey(REDACTED) Some(ServiceKey(REDACTED))");
        for part in ["Ab3", "Yz9", ENCODED] {
            assert!(!debug.contains(part));
        }
    }

    #[test]
    fn errors_never_contain_the_value() {
        let secret = "Zq9%ZZsecretvalue";
        for form in [KeyForm::Auto, KeyForm::Encoded, KeyForm::Decoded] {
            if let Err(e) = ServiceKey::new(secret, form) {
                let text = format!("{e} {e:?}");
                assert!(!text.contains("Zq9"), "{text}");
                assert!(!text.contains("secretvalue"), "{text}");
            }
        }
        let e = ServiceKey::new("abc\u{7f}secretvalue", KeyForm::Auto).unwrap_err();
        assert!(!format!("{e} {e:?}").contains("secretvalue"));
    }

    /// Inputs are written out by hand, independent of the code under test.
    #[test]
    fn scrub_covers_the_documented_spellings() {
        let key = ServiceKey::new(DECODED, KeyForm::Auto).unwrap(); // Ab3+x/Yz9==
        for spelled in [
            "Ab3+x/Yz9==",
            "Ab3%2Bx%2FYz9%3D%3D",
            "Ab3%2bx%2fYz9%3d%3d",
            "Ab3%2Bx%2fYz9%3d%3D",
            "Ab3+x\\/Yz9==",
            "Ab3%252Bx%252FYz9%253D%253D",
            "Ab3%252bx%252fYz9%253d%253d",
            "Ab3 x/Yz9==",
            "Ab3+x%2FYz9==",
            "%41b3+x/Yz9==",
        ] {
            let text = format!("<a>{spelled}</a>");
            assert_eq!(key.scrub(&text), "<a>REDACTED</a>", "{spelled}");
            assert_eq!(
                key.scrub_bytes(text.as_bytes()),
                b"<a>REDACTED</a>",
                "{spelled}"
            );
        }
    }

    #[test]
    fn scrub_leaves_other_text_alone() {
        let key = ServiceKey::new(DECODED, KeyForm::Auto).unwrap();
        for other in [
            "ab3+x/Yz9==", // the key's own letters are case-sensitive
            "AB3+X/YZ9==",
            "Ab3+x/Yz", // partial key
            "Ab3-x/Yz9==",
            "Ab3%2Cx/Yz9==",
            "Ab3%2Gx/Yz9==",
            "plain text 한글 %",
        ] {
            assert_eq!(key.scrub(other), other, "{other}");
        }
        assert_eq!(
            key.scrub("x Ab3+x/Yz9==Ab3%2bx%2fYz9%3d%3d y"),
            "x REDACTEDREDACTED y"
        );
    }

    #[test]
    fn file_source_trims_the_trailing_newline() {
        let dir = std::env::temp_dir().join(format!("datagokr-key-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("serviceKey");
        std::fs::write(&path, format!("{ENCODED}\n")).unwrap();
        let key = ServiceKey::from_file(&path, KeyForm::Auto).unwrap();
        assert_eq!(key.wire_value(), ENCODED);
        let missing = ServiceKey::from_file(&dir.join("absent"), KeyForm::Auto).unwrap_err();
        assert_eq!(
            missing,
            KeyError::FileUnreadable(std::io::ErrorKind::NotFound)
        );
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn sensitive_names() {
        for name in [
            "serviceKey",
            "ServiceKey",
            "service_key",
            "apiKey",
            "key",
            "access_token",
            "authKey",
        ] {
            assert!(is_sensitive_name(name), "{name}");
        }
        for name in [
            "keyword",
            "pageNo",
            "numOfRows",
            "_type",
            "dataType",
            "stationName",
        ] {
            assert!(!is_sensitive_name(name), "{name}");
        }
    }

    #[test]
    fn redact_url_hides_credentials_userinfo_and_fragment() {
        let url = format!(
            "https://user:pw@apis.data.go.kr/1360000/Svc/getList?serviceKey={ENCODED}&pageNo=2&bare#frag"
        );
        assert_eq!(
            redact_url(&url),
            "https://apis.data.go.kr/1360000/Svc/getList?serviceKey=REDACTED&pageNo=2&REDACTED"
        );
        assert_eq!(
            redact_url("https://h.example/p?Service%4Bey=x"),
            "https://h.example/p?Service%4Bey=REDACTED"
        );
    }
}
