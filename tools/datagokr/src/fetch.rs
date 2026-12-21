//! The paged fetch loop: request building, rate limit, retries, deadlines, page checks.
//! The HTTP transport is a trait so the loop is tested offline with scripted responses.

use std::time::Duration;

use serde_json::Value;

use crate::decision::decide_with;
use crate::envelope::Envelope;
use crate::envelope::Limits;
use crate::limits::{Clock, RetryPolicy, TokenBucket};
use crate::pagination::PagePlan;
use crate::result_code::Class;
use crate::secret::{REDACTED, ServiceKey, is_sensitive_name, percent_encode};

/// One HTTP response as the loop needs it.
#[derive(Clone, Debug)]
pub struct HttpResponse {
    pub status: u16,
    pub retry_after: Option<Duration>,
    pub body: Vec<u8>,
}

/// Transport failures by kind only: no message text, so nothing from a URL can leak.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TransportError {
    Timeout,
    Connect,
    Dns,
    Tls,
    BodyTooLarge,
    Protocol,
    Other,
}

impl TransportError {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Timeout => "timeout",
            Self::Connect => "connect",
            Self::Dns => "dns",
            Self::Tls => "tls",
            Self::BodyTooLarge => "body_too_large",
            Self::Protocol => "protocol",
            Self::Other => "other",
        }
    }

    /// Timeouts, connection and DNS failures are retried (GET is idempotent). TLS failures,
    /// oversized bodies and anything unknown are not.
    pub fn retryable(self) -> bool {
        matches!(
            self,
            Self::Timeout | Self::Connect | Self::Dns | Self::Protocol
        )
    }
}

/// Performs one GET. `url` carries the key: implementations must not log or echo it.
pub trait Transport {
    fn get(&mut self, url: &str, timeout: Duration) -> Result<HttpResponse, TransportError>;
}

/// A validated endpoint: `https://host[:port]/path` without query, fragment or userinfo.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Endpoint(String);

