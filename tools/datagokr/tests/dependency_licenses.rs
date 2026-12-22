//! Dependency license gate for the tools/ workspace (Issue #77, alongside the license gate of
//! #26 which covers VERSIONS.md only). Every package in Cargo.lock, on every target platform,
//! must declare an SPDX expression satisfiable with the permissive allow-list below.
//!
//! Runs `cargo metadata --locked --offline`, so the crates must already be fetched
//! (`make tools-check` runs `cargo fetch --locked` first).

use std::process::Command;

/// Permissive licenses accepted for build and runtime dependencies of tools/. Adding one is a
/// reviewed change (license policy, owner decision).
const ALLOWED: &[&str] = &[
    "Apache-2.0",
    "Apache-2.0 WITH LLVM-exception",
    "MIT",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "ISC",
    "Unicode-3.0",
];

#[derive(Debug, PartialEq)]
enum Tok {
    Id(String),
    And,
    Or,
    With,
    Open,
    Close,
}

fn tokens(expr: &str) -> Vec<Tok> {
    expr.replace('(', " ( ")
        .replace(')', " ) ")
        .split_whitespace()
        .map(|t| match t {
            "AND" => Tok::And,
            "OR" => Tok::Or,
            "WITH" => Tok::With,
            "(" => Tok::Open,
            ")" => Tok::Close,
            // Old crates write `MIT/Apache-2.0`, which means OR.
            id => Tok::Id(id.to_string()),
        })
        .collect()
}

/// Recursive descent: or := and (OR and)*; and := atom (AND atom)*;
/// atom := ID [WITH ID] | '(' or ')'. Returns whether the expression is satisfiable.
struct Parser {
    toks: Vec<Tok>,
    pos: usize,
}

impl Parser {
    fn or(&mut self) -> Result<bool, String> {
        let mut ok = self.and()?;
        while self.toks.get(self.pos) == Some(&Tok::Or) {
            self.pos += 1;
            ok |= self.and()?;
        }
        Ok(ok)
    }
    fn and(&mut self) -> Result<bool, String> {
        let mut ok = self.atom()?;
        while self.toks.get(self.pos) == Some(&Tok::And) {
            self.pos += 1;
            ok &= self.atom()?;
        }
        Ok(ok)
    }
    fn atom(&mut self) -> Result<bool, String> {
        match self.toks.get(self.pos) {
            Some(Tok::Open) => {
                self.pos += 1;
                let ok = self.or()?;
                if self.toks.get(self.pos) != Some(&Tok::Close) {
                    return Err("unbalanced parenthesis".into());
                }
                self.pos += 1;
                Ok(ok)
            }
            Some(Tok::Id(id)) => {
                let mut id = id.clone();
                self.pos += 1;
                if self.toks.get(self.pos) == Some(&Tok::With) {
                    match self.toks.get(self.pos + 1) {
                        Some(Tok::Id(exc)) => id = format!("{id} WITH {exc}"),
                        _ => return Err("WITH without exception".into()),
                    }
                    self.pos += 2;
                }
                if id.contains('/') {
                    return Ok(id.split('/').any(|p| ALLOWED.contains(&p)));
                }
                Ok(ALLOWED.contains(&id.as_str()))
            }
            other => Err(format!("unexpected token {other:?}")),
        }
    }
}

fn satisfiable(expr: &str) -> Result<bool, String> {
    let mut p = Parser {
        toks: tokens(expr),
        pos: 0,
    };
    let ok = p.or()?;
    if p.pos != p.toks.len() {
        return Err("trailing tokens".into());
    }
    Ok(ok)
}

#[test]
fn spdx_evaluator() {
    assert_eq!(satisfiable("MIT OR Apache-2.0"), Ok(true));
    assert_eq!(satisfiable("Unlicense OR MIT"), Ok(true));
    assert_eq!(satisfiable("Apache-2.0 AND ISC"), Ok(true));
    assert_eq!(satisfiable("(MIT OR Apache-2.0) AND Unicode-3.0"), Ok(true));
    assert_eq!(
        satisfiable("Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT"),
        Ok(true)
    );
    assert_eq!(satisfiable("MIT/Apache-2.0"), Ok(true));
    assert_eq!(satisfiable("MPL-2.0"), Ok(false));
    assert_eq!(satisfiable("CDLA-Permissive-2.0"), Ok(false));
    assert_eq!(satisfiable("MIT AND GPL-3.0-only"), Ok(false));
    assert_eq!(satisfiable("OpenSSL"), Ok(false));
    assert!(satisfiable("(MIT").is_err());
}

#[test]
fn every_locked_package_has_an_allowed_license() {
    let manifest = concat!(env!("CARGO_MANIFEST_DIR"), "/../Cargo.toml");
    let out = Command::new(env!("CARGO"))
        .args([
            "metadata",
            "--format-version",
            "1",
            "--locked",
            "--offline",
            "--manifest-path",
            manifest,
        ])
        .output()
        .expect("run cargo metadata");
    assert!(
        out.status.success(),
        "cargo metadata failed (run `cargo fetch --locked` first): {}",
        String::from_utf8_lossy(&out.stderr)
    );
    let meta: serde_json::Value = serde_json::from_slice(&out.stdout).unwrap();
    let packages = meta["packages"].as_array().unwrap();
    assert!(packages.len() > 10, "expected the full dependency graph");
    let mut bad = Vec::new();
    for p in packages {
        let name = p["name"].as_str().unwrap();
        let version = p["version"].as_str().unwrap();
        match p["license"].as_str() {
            None => bad.push(format!("{name} {version}: no SPDX license field")),
            Some(expr) => match satisfiable(expr) {
                Ok(true) => {}
                Ok(false) => bad.push(format!("{name} {version}: {expr}")),
                Err(e) => bad.push(format!("{name} {version}: unparsable {expr:?} ({e})")),
            },
        }
    }
    assert!(
        bad.is_empty(),
        "licenses outside the allow-list:\n{}",
        bad.join("\n")
    );
}
