//! `datagokr` CLI. See tools/datagokr/README.md.
//!
//! Exit codes: 0 complete, 1 failed, 2 usage or configuration error, 3 quarantined.

use std::fs::File;
use std::io::{BufWriter, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use datagokr::decision::decide_with;
use datagokr::envelope::Limits;
use datagokr::fetch::{self, Endpoint, FetchConfig, Outcome};
use datagokr::http::UreqTransport;
use datagokr::limits::SystemClock;
use datagokr::result_code::Class;
use datagokr::secret::{KeyForm, ServiceKey};
use serde_json::{Value, json};

const USAGE: &str = "\
usage:
  datagokr fetch --endpoint URL --out FILE.ndjson [--param NAME=VALUE]...
                 [--service-key-env NAME | --service-key-file PATH] [--service-key-form auto|encoded|decoded]
                 [--rows N] [--max-pages N] [--timeout-secs N] [--connect-timeout-secs N]
                 [--deadline-secs N] [--max-retries N] [--rate PER_SEC] [--burst N]
                 [--max-body-bytes N] [--max-items-per-page N] [--quarantine-dir DIR]
                 [--key-param NAME] [--page-param NAME] [--rows-param NAME]
  datagokr parse FILE... [--out FILE.ndjson] [--status HTTP_STATUS] [--max-items-per-page N]

The service key is read from the environment variable given by --service-key-env
(default DATAGOKR_SERVICE_KEY) or from --service-key-file; it is never accepted on the
command line. Exit codes: 0 complete, 1 failed, 2 usage error, 3 quarantined.";

const EXIT_FAIL: u8 = 1;
const EXIT_USAGE: u8 = 2;
const EXIT_QUARANTINE: u8 = 3;

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let result = match args.first().map(String::as_str) {
        Some("fetch") => cmd_fetch(&args[1..]),
        Some("parse") => cmd_parse(&args[1..]),
        Some("-h" | "--help" | "help") => {
            println!("{USAGE}");
            Ok(ExitCode::SUCCESS)
        }
        _ => Err(Usage("expected a subcommand: fetch or parse".into())),
    };
    match result {
        Ok(code) => code,
        Err(Usage(msg)) => {
            eprintln!("datagokr: {msg}\n\n{USAGE}");
            ExitCode::from(EXIT_USAGE)
        }
    }
}

struct Usage(String);

/// Minimal flag parser: `--name value` and `--name=value`; repeated flags are kept in order.
struct Flags {
    pairs: Vec<(String, String)>,
    switches: Vec<String>,
    positional: Vec<String>,
}

const SWITCHES: &[&str] = &["--allow-plaintext-loopback"];

fn parse_flags(args: &[String], allowed: &[&str]) -> Result<Flags, Usage> {
    let mut flags = Flags {
        pairs: Vec::new(),
        switches: Vec::new(),
        positional: Vec::new(),
    };
    let mut i = 0;
    while i < args.len() {
        let arg = &args[i];
        if let Some(rest) = arg.strip_prefix("--") {
            let (name, inline) = match rest.split_once('=') {
                Some((n, v)) => (format!("--{n}"), Some(v.to_string())),
                None => (arg.clone(), None),
            };
            if name.starts_with("--service-key")
                && !name.ends_with("-env")
                && !name.ends_with("-file")
                && !name.ends_with("-form")
            {
                // Never echo what followed: it may be the key itself.
                return Err(Usage(
                    "the service key is never accepted on the command line; use --service-key-env or --service-key-file".into(),
                ));
            }
            if SWITCHES.contains(&name.as_str()) && allowed.contains(&name.as_str()) {
                flags.switches.push(name);
                i += 1;
                continue;
            }
            if !allowed.contains(&name.as_str()) {
                return Err(Usage(format!("unknown option {name}")));
            }
            let value = match inline {
                Some(v) => v,
                None => {
                    i += 1;
                    args.get(i)
                        .cloned()
                        .ok_or_else(|| Usage(format!("{name} needs a value")))?
                }
            };
            flags.pairs.push((name, value));
        } else {
            flags.positional.push(arg.clone());
        }
        i += 1;
    }
    Ok(flags)
}

