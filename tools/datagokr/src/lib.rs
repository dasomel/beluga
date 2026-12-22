//! data.go.kr (공공데이터포털) Open API handling for Beluga (Issue #77).
//!
//! A Rust port of the response handling in dasomel/egovframe-boot-starter-opendata
//! (Apache-2.0), extended where that starter has known gaps:
//!
//! - [`envelope`]: JSON *and* XML envelopes, including the XML `OpenAPI_ServiceResponse`
//!   service-error envelope, and items normalisation (array, single object, `""`, missing).
//! - [`result_code`]: the common result-code table, classified Ok / Retryable / Fail / Quarantine.
//! - [`decision`]: HTTP status + envelope -> one decision (HTTP 429/5xx are retried).
//! - [`pagination`]: page-number planning from `totalCount` / `numOfRows` with a max-pages guard.
//! - [`limits`]: token-bucket rate limiter, retry backoff, injectable clock.
//! - [`secret`]: the `serviceKey` (env or file only, encoded/decoded forms, redaction).
//! - [`fetch`]: the paged fetch loop over a [`fetch::Transport`]; [`http`] is the ureq/rustls one.
//!
//! No network access happens unless a caller runs [`fetch::run`] with [`http::UreqTransport`].

pub mod decision;
pub mod envelope;
pub mod fetch;
pub mod http;
pub mod limits;
pub mod pagination;
pub mod result_code;
pub mod secret;
