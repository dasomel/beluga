//! Clock, token-bucket rate limiter and retry backoff. Time is injected through [`Clock`] so
//! the tests never sleep.

use std::time::{Duration, Instant};

/// Monotonic time since an arbitrary origin, plus sleeping.
pub trait Clock {
    fn now(&self) -> Duration;
    fn sleep(&self, d: Duration);
}

/// The real clock.
pub struct SystemClock {
    origin: Instant,
}

impl SystemClock {
    pub fn new() -> Self {
        Self {
            origin: Instant::now(),
        }
    }
}

impl Default for SystemClock {
    fn default() -> Self {
        Self::new()
    }
}

impl Clock for SystemClock {
    fn now(&self) -> Duration {
        self.origin.elapsed()
    }
    fn sleep(&self, d: Duration) {
        std::thread::sleep(d);
    }
}

/// Test clock: `sleep` advances `now` and is recorded.
#[derive(Default)]
pub struct FakeClock {
    now: std::cell::Cell<Duration>,
    pub sleeps: std::cell::RefCell<Vec<Duration>>,
}

impl FakeClock {
    pub fn advance(&self, d: Duration) {
        self.now.set(self.now.get() + d);
    }
}

impl Clock for FakeClock {
    fn now(&self) -> Duration {
        self.now.get()
    }
    fn sleep(&self, d: Duration) {
        self.sleeps.borrow_mut().push(d);
        self.advance(d);
    }
}

/// Waiting would cross the run deadline.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DeadlineReached;

/// The server's `Retry-After` is longer than the configured ceiling.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RetryAfterTooLong;

/// Token bucket with `burst` tokens refilled at `rate` per second, implemented as GCRA
/// (exact integer time, no float drift). It starts full.
#[derive(Clone, Debug)]
pub struct TokenBucket {
    interval: Duration,
    tolerance: Duration,
    tat: Duration,
}

impl TokenBucket {
    /// `rate_per_sec` must be finite and in (0, 1_000_000]; `burst` at least 1.
    pub fn new(rate_per_sec: f64, burst: u32) -> Result<Self, &'static str> {
        if !rate_per_sec.is_finite() || rate_per_sec <= 0.0 || rate_per_sec > 1_000_000.0 {
            return Err("rate must be a number in (0, 1000000] requests per second");
        }
        if burst == 0 {
            return Err("burst must be at least 1");
        }
        let interval = Duration::from_secs_f64(1.0 / rate_per_sec);
        Ok(Self {
            interval,
            tolerance: interval * (burst - 1),
            tat: Duration::ZERO,
        })
    }

    /// Takes a token at `now`, or returns how long to wait for one.
    pub fn try_acquire(&mut self, now: Duration) -> Result<(), Duration> {
        let tat = self.tat.max(now);
        let earliest = tat.saturating_sub(self.tolerance);
        if earliest <= now {
            self.tat = tat + self.interval;
            Ok(())
        } else {
            Err(earliest - now)
        }
    }

    /// Waits for a token on `clock`, but never past `deadline` (absolute clock time).
    pub fn acquire(
        &mut self,
        clock: &dyn Clock,
        deadline: Duration,
    ) -> Result<(), DeadlineReached> {
        loop {
            match self.try_acquire(clock.now()) {
                Ok(()) => return Ok(()),
                Err(wait) => {
                    if clock.now() + wait > deadline {
                        return Err(DeadlineReached);
                    }
                    clock.sleep(wait);
                }
            }
        }
    }
}

/// Bounded retry with exponential backoff (no jitter: one client per run, and tests stay exact).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RetryPolicy {
    /// Retries after the first attempt (Java `maxRetry` default: 3).
    pub max_retries: u32,
    /// First backoff (Java: 200 ms).
    pub base_delay: Duration,
    pub max_delay: Duration,
    /// A `Retry-After` above this stops the run instead of sleeping.
    pub max_retry_after: Duration,
}

impl Default for RetryPolicy {
    fn default() -> Self {
        Self {
            max_retries: 3,
            base_delay: Duration::from_millis(200),
            max_delay: Duration::from_secs(10),
            max_retry_after: Duration::from_secs(60),
        }
    }
}

impl RetryPolicy {
    /// Backoff before retry number `retry` (0-based): `min(max_delay, base * 2^retry)`.
    pub fn backoff(&self, retry: u32) -> Duration {
        let factor = 1u32.checked_shl(retry.min(31)).unwrap_or(u32::MAX);
        self.base_delay.saturating_mul(factor).min(self.max_delay)
    }