impl Flags {
    fn one(&self, name: &str) -> Result<Option<&str>, Usage> {
        let mut found = self.pairs.iter().filter(|(n, _)| n == name);
        let first = found.next().map(|(_, v)| v.as_str());
        if found.next().is_some() {
            return Err(Usage(format!("{name} given more than once")));
        }
        Ok(first)
    }

    fn all(&self, name: &str) -> Vec<&str> {
        self.pairs
            .iter()
            .filter(|(n, _)| n == name)
            .map(|(_, v)| v.as_str())
            .collect()
    }

    fn num<T: std::str::FromStr>(&self, name: &str, default: T) -> Result<T, Usage> {
        match self.one(name)? {
            None => Ok(default),
            Some(v) => v
                .parse()
                .map_err(|_| Usage(format!("{name}: not a valid number"))),
        }
    }
}

fn load_key(flags: &Flags) -> Result<ServiceKey, String> {
    let form = match flags.one("--service-key-form").map_err(|u| u.0)? {
        None => KeyForm::Auto,
        Some(f) => {
            KeyForm::parse(f).ok_or("--service-key-form must be auto, encoded or decoded")?
        }
    };
    let env = flags.one("--service-key-env").map_err(|u| u.0)?;
    let file = flags.one("--service-key-file").map_err(|u| u.0)?;
    let key = match (env, file) {
        (Some(_), Some(_)) => {
            return Err("use either --service-key-env or --service-key-file, not both".into());
        }
        (_, Some(path)) => ServiceKey::from_file(Path::new(path), form),
        (env, None) => ServiceKey::from_env(env.unwrap_or("DATAGOKR_SERVICE_KEY"), form),
    };
    key.map_err(|e| e.to_string())
}

