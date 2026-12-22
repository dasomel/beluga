//! data.go.kr common result codes (`header.resultCode`, or `cmmMsgHeader.returnReasonCode` in
//! the XML service-error envelope) and their classification.
//!
//! The table follows `EgovOpenApiResultCode` of dasomel/egovframe-boot-starter-opendata
//! (Apache-2.0). Differences, each on purpose:
//! - `03 NODATA_ERROR` is [`Class::Quarantine`], not a plain failure: an empty answer for a
//!   window that was expected to hold data must be looked at, not committed as zero rows and
//!   not retried.
//! - `21 TEMPORARILY_DISABLE_THE_SERVICEKEY_ERROR` is in the portal's common code list but
//!   missing from the Java enum (where it falls to UNKNOWN); here it is a named [`Class::Fail`].
//! - A missing result code is [`Class::Quarantine`] (the response does not have the expected
//!   shape); Java maps it to UNKNOWN, a failure. An unknown code stays [`Class::Fail`] as in Java.
//! - Codes are matched exactly after trimming (a single digit is read as `0N`). Some newer
//!   data.go.kr APIs answer success with `000` (or `0000`); that is an unknown code here and
//!   fails, as it does in Java (UNKNOWN). Accepting it needs an explicit, reviewed table entry.
//! - HTTP 429 and 5xx are retried in [`crate::decision`]; the Java client only retries on
//!   result codes and never sees the HTTP status.

/// What the caller should do with a response.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Class {
    /// Use the items.
    Ok,
    /// Transient: retry with backoff, within the retry budget and deadline.
    Retryable,
    /// Permanent for this request: stop, do not retry, fix configuration or request.
    Fail,
    /// The response is not usable as data and must be inspected: keep it aside, do not commit.
    Quarantine,
}

impl Class {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Ok => "ok",
            Self::Retryable => "retryable",
            Self::Fail => "fail",
            Self::Quarantine => "quarantine",
        }
    }
}

/// One row of the result-code table.
#[derive(Debug)]
pub struct CodeInfo {
    pub code: &'static str,
    pub name: &'static str,
    pub class: Class,
    /// Why it has this class.
    pub note: &'static str,
}

/// The data.go.kr common result codes.
pub const TABLE: &[CodeInfo] = &[
    CodeInfo {
        code: "00",
        name: "NORMAL_SERVICE",
        class: Class::Ok,
        note: "normal response",
    },
    CodeInfo {
        code: "01",
        name: "APPLICATION_ERROR",
        class: Class::Fail,
        note: "provider application error; Java treats it as not retryable",
    },
    CodeInfo {
        code: "02",
        name: "DB_ERROR",
        class: Class::Fail,
        note: "provider database error; likely to repeat, not retried (as Java)",
    },
    CodeInfo {
        code: "03",
        name: "NODATA_ERROR",
        class: Class::Quarantine,
        note: "no data for the request; quarantined for review instead of committing zero rows",
    },
    CodeInfo {
        code: "04",
        name: "HTTP_ERROR",
        class: Class::Retryable,
        note: "transient HTTP error at the provider",
    },
    CodeInfo {
        code: "05",
        name: "SERVICETIMEOUT_ERROR",
        class: Class::Retryable,
        note: "provider timed out; transient",
    },
    CodeInfo {
        code: "10",
        name: "INVALID_REQUEST_PARAMETER_ERROR",
        class: Class::Fail,
        note: "bad request parameter; fix the request",
    },
    CodeInfo {
        code: "11",
        name: "NO_MANDATORY_REQUEST_PARAMETERS_ERROR",
        class: Class::Fail,
        note: "mandatory parameter missing; fix the request",
    },
    CodeInfo {
        code: "12",
        name: "NO_OPENAPI_SERVICE_ERROR",
        class: Class::Fail,
        note: "service does not exist or was withdrawn; fix the endpoint",
    },
    CodeInfo {
        code: "20",
        name: "SERVICE_ACCESS_DENIED_ERROR",
        class: Class::Fail,
        note: "access denied; fix the subscription",
    },
    CodeInfo {
        code: "21",
        name: "TEMPORARILY_DISABLE_THE_SERVICEKEY_ERROR",
        class: Class::Fail,
        note: "key temporarily disabled by the portal; not in the Java enum, an operator must act",
    },
    CodeInfo {
        code: "22",
        name: "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR",
        class: Class::Retryable,
        note: "request quota exceeded; retried within the bounded budget (as Java)",
    },
    CodeInfo {
        code: "30",
        name: "SERVICE_KEY_IS_NOT_REGISTERED_ERROR",
        class: Class::Fail,
        note: "key not registered (also the symptom of a double-encoded key)",
    },
    CodeInfo {
        code: "31",
        name: "DEADLINE_HAS_EXPIRED_ERROR",
        class: Class::Fail,
        note: "subscription period expired",
    },
    CodeInfo {
        code: "32",
        name: "UNREGISTERED_IP_ERROR",
        class: Class::Fail,
        note: "caller IP not registered",
    },
    CodeInfo {
        code: "33",
        name: "UNSIGNED_CALL_ERROR",
        class: Class::Fail,
        note: "unsigned call; fix the request",
    },
    CodeInfo {
        code: "99",
        name: "UNKNOWN_ERROR",
        class: Class::Fail,
        note: "provider-reported unknown error (Java: UNKNOWN, not retryable)",
    },
];