    /// Delay before retry `retry`, honouring `Retry-After` as a lower bound. `Err` when the
    /// server asks for longer than `max_retry_after`.
    pub fn delay(
        &self,
        retry: u32,
        retry_after: Option<Duration>,
    ) -> Result<Duration, RetryAfterTooLong> {
        match retry_after {
            Some(ra) if ra > self.max_retry_after => Err(RetryAfterTooLong),
            Some(ra) => Ok(ra.max(self.backoff(retry))),
            None => Ok(self.backoff(retry)),
        }
    }
}

/// Parses `Retry-After` in delta-seconds. An HTTP-date is not parsed (returns `None`, so the
/// normal backoff applies).
pub fn parse_retry_after(value: &str) -> Option<Duration> {
    let v = value.trim();
    if v.is_empty() || v.len() > 10 || !v.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    v.parse().ok().map(Duration::from_secs)
}

#[cfg(test)]
mod tests {
    use super::*;

    const MS: Duration = Duration::from_millis(1);

    #[test]
    fn bucket_starts_full_then_paces() {
        let clock = FakeClock::default();
        let mut b = TokenBucket::new(2.0, 3).unwrap();
        for _ in 0..3 {
            assert_eq!(b.try_acquire(clock.now()), Ok(()));
        }
        assert_eq!(b.try_acquire(clock.now()), Err(500 * MS));
        clock.advance(499 * MS);
        assert_eq!(b.try_acquire(clock.now()), Err(MS));
        clock.advance(MS);
        assert_eq!(b.try_acquire(clock.now()), Ok(()));
        assert_eq!(b.try_acquire(clock.now()), Err(500 * MS));
    }

    #[test]
    fn bucket_refills_up_to_burst_only() {
        let clock = FakeClock::default();
        let mut b = TokenBucket::new(10.0, 2).unwrap();
        clock.advance(Duration::from_secs(60));
        assert!(b.try_acquire(clock.now()).is_ok());
        assert!(b.try_acquire(clock.now()).is_ok());
        assert_eq!(b.try_acquire(clock.now()), Err(100 * MS));
    }

    #[test]
    fn acquire_sleeps_on_the_injected_clock_and_respects_the_deadline() {
        let clock = FakeClock::default();
        let mut b = TokenBucket::new(1.0, 1).unwrap();
        b.acquire(&clock, Duration::from_secs(10)).unwrap();
        b.acquire(&clock, Duration::from_secs(10)).unwrap();
        b.acquire(&clock, Duration::from_secs(10)).unwrap();
        assert_eq!(
            *clock.sleeps.borrow(),
            [Duration::from_secs(1), Duration::from_secs(1)]
        );
        assert_eq!(clock.now(), Duration::from_secs(2));
        assert!(b.acquire(&clock, Duration::from_millis(2500)).is_err());
        assert_eq!(
            clock.now(),
            Duration::from_secs(2),
            "no sleep past the deadline"
        );
    }

    #[test]
    fn bucket_rejects_bad_settings() {
        for rate in [0.0, -1.0, f64::NAN, f64::INFINITY, 2_000_000.0] {
            assert!(TokenBucket::new(rate, 1).is_err(), "{rate}");
        }
        assert!(TokenBucket::new(1.0, 0).is_err());
    }

    #[test]
    fn backoff_doubles_and_caps() {
        let p = RetryPolicy::default();
        assert_eq!(p.backoff(0), 200 * MS);
        assert_eq!(p.backoff(1), 400 * MS);
        assert_eq!(p.backoff(2), 800 * MS);
        assert_eq!(p.backoff(10), Duration::from_secs(10));
        assert_eq!(p.backoff(u32::MAX), Duration::from_secs(10));
    }

    #[test]
    fn retry_after_is_a_lower_bound_with_a_ceiling() {
        let p = RetryPolicy::default();
        assert_eq!(
            p.delay(0, Some(Duration::from_secs(5))),
            Ok(Duration::from_secs(5))
        );
        assert_eq!(p.delay(2, Some(Duration::ZERO)), Ok(800 * MS));
        assert_eq!(
            p.delay(0, Some(Duration::from_secs(61))),
            Err(RetryAfterTooLong)
        );
        assert_eq!(parse_retry_after(" 7 "), Some(Duration::from_secs(7)));
        assert_eq!(parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT"), None);
        assert_eq!(parse_retry_after("-1"), None);
        assert_eq!(parse_retry_after("99999999999"), None);
    }
}