fn cmd_fetch(args: &[String]) -> Result<ExitCode, Usage> {
    let flags = parse_flags(
        args,
        &[
            "--endpoint",
            "--param",
            "--out",
            "--service-key-env",
            "--service-key-file",
            "--service-key-form",
            "--rows",
            "--max-pages",
            "--timeout-secs",
            "--connect-timeout-secs",
            "--deadline-secs",
            "--max-retries",
            "--rate",
            "--burst",
            "--max-body-bytes",
            "--quarantine-dir",
            "--key-param",
            "--page-param",
            "--rows-param",
            "--max-items-per-page",
            "--allow-plaintext-loopback",
        ],
    )?;
    if !flags.positional.is_empty() {
        return Err(Usage("fetch takes no positional arguments".into()));
    }
    let endpoint = flags
        .one("--endpoint")?
        .ok_or_else(|| Usage("--endpoint is required".into()))?;
    let out = PathBuf::from(
        flags
            .one("--out")?
            .ok_or_else(|| Usage("--out is required".into()))?,
    );
    let plaintext = flags
        .switches
        .iter()
        .any(|s| s == "--allow-plaintext-loopback");
    let endpoint = Endpoint::parse(endpoint, plaintext).map_err(Usage)?;
    let mut cfg = FetchConfig::new(endpoint);
    for p in flags.all("--param") {
        let (k, v) = p
            .split_once('=')
            .ok_or_else(|| Usage("--param expects NAME=VALUE".into()))?;
        cfg.params.push((k.to_string(), v.to_string()));
    }
    for (flag, field) in [
        ("--key-param", &mut cfg.key_param),
        ("--page-param", &mut cfg.page_param),
        ("--rows-param", &mut cfg.rows_param),
    ] {
        if let Some(v) = flags.one(flag)? {
            *field = v.to_string();
        }
    }
    cfg.rows = flags.num("--rows", cfg.rows)?;
    cfg.max_pages = flags.num("--max-pages", cfg.max_pages)?;
    cfg.request_timeout = Duration::from_secs(flags.num("--timeout-secs", 10u64)?);
    cfg.deadline = Duration::from_secs(flags.num("--deadline-secs", 300u64)?);
    cfg.retry.max_retries = flags.num("--max-retries", cfg.retry.max_retries)?;
    cfg.rate_per_sec = flags.num("--rate", cfg.rate_per_sec)?;
    cfg.burst = flags.num("--burst", cfg.burst)?;
    cfg.max_items_per_page = flags.num("--max-items-per-page", cfg.max_items_per_page)?;
    let connect = Duration::from_secs(flags.num("--connect-timeout-secs", 5u64)?);
    let max_body: u64 = flags.num("--max-body-bytes", 8 * 1024 * 1024)?;
    let quarantine_dir = flags.one("--quarantine-dir")?.map(PathBuf::from);
    if connect.is_zero() || max_body == 0 {
        return Err(Usage(
            "--connect-timeout-secs and --max-body-bytes must be positive".into(),
        ));
    }
    cfg.validate().map_err(Usage)?;
    let key = load_key(&flags).map_err(Usage)?;

    let mut transport = match UreqTransport::new(connect, max_body) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("datagokr: {e}");
            return Ok(ExitCode::from(EXIT_FAIL));
        }
    };
    let mut output = match AtomicOut::create(&out) {
        Ok(o) => o,
        Err(e) => {
            eprintln!("datagokr: cannot create output file ({:?})", e.kind());
            return Ok(ExitCode::from(EXIT_FAIL));
        }
    };
    let clock = SystemClock::new();
    let outcome = fetch::run(
        &cfg,
        &key,
        &mut transport,
        &clock,
        &mut |item| write_item(output.writer(), item),
        &mut |line| eprintln!("{line}"),
    );
    let (summary, code) = match outcome {
        Outcome::Complete {
            total_count,
            pages,
            items,
        } => {
            if let Err(e) = output.commit() {
                eprintln!("datagokr: cannot write output file ({:?})", e.kind());
                return Ok(ExitCode::from(EXIT_FAIL));
            }
            (
                json!({"outcome": "complete", "total_count": total_count, "pages": pages, "items": items}),
                ExitCode::SUCCESS,
            )
        }
        Outcome::Quarantined { reason, page, body } => {
            drop(output);
            let saved = match (&quarantine_dir, body) {
                (Some(dir), Some(body)) => save_quarantine(dir, page, &body),
                _ => None,
            };
            (
                json!({"outcome": "quarantine", "reason": reason, "page": page, "saved": saved}),
                ExitCode::from(EXIT_QUARANTINE),
            )
        }
        Outcome::Failed { reason, page } => {
            drop(output);
            (
                json!({"outcome": "fail", "reason": reason, "page": page}),
                ExitCode::from(EXIT_FAIL),
            )
        }
    };
    println!("{}", key.scrub(&summary.to_string()));
    Ok(code)
}

/// Output written next to its destination and moved into place only on success.
///
/// The temp file is created with `create_new` (O_EXCL) under an unpredictable name, so a file
/// or symlink planted at a predictable path cannot redirect the write. `commit` flushes,
/// fsyncs the file, renames it over the destination and fsyncs the directory where the
/// platform allows opening one; dropping without `commit` removes the temp file.
struct AtomicOut {
    out: PathBuf,
    tmp: PathBuf,
    writer: Option<BufWriter<File>>,
}

impl AtomicOut {
    fn create(out: &Path) -> std::io::Result<Self> {
        use std::hash::{BuildHasher, RandomState};
        let dir = out
            .parent()
            .filter(|d| !d.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        let base = out
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(0, |d| d.as_nanos());
        for attempt in 0u32..16 {
            // RandomState is seeded from OS randomness per process.
            let tag = RandomState::new().hash_one((std::process::id(), nanos, attempt));
            let tmp = dir.join(format!(".{base}.{tag:016x}.partial"));
            match std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&tmp)
            {
                Ok(f) => {
                    return Ok(Self {
                        out: out.to_path_buf(),
                        tmp,
                        writer: Some(BufWriter::new(f)),
                    });
                }
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(e),
            }
        }
        Err(std::io::ErrorKind::AlreadyExists.into())
    }

    fn writer(&mut self) -> &mut BufWriter<File> {
        self.writer
            .as_mut()
            .expect("writer is present until commit")
    }