impl Endpoint {
    /// Plain `http` is accepted only when `allow_plaintext_loopback` is set and the host is
    /// `127.0.0.1`, `[::1]` or `localhost` (offline tests).
    pub fn parse(url: &str, allow_plaintext_loopback: bool) -> Result<Self, String> {
        if url.bytes().any(|b| !(0x21..=0x7e).contains(&b)) {
            return Err("endpoint must be printable ASCII without spaces".into());
        }
        if url.contains('?') || url.contains('#') {
            return Err("endpoint must not carry a query or fragment; use --param".into());
        }
        let (scheme, rest) = url
            .split_once("://")
            .ok_or_else(|| "endpoint must be an absolute URL".to_string())?;
        let authority = rest.split('/').next().unwrap_or("");
        if authority.is_empty() || authority.contains('@') {
            return Err("endpoint must have a host and no userinfo".into());
        }
        match scheme {
            "https" => {}
            "http" if allow_plaintext_loopback => {
                let host = authority
                    .strip_prefix('[')
                    .and_then(|a| a.split_once(']'))
                    .map(|(h, _)| h)
                    .unwrap_or_else(|| authority.split(':').next().unwrap_or(""));
                if !matches!(host, "127.0.0.1" | "::1" | "localhost") {
                    return Err("plain http is allowed only for a loopback host".into());
                }
            }
            _ => return Err("endpoint must use https".into()),
        }
        Ok(Self(url.to_string()))
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

/// Settings of one fetch run.
#[derive(Clone, Debug)]
pub struct FetchConfig {
    pub endpoint: Endpoint,
    /// Extra query parameters, decoded values; they are percent-encoded once here.
    pub params: Vec<(String, String)>,
    pub key_param: String,
    pub page_param: String,
    pub rows_param: String,
    /// Requested `numOfRows`.
    pub rows: u64,
    pub max_pages: u64,
    pub retry: RetryPolicy,
    /// Bound of one attempt (connect, headers and body).
    pub request_timeout: Duration,
    /// Bound of the whole run: every attempt, backoff and rate-limit wait.
    pub deadline: Duration,
    pub rate_per_sec: f64,
    pub burst: u32,
    /// Most items accepted on one page (also caps the XML tree, see [`Limits`]).
    pub max_items_per_page: usize,
}

impl FetchConfig {
    pub fn new(endpoint: Endpoint) -> Self {
        Self {
            endpoint,
            params: Vec::new(),
            key_param: "serviceKey".into(),
            page_param: "pageNo".into(),
            rows_param: "numOfRows".into(),
            rows: 100,
            max_pages: 1000,
            retry: RetryPolicy::default(),
            request_timeout: Duration::from_secs(10),
            deadline: Duration::from_secs(300),
            rate_per_sec: 5.0,
            burst: 1,
            max_items_per_page: Limits::default().max_items,
        }
    }

    /// Rejects parameters that would carry a credential or collide with the managed ones.
    pub fn validate(&self) -> Result<(), String> {
        if self.rows == 0 {
            return Err("rows must be at least 1".into());
        }
        if self.max_items_per_page == 0 || self.rows > self.max_items_per_page as u64 {
            return Err("rows must be between 1 and max-items-per-page".into());
        }
        if self.max_pages == 0 {
            return Err("max-pages must be at least 1".into());
        }
        if self.request_timeout.is_zero() || self.deadline.is_zero() {
            return Err("timeouts and the deadline must be positive".into());
        }
        let managed = [&self.key_param, &self.page_param, &self.rows_param];
        for (name, _) in &self.params {
            if name.is_empty() {
                return Err("parameter name must not be empty".into());
            }
            if managed.iter().any(|m| m.eq_ignore_ascii_case(name)) {
                return Err(format!(
                    "parameter {name} is set by the tool, not by --param"
                ));
            }
            if is_sensitive_name(name) {
                // The value is deliberately not echoed.
                return Err(format!(
                    "parameter {name} looks like a credential; the service key comes only from --service-key-env or --service-key-file"
                ));
            }
        }
        Ok(())
    }

    /// Parse limits for one page body.
    pub fn limits(&self) -> Limits {
        Limits::for_items(self.max_items_per_page)
    }

    /// The URL sent (with the key) and the URL logged (key replaced by `REDACTED`), built from
    /// the same parameter list. Order: key first (as the Java client), then `params`, then page.
    pub fn urls(&self, key: &ServiceKey, page: u64) -> (String, String) {
        let rest: Vec<String> = self
            .params
            .iter()
            .map(|(k, v)| (k.as_str(), v.clone()))
            .chain([
                (self.page_param.as_str(), page.to_string()),
                (self.rows_param.as_str(), self.rows.to_string()),
            ])
            .map(|(k, v)| format!("{}={}", percent_encode(k), percent_encode(&v)))
            .collect();
        let key_name = percent_encode(&self.key_param);
        let base = self.endpoint.as_str();
        let tail = rest.join("&");
        let wire = format!("{base}?{key_name}={}&{tail}", key.wire_value());
        let display = format!("{base}?{key_name}={REDACTED}&{tail}");
        (wire, display)
    }
}

/// How a run ended.
#[derive(Clone, Debug, PartialEq)]
pub enum Outcome {
    /// Every planned page was read and checked; `items` were handed to the sink.
    Complete {
        total_count: u64,
        pages: u64,
        items: u64,
    },
    /// A response is not usable as data. `body` is the raw response with the key scrubbed.
    Quarantined {
        reason: String,
        page: u64,
        body: Option<Vec<u8>>,
    },
    /// Stopped: permanent error, retries exhausted, deadline, guard.
    Failed { reason: String, page: u64 },
}

impl Outcome {
    pub fn class(&self) -> Class {
        match self {
            Self::Complete { .. } => Class::Ok,
            Self::Quarantined { .. } => Class::Quarantine,
            Self::Failed { .. } => Class::Fail,
        }
    }
}

enum Stop {
    Quarantine(String, Option<Vec<u8>>),
    Fail(String),
}

/// Runs a paged fetch. Items go to `sink` page by page; on anything but `Complete` the caller
/// must discard what the sink received. `log` gets one line per attempt, already redacted.
pub fn run(
    cfg: &FetchConfig,
    key: &ServiceKey,
    transport: &mut dyn Transport,
    clock: &dyn Clock,
    sink: &mut dyn FnMut(&Value) -> std::io::Result<()>,
    log: &mut dyn FnMut(&str),
) -> Outcome {
    if let Err(e) = cfg.validate() {
        return Outcome::Failed {
            reason: format!("invalid_config: {e}"),
            page: 0,
        };
    }
    let mut bucket = match TokenBucket::new(cfg.rate_per_sec, cfg.burst) {
        Ok(b) => b,
        Err(e) => {
            return Outcome::Failed {
                reason: format!("invalid_config: {e}"),
                page: 0,
            };
        }
    };
    let deadline = clock.now().saturating_add(cfg.deadline);
    let mut log = |line: &str| log(&key.scrub(line));
    let mut fetch = |page: u64, log: &mut dyn FnMut(&str)| -> Result<Envelope, Stop> {
        fetch_page(cfg, key, transport, clock, &mut bucket, deadline, page, log)
    };
    let mut emit = |items: &[Value]| -> Result<(), Stop> {
        for item in items {
            sink(item).map_err(|e| Stop::Fail(format!("sink_error_{:?}", e.kind())))?;
        }
        Ok(())
    };
    let stopped = |stop: Stop, page: u64| match stop {
        Stop::Quarantine(reason, body) => Outcome::Quarantined { reason, page, body },
        Stop::Fail(reason) => Outcome::Failed { reason, page },
    };

    let first = match fetch(1, &mut log) {
        Ok(env) => env,
        Err(stop) => return stopped(stop, 1),
    };
    let rows = first.num_of_rows.unwrap_or(cfg.rows);
    let total = match first.total_count {
        Some(t) => t,
        // Java falls back to the item count. Safe only when the page is clearly the last one.
        None if (first.items.len() as u64) < rows => first.items.len() as u64,
        None => return stopped(Stop::Quarantine("missing_total_count".into(), None), 1),
    };
    if rows != cfg.rows {
        log(&format!(
            "server page size {rows} differs from requested {}",
            cfg.rows
        ));
    }
    let plan = match PagePlan::new(total, rows, cfg.max_pages) {
        Ok(p) => p,
        Err(e) => {
            let stop = match e {
                crate::pagination::PlanError::ZeroRows => Stop::Quarantine(e.reason().into(), None),
                _ => Stop::Fail(e.reason().into()),
            };
            return stopped(stop, 1);
        }
    };
    let check = |env: &Envelope, page: u64| -> Result<(), Stop> {
        if env.page_no.is_some_and(|p| p != page) {
            return Err(Stop::Quarantine("page_no_mismatch".into(), None));
        }
        // The plan uses the page size the server reported on page 1; a later page that reports
        // another size would shift the offsets.
        if env.num_of_rows.is_some_and(|r| r != rows) {
            return Err(Stop::Quarantine("num_of_rows_changed".into(), None));
        }
        if env.total_count.is_some_and(|t| t != total) {
            return Err(Stop::Quarantine("total_count_changed".into(), None));
        }
        if env.items.len() as u64 != plan.expected_items_on(page) && !(plan.pages == 0 && page == 1)
        {
            return Err(Stop::Quarantine("page_item_count_mismatch".into(), None));
        }
        if plan.pages == 0 && !env.items.is_empty() {
            return Err(Stop::Quarantine("items_with_zero_total_count".into(), None));
        }
        Ok(())
    };
    if let Err(stop) = check(&first, 1).and_then(|()| emit(&first.items)) {
        return stopped(stop, 1);
    }
    let mut received = first.items.len() as u64;
    for page in plan.page_numbers().skip(1) {
        let env = match fetch(page, &mut log) {
            Ok(env) => env,
            Err(stop) => return stopped(stop, page),
        };
        if let Err(stop) = check(&env, page).and_then(|()| emit(&env.items)) {
            return stopped(stop, page);
        }
        received += env.items.len() as u64;
    }
    if received != total {
        return stopped(
            Stop::Quarantine("count_mismatch".into(), None),
            plan.pages.max(1),
        );
    }
    Outcome::Complete {
        total_count: total,
        pages: plan.pages.max(1),
        items: received,
    }
}

#[allow(clippy::too_many_arguments)]
fn fetch_page(
    cfg: &FetchConfig,
    key: &ServiceKey,
    transport: &mut dyn Transport,
    clock: &dyn Clock,
    bucket: &mut TokenBucket,
    deadline: Duration,
    page: u64,
    log: &mut dyn FnMut(&str),
) -> Result<Envelope, Stop> {
    let (wire, display) = cfg.urls(key, page);
    let mut retry = 0u32;
    loop {
        if bucket.acquire(clock, deadline).is_err() {
            return Err(Stop::Fail("deadline_exceeded".into()));
        }
        let remaining = deadline.saturating_sub(clock.now());
        if remaining.is_zero() {
            return Err(Stop::Fail("deadline_exceeded".into()));
        }
        let timeout = cfg.request_timeout.min(remaining);
        let (reason, retry_after) = match transport.get(&wire, timeout) {
            Err(e) => {
                log(&format!(
                    "GET {display} page={page} attempt={} error={}",
                    retry + 1,
                    e.as_str()
                ));
                if !e.retryable() {
                    return Err(Stop::Fail(format!("transport_{}", e.as_str())));
                }
                (format!("transport_{}", e.as_str()), None)
            }
            Ok(resp) => {
                let d = decide_with(resp.status, &resp.body, &cfg.limits());
                log(&format!(
                    "GET {display} page={page} attempt={} status={} class={} reason={}",
                    retry + 1,
                    resp.status,
                    d.class.as_str(),
                    d.reason
                ));
                match d.class {
                    Class::Ok => return Ok(d.envelope.expect("ok decisions carry an envelope")),
                    Class::Fail => return Err(Stop::Fail(d.reason)),
                    Class::Quarantine => {
                        return Err(Stop::Quarantine(
                            d.reason,
                            Some(key.scrub_bytes(&resp.body)),
                        ));
                    }
                    Class::Retryable => (d.reason, resp.retry_after),
                }
            }
        };
        if retry >= cfg.retry.max_retries {
            return Err(Stop::Fail(format!("retries_exhausted_{reason}")));
        }
        let Ok(delay) = cfg.retry.delay(retry, retry_after) else {
            return Err(Stop::Fail(format!("retry_after_too_long_{reason}")));
        };
        if clock.now().saturating_add(delay) >= deadline {
            return Err(Stop::Fail("deadline_exceeded".into()));
        }
        clock.sleep(delay);
        retry += 1;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::limits::FakeClock;
    use crate::secret::KeyForm;
    use std::collections::VecDeque;

    const KEY: &str = "Sk3+y/Q9==";
    const KEY_ENC: &str = "Sk3%2By%2FQ9%3D%3D";

    struct Scripted<'a> {
        replies: VecDeque<Result<HttpResponse, TransportError>>,
        urls: Vec<String>,
        timeouts: Vec<Duration>,
        clock_step: Duration,
        clock: Option<&'a FakeClock>,
    }

    impl Scripted<'_> {
        fn new(replies: Vec<Result<HttpResponse, TransportError>>) -> Self {
            Self {
                replies: replies.into(),
                urls: Vec::new(),
                timeouts: Vec::new(),
                clock_step: Duration::ZERO,
                clock: None,
            }
        }
    }

    impl Transport for Scripted<'_> {
        fn get(&mut self, url: &str, timeout: Duration) -> Result<HttpResponse, TransportError> {
            self.urls.push(url.to_string());
            self.timeouts.push(timeout);
            if let Some(c) = self.clock {
                c.advance(self.clock_step);
            }
            self.replies.pop_front().expect("unexpected extra request")
        }
    }

