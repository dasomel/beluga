//! One response -> one decision: HTTP status first, then the envelope and its result code.

use crate::envelope::{self, Envelope, Limits};
use crate::result_code::{self, Class};

/// The decision for one HTTP response.
#[derive(Clone, Debug, PartialEq)]
pub struct Decision {
    pub class: Class,
    /// Stable snake_case reason (never body content).
    pub reason: String,
    /// The parsed envelope, when the body parsed.
    pub envelope: Option<Envelope>,
}

/// Decides what to do with a response.
///
/// Order:
/// 1. HTTP 429 and 5xx -> `Retryable` (`http_<status>`), whatever the body says. The Java
///    starter never retries on HTTP status; data.go.kr's gateway answers overload with 5xx.
/// 2. Any other non-2xx -> `Fail` (`http_<status>`); a parseable error envelope adds its result
///    code to the reason (the portal often sends `cmmMsgHeader` with 4xx).
/// 3. 2xx: an unparseable body -> `Quarantine` (the parse reason); otherwise the result code
///    decides (see [`crate::result_code`]).
pub fn decide(status: u16, body: &[u8]) -> Decision {
    decide_with(status, body, &Limits::default())
}

/// [`decide`] with explicit parse limits.
pub fn decide_with(status: u16, body: &[u8], limits: &Limits) -> Decision {
    if status == 429 || (500..=599).contains(&status) {
        return Decision {
            class: Class::Retryable,
            reason: format!("http_{status}"),
            envelope: None,
        };
    }
    if !(200..=299).contains(&status) {
        let envelope = envelope::parse_with(body, limits).ok();
        let code_reason = envelope
            .as_ref()
            .and_then(|e| e.result_code.as_deref())
            .map(|c| result_code::classify(Some(c)).1);
        let reason = match code_reason {
            Some(r) => format!("http_{status}_{r}"),
            None => format!("http_{status}"),
        };
        return Decision {
            class: Class::Fail,
            reason,
            envelope,
        };
    }
    match envelope::parse_with(body, limits) {
        Err(e) => Decision {
            class: Class::Quarantine,
            reason: e.reason(),
            envelope: None,
        },
        Ok(env) => {
            let (class, reason) = result_code::classify(env.result_code.as_deref());
            Decision {
                class,
                reason,
                envelope: Some(env),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const OK: &[u8] = br#"{"response":{"header":{"resultCode":"00"},"body":{"items":""}}}"#;

    #[test]
    fn http_status_classes() {
        for s in [429, 500, 502, 503, 504, 599] {
            assert_eq!(decide(s, OK).class, Class::Retryable, "{s}");
        }
        for s in [301, 400, 401, 403, 404] {
            assert_eq!(decide(s, b"").class, Class::Fail, "{s}");
        }
        assert_eq!(decide(204, b"").reason, "empty_body");
        assert_eq!(decide(200, OK).class, Class::Ok);
    }

    #[test]
    fn non_2xx_with_service_error_envelope_names_the_code() {
        let xml = b"<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>";
        let d = decide(401, xml);
        assert_eq!(d.class, Class::Fail);
        assert_eq!(
            d.reason,
            "http_401_result_code_30_SERVICE_KEY_IS_NOT_REGISTERED_ERROR"
        );
    }

    #[test]
    fn unparseable_2xx_is_quarantined() {
        let d = decide(200, b"<html>maintenance</html>");
        assert_eq!(
            (d.class, d.reason.as_str()),
            (Class::Quarantine, "no_envelope")
        );
    }
}