    fn commit(mut self) -> std::io::Result<()> {
        let file = self
            .writer
            .take()
            .expect("commit once")
            .into_inner()
            .map_err(|e| e.into_error())?;
        file.sync_all()?;
        drop(file);
        std::fs::rename(&self.tmp, &self.out)?;
        if let Some(dir) = self.out.parent().filter(|d| !d.as_os_str().is_empty()) {
            // Not possible on every platform (Windows cannot open a directory this way).
            let _ = File::open(dir).and_then(|d| d.sync_all());
        }
        self.tmp = PathBuf::new();
        Ok(())
    }
}

impl Drop for AtomicOut {
    fn drop(&mut self) {
        self.writer.take();
        if !self.tmp.as_os_str().is_empty() {
            let _ = std::fs::remove_file(&self.tmp);
        }
    }
}

fn write_item(w: &mut impl Write, item: &Value) -> std::io::Result<()> {
    serde_json::to_writer(&mut *w, item)?;
    w.write_all(b"\n")
}

/// Writes a quarantined body (key already scrubbed) and returns its path as text.
fn save_quarantine(dir: &Path, page: u64, body: &[u8]) -> Option<String> {
    std::fs::create_dir_all(dir).ok()?;
    let path = dir.join(format!("page-{page}.body"));
    let mut out = AtomicOut::create(&path).ok()?;
    out.writer().write_all(body).ok()?;
    out.commit().ok()?;
    Some(path.display().to_string())
}

fn cmd_parse(args: &[String]) -> Result<ExitCode, Usage> {
    let flags = parse_flags(args, &["--out", "--status", "--max-items-per-page"])?;
    if flags.positional.is_empty() {
        return Err(Usage("parse needs at least one response file".into()));
    }
    let status: u16 = flags.num("--status", 200)?;
    let limits = Limits::for_items(flags.num("--max-items-per-page", Limits::default().max_items)?);
    let out = flags.one("--out")?.map(PathBuf::from);
    let mut worst = Class::Ok;
    let mut items: Vec<Value> = Vec::new();
    for file in &flags.positional {
        let body = match std::fs::read(file) {
            Ok(b) => b,
            Err(e) => {
                eprintln!("datagokr: cannot read {file} ({:?})", e.kind());
                return Ok(ExitCode::from(EXIT_FAIL));
            }
        };
        let d = decide_with(status, &body, &limits);
        let env = d.envelope.as_ref();
        let summary = json!({
            "file": file,
            "class": d.class.as_str(),
            "reason": d.reason,
            "format": env.map(|e| e.format.as_str()),
            "result_code": env.and_then(|e| e.result_code.clone()),
            "result_msg": env.and_then(|e| e.result_msg.clone()),
            "page_no": env.and_then(|e| e.page_no),
            "num_of_rows": env.and_then(|e| e.num_of_rows),
            "total_count": env.and_then(|e| e.total_count),
            "items": env.map_or(0, |e| e.items.len()),
        });
        println!("{summary}");
        worst = match (worst, d.class) {
            (Class::Fail, _) | (_, Class::Fail) | (_, Class::Retryable) => Class::Fail,
            (Class::Quarantine, _) | (_, Class::Quarantine) => Class::Quarantine,
            _ => Class::Ok,
        };
        if d.class == Class::Ok
            && let Some(env) = d.envelope
        {
            items.extend(env.items);
        }
    }
    let code = match worst {
        Class::Ok => ExitCode::SUCCESS,
        Class::Quarantine => ExitCode::from(EXIT_QUARANTINE),
        _ => ExitCode::from(EXIT_FAIL),
    };
    if let (Some(out), Class::Ok) = (out, worst) {
        let written = AtomicOut::create(&out).and_then(|mut o| {
            for item in &items {
                write_item(o.writer(), item)?;
            }
            o.commit()
        });
        if let Err(e) = written {
            eprintln!("datagokr: cannot write output file ({:?})", e.kind());
            return Ok(ExitCode::from(EXIT_FAIL));
        }
    }
    Ok(code)
}