    fn ok(status: u16, body: String) -> Result<HttpResponse, TransportError> {
        Ok(HttpResponse {
            status,
            retry_after: None,
            body: body.into_bytes(),
        })
    }

    fn page(total: u64, page_no: u64, rows: u64, n: u64) -> Result<HttpResponse, TransportError> {
        let items: Vec<String> = (0..n)
            .map(|i| format!(r#"{{"id":{}}}"#, (page_no - 1) * rows + i))
            .collect();
        ok(
            200,
            format!(
                r#"{{"response":{{"header":{{"resultCode":"00","resultMsg":"NORMAL SERVICE."}},"body":{{"items":{{"item":[{}]}},"numOfRows":{rows},"pageNo":{page_no},"totalCount":{total}}}}}}}"#,
                items.join(",")
            ),
        )
    }

    fn cfg(rows: u64) -> FetchConfig {
        let mut c = FetchConfig::new(
            Endpoint::parse("https://apis.data.go.kr/1360000/Example/getList", false).unwrap(),
        );
        c.rows = rows;
        c.rate_per_sec = 1000.0;
        c.params = vec![
            ("_type".into(), "json".into()),
            ("q".into(), "a b+c".into()),
        ];
        c
    }

    fn key() -> ServiceKey {
        ServiceKey::new(KEY, KeyForm::Auto).unwrap()
    }

    fn go(
        c: &FetchConfig,
        t: &mut Scripted,
        clock: &FakeClock,
    ) -> (Outcome, Vec<Value>, Vec<String>) {
        let mut items = Vec::new();
        let mut logs = Vec::new();
        let out = run(
            c,
            &key(),
            t,
            clock,
            &mut |v| {
                items.push(v.clone());
                Ok(())
            },
            &mut |l| logs.push(l.to_string()),
        );
        for l in &logs {
            for s in [KEY, KEY_ENC, "Sk3"] {
                assert!(!l.contains(s), "key in log line: {l}");
            }
        }
        (out, items, logs)
    }

    #[test]
    fn three_pages_complete_with_key_encoded_once() {
        let clock = FakeClock::default();
        let mut t = Scripted::new(vec![
            page(25, 1, 10, 10),
            page(25, 2, 10, 10),
            page(25, 3, 10, 5),
        ]);
        let (out, items, logs) = go(&cfg(10), &mut t, &clock);
        assert_eq!(
            out,
            Outcome::Complete {
                total_count: 25,
                pages: 3,
                items: 25
            }
        );
        assert_eq!(items.len(), 25);
        assert_eq!(items[24], serde_json::json!({"id": 24}));
        assert_eq!(
            t.urls[1],
            format!(
                "https://apis.data.go.kr/1360000/Example/getList?serviceKey={KEY_ENC}&_type=json&q=a%20b%2Bc&pageNo=2&numOfRows=10"
            )
        );
        assert!(logs[0].contains("serviceKey=REDACTED"), "{}", logs[0]);
        assert_eq!(logs.len(), 3);
    }

    #[test]
    fn zero_total_is_complete_with_no_items() {
        let clock = FakeClock::default();
        let mut t = Scripted::new(vec![ok(
            200,
            r#"{"response":{"header":{"resultCode":"00"},"body":{"items":"","numOfRows":10,"pageNo":1,"totalCount":0}}}"#.into(),
        )]);
        let (out, items, _) = go(&cfg(10), &mut t, &clock);
        assert_eq!(
            out,
            Outcome::Complete {
                total_count: 0,
                pages: 1,
                items: 0
            }
        );
        assert!(items.is_empty());
    }

    #[test]
    fn retries_5xx_and_429_then_succeeds_with_backoff_and_retry_after() {
        let clock = FakeClock::default();
        let mut t = Scripted::new(vec![
            ok(503, "busy".into()),
            Ok(HttpResponse {
                status: 429,
                retry_after: Some(Duration::from_secs(3)),
                body: vec![],
            }),
            page(1, 1, 10, 1),
        ]);
        let (out, _, _) = go(&cfg(10), &mut t, &clock);
        assert_eq!(out.class(), Class::Ok);
        assert_eq!(
            *clock.sleeps.borrow(),
            [Duration::from_millis(200), Duration::from_secs(3)]
        );
    }

    #[test]
    fn retryable_result_code_then_exhausted() {
        let clock = FakeClock::default();
        let quota = r#"{"response":{"header":{"resultCode":"22","resultMsg":"LIMITED"}}}"#;
        let mut t = Scripted::new((0..4).map(|_| ok(200, quota.into())).collect());
        let (out, items, logs) = go(&cfg(10), &mut t, &clock);
        assert_eq!(
            out,
            Outcome::Failed {
                reason: "retries_exhausted_result_code_22_LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR".into(),
                page: 1
            }
        );
        assert!(items.is_empty());
        assert_eq!(logs.len(), 4, "1 attempt + 3 retries");
    }

    #[test]
    fn permanent_code_is_not_retried() {
        let clock = FakeClock::default();
        let xml = "<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg><returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg><returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>";
        let mut t = Scripted::new(vec![ok(200, xml.into())]);
        let (out, _, _) = go(&cfg(10), &mut t, &clock);
        assert_eq!(out.class(), Class::Fail);
        assert_eq!(t.urls.len(), 1);
    }

    #[test]
    fn transport_errors_retry_except_tls() {
        let clock = FakeClock::default();
        let mut t = Scripted::new(vec![Err(TransportError::Timeout), page(1, 1, 10, 1)]);
        assert_eq!(go(&cfg(10), &mut t, &clock).0.class(), Class::Ok);
        let mut t = Scripted::new(vec![Err(TransportError::Tls)]);
        assert_eq!(
            go(&cfg(10), &mut t, &clock).0,
            Outcome::Failed {
                reason: "transport_tls".into(),
                page: 1
            }
        );
    }

    #[test]
    fn quarantine_keeps_a_scrubbed_body() {
        let clock = FakeClock::default();
        let body = format!("<html>error for serviceKey={KEY_ENC}</html>");
        let mut t = Scripted::new(vec![ok(200, body)]);
        match go(&cfg(10), &mut t, &clock).0 {
            Outcome::Quarantined {
                reason,
                page,
                body: Some(b),
            } => {
                assert_eq!((reason.as_str(), page), ("no_envelope", 1));
                let text = String::from_utf8(b).unwrap();
                assert!(
                    text.contains("serviceKey=REDACTED") && !text.contains("Sk3"),
                    "{text}"
                );
            }
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn nodata_is_quarantined() {
        let clock = FakeClock::default();
        let mut t = Scripted::new(vec![ok(
            200,
            r#"{"response":{"header":{"resultCode":"03","resultMsg":"NODATA_ERROR"},"body":{"items":""}}}"#.into(),
        )]);
        let out = go(&cfg(10), &mut t, &clock).0;
        assert!(
            matches!(out, Outcome::Quarantined { ref reason, .. } if reason == "result_code_03_NODATA_ERROR"),
            "{out:?}"
        );
    }

    #[test]
    fn page_anomalies_are_quarantined() {
        let clock = FakeClock::default();
        let mut t = Scripted::new(vec![page(25, 1, 10, 10), page(26, 2, 10, 10)]);
        let out = go(&cfg(10), &mut t, &clock).0;
        assert_eq!(
            out,
            Outcome::Quarantined {
                reason: "total_count_changed".into(),
                page: 2,
                body: None
            }
        );

        let mut t = Scripted::new(vec![page(25, 1, 10, 10), page(25, 2, 10, 9)]);
        let out = go(&cfg(10), &mut t, &clock).0;
        assert_eq!(
            out,
            Outcome::Quarantined {
                reason: "page_item_count_mismatch".into(),
                page: 2,
                body: None
            }
        );

        let mut t = Scripted::new(vec![page(25, 1, 10, 10), page(25, 1, 10, 10)]);
        let out = go(&cfg(10), &mut t, &clock).0;
        assert_eq!(
            out,
            Outcome::Quarantined {
                reason: "page_no_mismatch".into(),
                page: 2,
                body: None
            }
        );
    }

    #[test]
    fn max_pages_guard_fails_before_fetching_more() {
        let clock = FakeClock::default();
        let mut c = cfg(10);
        c.max_pages = 2;
        let mut t = Scripted::new(vec![page(25, 1, 10, 10)]);
        let (out, items, _) = go(&c, &mut t, &clock);
        assert_eq!(
            out,
            Outcome::Failed {
                reason: "max_pages_exceeded".into(),
                page: 1
            }
        );
        assert!(items.is_empty());
        assert_eq!(t.urls.len(), 1);
    }

    #[test]
    fn server_page_size_cap_is_followed() {
        let clock = FakeClock::default();
        let mut t = Scripted::new(vec![page(15, 1, 10, 10), page(15, 2, 10, 5)]);
        let (out, _, logs) = go(&cfg(50), &mut t, &clock);
        assert_eq!(
            out,
            Outcome::Complete {
                total_count: 15,
                pages: 2,
                items: 15
            }
        );
        assert!(
            logs.iter()
                .any(|l| l.contains("server page size 10 differs from requested 50"))
        );
    }

    #[test]
    fn missing_total_count() {
        let clock = FakeClock::default();
        let body = r#"{"response":{"header":{"resultCode":"00"},"body":{"items":{"item":[{"a":1},{"a":2}]}}}}"#;
        let mut t = Scripted::new(vec![ok(200, body.into())]);
        assert_eq!(
            go(&cfg(10), &mut t, &clock).0,
            Outcome::Complete {
                total_count: 2,
                pages: 1,
                items: 2
            }
        );
        let mut t = Scripted::new(vec![ok(200, body.into())]);
        assert_eq!(
            go(&cfg(2), &mut t, &clock).0,
            Outcome::Quarantined {
                reason: "missing_total_count".into(),
                page: 1,
                body: None
            }
        );
    }

    #[test]
    fn deadline_bounds_timeouts_and_stops_retries() {
        let clock = FakeClock::default();
        let mut c = cfg(10);
        c.deadline = Duration::from_secs(12);
        c.request_timeout = Duration::from_secs(10);
        let mut t = Scripted::new(vec![
            Err(TransportError::Timeout),
            Err(TransportError::Timeout),
        ]);
        t.clock = Some(&clock);
        t.clock_step = Duration::from_secs(10);
        let out = go(&c, &mut t, &clock).0;
        assert_eq!(
            out,
            Outcome::Failed {
                reason: "deadline_exceeded".into(),
                page: 1
            }
        );
        assert_eq!(t.timeouts[0], Duration::from_secs(10));
        assert_eq!(
            t.timeouts[1],
            Duration::from_millis(1800),
            "second attempt gets only what is left"
        );
    }

    #[test]
    fn config_refuses_credentials_and_managed_params() {
        let mut c = cfg(10);
        c.params
            .push(("ServiceKey".into(), "should-not-echo".into()));
        let e = c.validate().unwrap_err();
        assert!(!e.contains("should-not-echo"), "{e}");
        let mut c = cfg(10);
        c.params.push(("pageNo".into(), "3".into()));
        assert!(c.validate().is_err());
        let mut c = cfg(10);
        c.params.push(("access_token".into(), "x".into()));
        assert!(c.validate().is_err());
    }

    #[test]
    fn endpoint_rules() {
        assert!(Endpoint::parse("https://apis.data.go.kr/x/y", false).is_ok());
        for bad in [
            "http://apis.data.go.kr/x",
            "https://apis.data.go.kr/x?serviceKey=abc",
            "https://u:p@apis.data.go.kr/x",
            "https://apis.data.go.kr/x#f",
            "https:///x",
            "apis.data.go.kr/x",
            "https://apis.data.go.kr/a b",
        ] {
            assert!(Endpoint::parse(bad, true).is_err(), "{bad}");
        }
        assert!(Endpoint::parse("http://127.0.0.1:8080/x", true).is_ok());
        assert!(Endpoint::parse("http://[::1]:8080/x", true).is_ok());
        assert!(Endpoint::parse("http://127.0.0.1:8080/x", false).is_err());
        assert!(Endpoint::parse("http://127.0.0.1.evil.example/x", true).is_err());
    }

    #[test]
    fn page_size_change_and_item_cap() {
        let clock = FakeClock::default();
        let mut t = Scripted::new(vec![page(25, 1, 10, 10), page(25, 2, 20, 10)]);
        assert_eq!(
            go(&cfg(10), &mut t, &clock).0,
            Outcome::Quarantined {
                reason: "num_of_rows_changed".into(),
                page: 2,
                body: None
            }
        );
        let mut c = cfg(10);
        c.max_items_per_page = 5;
        assert!(c.validate().is_err(), "rows above the item cap");
        c.rows = 5;
        let mut t = Scripted::new(vec![page(25, 1, 10, 10)]);
        assert!(matches!(
            go(&c, &mut t, &clock).0,
            Outcome::Quarantined { ref reason, page: 1, .. } if reason == "too_many_items"
        ));
    }
}