/// Looks a code up after trimming; `"3"` is read as `"03"` (some JSON APIs send numbers).
pub fn lookup(code: &str) -> Option<&'static CodeInfo> {
    let code = code.trim();
    let normalized = if code.len() == 1 && code.as_bytes()[0].is_ascii_digit() {
        format!("0{code}")
    } else {
        code.to_string()
    };
    TABLE.iter().find(|info| info.code == normalized)
}

/// Classifies a result code into a class and a stable reason string.
pub fn classify(code: Option<&str>) -> (Class, String) {
    match code.map(str::trim) {
        None | Some("") => (Class::Quarantine, "missing_result_code".to_string()),
        Some(raw) => match lookup(raw) {
            Some(info) => (
                info.class,
                format!("result_code_{}_{}", info.code, info.name),
            ),
            None => (Class::Fail, "unknown_result_code".to_string()),
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_code_has_its_documented_class() {
        let expected = [
            ("00", Class::Ok),
            ("01", Class::Fail),
            ("02", Class::Fail),
            ("03", Class::Quarantine),
            ("04", Class::Retryable),
            ("05", Class::Retryable),
            ("10", Class::Fail),
            ("11", Class::Fail),
            ("12", Class::Fail),
            ("20", Class::Fail),
            ("21", Class::Fail),
            ("22", Class::Retryable),
            ("30", Class::Fail),
            ("31", Class::Fail),
            ("32", Class::Fail),
            ("33", Class::Fail),
            ("99", Class::Fail),
        ];
        assert_eq!(expected.len(), TABLE.len());
        for (code, class) in expected {
            assert_eq!(classify(Some(code)).0, class, "code {code}");
        }
    }

    #[test]
    fn retryable_set_matches_java_plus_nothing_else() {
        let retryable: Vec<&str> = TABLE
            .iter()
            .filter(|i| i.class == Class::Retryable)
            .map(|i| i.code)
            .collect();
        assert_eq!(retryable, ["04", "05", "22"]);
    }

    #[test]
    fn unknown_missing_and_numeric_codes() {
        assert_eq!(
            classify(Some("77")),
            (Class::Fail, "unknown_result_code".into())
        );
        assert_eq!(
            classify(None),
            (Class::Quarantine, "missing_result_code".into())
        );
        assert_eq!(classify(Some("000")).1, "unknown_result_code");
        assert_eq!(classify(Some("000")).0, Class::Fail);
        assert_eq!(classify(Some("0000")).0, Class::Fail);
        assert_eq!(classify(Some("  ")).0, Class::Quarantine);
        assert_eq!(classify(Some("3")).0, Class::Quarantine);
        assert_eq!(classify(Some(" 00 ")).0, Class::Ok);
        assert_eq!(
            classify(Some("30")).1,
            "result_code_30_SERVICE_KEY_IS_NOT_REGISTERED_ERROR"
        );
    }

    #[test]
    fn codes_are_unique() {
        let mut codes: Vec<&str> = TABLE.iter().map(|i| i.code).collect();
        codes.sort_unstable();
        codes.dedup();
        assert_eq!(codes.len(), TABLE.len());
    }
}
