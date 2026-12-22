//! The real transport: ureq over rustls (ring provider), OS trust store, no proxy, no redirects, no
//! decompression, a hard body cap and a per-call timeout. Errors are reduced to a kind; no
//! ureq message text (which can contain the URL) is passed on.

use std::sync::Arc;
use std::time::Duration;

use ureq::tls::{Certificate, RootCerts, TlsConfig, TlsProvider};

use crate::fetch::{HttpResponse, Transport, TransportError};
use crate::limits::parse_retry_after;

pub struct UreqTransport {
    agent: ureq::Agent,
    max_body_bytes: u64,
}

impl UreqTransport {
    /// Builds the agent. Fails when the OS trust store yields no certificates (TLS
    /// verification is never disabled).
    pub fn new(connect_timeout: Duration, max_body_bytes: u64) -> Result<Self, String> {
        let loaded = rustls_native_certs::load_native_certs();
        let roots: Vec<Certificate<'static>> = loaded
            .certs
            .iter()
            .map(|der| Certificate::from_der(der.as_ref()).to_owned())
            .collect();
        if roots.is_empty() {
            return Err("no trusted root certificates found in the OS trust store".into());
        }
        // ring rather than aws-lc-rs: ring compiles its C and assembly through `cc` but needs no
        // CMake, and contains no OpenSSL-derived code. rustls 0.23.48 deprecated ring's provider
        // because it has no post-quantum key exchange; the classical X25519/P-256 groups it
        // offers stay supported by TLS 1.2/1.3 servers. Switching to aws-lc-rs for post-quantum
        // key exchange is a reviewable dependency decision.
        #[allow(deprecated)]
        let provider = rustls::crypto::ring::default_provider();
        let tls = TlsConfig::builder()
            .provider(TlsProvider::Rustls)
            .root_certs(RootCerts::new_with_certs(&roots))
            .unversioned_rustls_crypto_provider(Arc::new(provider))
            .build();
        let agent = ureq::Agent::config_builder()
            .tls_config(tls)
            // Ignore HTTP(S)_PROXY / ALL_PROXY / NO_PROXY: egress goes only where the endpoint
            // says. A proxy, if the platform ever needs one, must become an explicit option.
            .proxy(None)
            .http_status_as_error(false)
            .max_redirects(0)
            .max_redirects_will_error(false)
            .save_redirect_history(false)
            .timeout_connect(Some(connect_timeout))
            .user_agent("beluga-datagokr/0.1")
            .build()
            .new_agent();
        Ok(Self {
            agent,
            max_body_bytes,
        })
    }
}

fn kind(e: &ureq::Error) -> TransportError {
    use std::io::ErrorKind as K;
    match e {
        ureq::Error::Timeout(_) => TransportError::Timeout,
        ureq::Error::HostNotFound => TransportError::Dns,
        ureq::Error::ConnectionFailed => TransportError::Connect,
        ureq::Error::BodyExceedsLimit(_) => TransportError::BodyTooLarge,
        ureq::Error::Protocol(_) => TransportError::Protocol,
        ureq::Error::Tls(_) | ureq::Error::Pem(_) | ureq::Error::Rustls(_) => TransportError::Tls,
        ureq::Error::Io(io) => match io.kind() {
            K::TimedOut | K::WouldBlock => TransportError::Timeout,
            K::ConnectionRefused
            | K::ConnectionReset
            | K::ConnectionAborted
            | K::NotConnected
            | K::BrokenPipe
            | K::UnexpectedEof => TransportError::Connect,
            _ => TransportError::Other,
        },
        _ => TransportError::Other,
    }
}

impl Transport for UreqTransport {
    fn get(&mut self, url: &str, timeout: Duration) -> Result<HttpResponse, TransportError> {
        let mut resp = self
            .agent
            .get(url)
            .config()
            .timeout_global(Some(timeout))
            .build()
            .call()
            .map_err(|e| kind(&e))?;
        let status = resp.status().as_u16();
        let retry_after = resp
            .headers()
            .get("retry-after")
            .and_then(|v| v.to_str().ok())
            .and_then(parse_retry_after);
        let body = resp
            .body_mut()
            .with_config()
            .limit(self.max_body_bytes)
            .read_to_vec()
            .map_err(|e| kind(&e))?;
        Ok(HttpResponse {
            status,
            retry_after,
            body,
        })
    }
}
