//! CLI for the access-log hash chain.
//!
//! Exit codes: 0 ok, 1 a record, segment or manifest failed (malformed,
//! invalid, broken chain, manifest mismatch, empty segment), 2 usage or I/O
//! error. Error output never repeats input values (see `ChainError`).

use access_log_chain::{
    ChainError, ErrorKind, GENESIS_PREV_HASH, SegmentSummary, append, build_manifest,
    parse_manifest, parse_unchained, to_jsonl, verify_segment, verify_segment_allow_empty,
    verify_with_manifest,
};
use serde_json::{Value, json};
use std::io::{Read, Write};
use std::process::ExitCode;

const USAGE: &str = "\
usage:
  access-log-chain append   [--prev HASH] <records.jsonl|->
      chain unchained records (no prev_hash/record_hash) and print JSONL
  access-log-chain verify   [--prev HASH] [--manifest MANIFEST.json] [--allow-empty] <segment.jsonl|->
      verify a chained segment; prints a JSON report
  access-log-chain manifest [--prev HASH] <segment.jsonl|->
      verify a chained segment and print its manifest JSON

--prev defaults to the genesis hash (64 zeros); with --manifest it defaults to
the manifest's start_prev_hash. An empty segment fails unless --allow-empty.
Lines are limited to 65536 bytes. Error output names the line, column, field
and category, never the input value.
Exit: 0 ok, 1 record/segment/manifest failure, 2 usage/IO.";

struct Args {
    command: String,
    prev: Option<String>,
    manifest: Option<String>,
    allow_empty: bool,
    input: String,
}

enum Parsed {
    Help,
    Run(Args),
}

fn parse_args(raw: Vec<String>) -> Result<Parsed, String> {
    let mut it = raw.into_iter();
    let command = match it.next() {
        None => return Err("missing command".into()),
        Some(a) if a == "-h" || a == "--help" => return Ok(Parsed::Help),
        Some(a) => a,
    };
    if !matches!(command.as_str(), "append" | "verify" | "manifest") {
        return Err("unknown command".into());
    }
    let mut prev = None;
    let mut manifest = None;
    let mut allow_empty = false;
    let mut input = None;
    while let Some(arg) = it.next() {
        match arg.as_str() {
            "-h" | "--help" => return Ok(Parsed::Help),
            "--prev" => {
                let value = it.next().ok_or("--prev needs a value")?;
                if prev.replace(value).is_some() {
                    return Err("--prev given more than once".into());
                }
            }
            "--manifest" if command == "verify" => {
                let value = it.next().ok_or("--manifest needs a value")?;
                if manifest.replace(value).is_some() {
                    return Err("--manifest given more than once".into());
                }
            }
            "--allow-empty" if command == "verify" => allow_empty = true,
            a if a.starts_with("--") => return Err("unknown option".into()),
            _ if input.is_some() => return Err("more than one input file".into()),
            _ => input = Some(arg),
        }
    }
    Ok(Parsed::Run(Args {
        command,
        prev,
        manifest,
        allow_empty,
        input: input.ok_or("missing input file")?,
    }))
}

fn read_file(path: &str) -> Result<Vec<u8>, String> {
    if path == "-" {
        let mut buf = Vec::new();
        std::io::stdin()
            .read_to_end(&mut buf)
            .map_err(|e| format!("reading stdin: {}", e.kind()))?;
        Ok(buf)
    } else {
        std::fs::read(path).map_err(|e| format!("reading {path}: {}", e.kind()))
    }
}

fn failure_json(err: &ChainError) -> Value {
    json!({
        "ok": false,
        "index": err.index,
        "line": err.index.map(|i| i + 1),
        "column": err.column,
        "field": err.field,
        "reason": err.kind.as_str(),
        "detail": err.detail,
    })
}

fn summary_json(s: &SegmentSummary, manifest_checked: bool) -> Value {
    json!({
        "ok": true,
        "record_count": s.record_count,
        "start_prev_hash": s.start_prev_hash,
        "first_record_hash": s.first_record_hash,
        "last_record_hash": s.last_record_hash,
        "min_accessed_at": s.min_accessed_at,
        "max_accessed_at": s.max_accessed_at,
        "sha256": s.sha256,
        "manifest_checked": manifest_checked,
        "tail_truncation_detectable": manifest_checked,
    })
}

fn fail(err: &ChainError) -> ExitCode {
    println!("{}", failure_json(err));
    eprintln!("access-log-chain: {err}");
    ExitCode::from(1)
}

fn verify(args: &Args, data: &[u8]) -> Result<Result<(SegmentSummary, bool), ChainError>, String> {
    let Some(path) = &args.manifest else {
        let prev = args.prev.as_deref().unwrap_or(GENESIS_PREV_HASH);
        let r = if args.allow_empty {
            verify_segment_allow_empty(data, prev)
        } else {
            verify_segment(data, prev)
        };
        return Ok(r.map(|s| (s, false)));
    };
    let raw = read_file(path)?;
    let manifest = match parse_manifest(&raw) {
        Ok(m) => m,
        Err(e) => return Ok(Err(e)),
    };
    if args
        .prev
        .as_ref()
        .is_some_and(|p| *p != manifest.start_prev_hash)
    {
        return Ok(Err(ChainError {
            index: None,
            kind: ErrorKind::ManifestMismatch,
            field: Some("start_prev_hash"),
            column: None,
            detail: "--prev contradicts the manifest",
        }));
    }
    Ok(verify_with_manifest(data, &manifest).map(|s| (s, true)))
}

fn run(args: Args) -> Result<ExitCode, String> {
    let data = read_file(&args.input)?;
    let prev = args.prev.as_deref().unwrap_or(GENESIS_PREV_HASH);
    match args.command.as_str() {
        "append" => {
            let out = parse_unchained(&data)
                .and_then(|r| append(prev, r))
                .and_then(|c| to_jsonl(&c));
            match out {
                Ok(text) => {
                    std::io::stdout()
                        .write_all(text.as_bytes())
                        .map_err(|e| format!("writing stdout: {}", e.kind()))?;
                    Ok(ExitCode::SUCCESS)
                }
                Err(e) => Ok(fail(&e)),
            }
        }
        "manifest" => match build_manifest(&data, prev) {
            Ok(m) => {
                let text = serde_json::to_string_pretty(&m)
                    .map_err(|_| "manifest cannot be serialised".to_string())?;
                println!("{text}");
                Ok(ExitCode::SUCCESS)
            }
            Err(e) => Ok(fail(&e)),
        },
        "verify" => match verify(&args, &data)? {
            Ok((s, checked)) => {
                println!("{}", summary_json(&s, checked));
                Ok(ExitCode::SUCCESS)
            }
            Err(e) => Ok(fail(&e)),
        },
        _ => Err("unknown command".into()),
    }
}

fn main() -> ExitCode {
    let raw: Vec<String> = std::env::args().skip(1).collect();
    let args = match parse_args(raw) {
        Ok(Parsed::Help) => {
            println!("{USAGE}");
            return ExitCode::SUCCESS;
        }
        Ok(Parsed::Run(a)) => a,
        Err(e) => {
            eprintln!("access-log-chain: {e}\n{USAGE}");
            return ExitCode::from(2);
        }
    };
    match run(args) {
        Ok(code) => code,
        Err(e) => {
            eprintln!("access-log-chain: {e}");
            ExitCode::from(2)
        }
    }
}
