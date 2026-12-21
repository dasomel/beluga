//! CLI tests. `fetch` runs against an in-process HTTP server on 127.0.0.1 (no external
//! network); `parse` runs on the saved fixtures.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpListener;
use std::path::PathBuf;
use std::process::{Command, Output};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;

const BIN: &str = env!("CARGO_BIN_EXE_datagokr");
const KEY: &str = "Tk9+a/Zz7Qw==";
const KEY_ENC: &str = "Tk9%2Ba%2FZz7Qw%3D%3D";
// Written out by hand: lower-case hex escapes, the key's own letters untouched.
const KEY_ENC_LOWER_HEX: &str = "Tk9%2ba%2fZz7Qw%3d%3d";
const KEY_JSON_ESCAPED: &str = "Tk9+a\\/Zz7Qw==";
const KEY_FRAGMENT: &str = "Zz7Qw";

fn fixture(name: &str) -> String {
    format!("{}/tests/fixtures/{name}", env!("CARGO_MANIFEST_DIR"))
}

fn tmp(test: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("datagokr-cli-{}-{test}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn run(args: &[&str], env_key: Option<&str>) -> Output {
    run_env(args, env_key, &[])
}

fn run_env(args: &[&str], env_key: Option<&str>, extra: &[(&str, &str)]) -> Output {
    let mut cmd = Command::new(BIN);
    cmd.args(args).env_remove("DATAGOKR_SERVICE_KEY");
    for (k, v) in extra {
        cmd.env(k, v);
    }
    if let Some(k) = env_key {
        cmd.env("DATAGOKR_SERVICE_KEY", k);
    }
    cmd.output().unwrap()
}

fn text(o: &Output) -> String {
    format!(
        "{}{}",
        String::from_utf8_lossy(&o.stdout),
        String::from_utf8_lossy(&o.stderr)
    )
}

fn no_partials(dir: &std::path::Path) -> bool {
    std::fs::read_dir(dir).unwrap().all(|e| {
        !e.unwrap()
            .file_name()
            .to_string_lossy()
            .ends_with(".partial")
    })
}

fn assert_no_key(s: &str) {
    for spelling in [
        KEY,
        KEY_ENC,
        KEY_ENC_LOWER_HEX,
        KEY_JSON_ESCAPED,
        KEY_FRAGMENT,
    ] {
        assert!(
            !s.contains(spelling),
            "key spelling {spelling:?} leaked in:\n{s}"
        );
    }
}

/// Serves one scripted (status, body) per connection and records each request line.
fn serve(replies: Vec<(u16, String)>) -> (String, Arc<Mutex<Vec<String>>>, JoinHandle<()>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let base = format!(
        "http://127.0.0.1:{}/1360000/Example/getList",
        listener.local_addr().unwrap().port()
    );
    let seen = Arc::new(Mutex::new(Vec::new()));
    let seen2 = Arc::clone(&seen);
    let handle = std::thread::spawn(move || {
        for (status, body) in replies {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream.try_clone().unwrap());
            let mut line = String::new();
            reader.read_line(&mut line).unwrap();
            seen2.lock().unwrap().push(line.trim_end().to_string());
            loop {
                let mut h = String::new();
                reader.read_line(&mut h).unwrap();
                if h == "\r\n" || h.is_empty() {
                    break;
                }
            }
            let resp = format!(
                "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            stream.write_all(resp.as_bytes()).unwrap();
            let _ = stream.flush();
            let mut sink = Vec::new();
            let _ = stream.read_to_end(&mut sink);
        }
    });
    (base, seen, handle)
}

fn page(total: u64, page_no: u64, rows: u64, n: u64) -> String {
    let items: Vec<String> = (0..n)
        .map(|i| format!(r#"{{"id":"{}"}}"#, (page_no - 1) * rows + i))
        .collect();
    format!(
        r#"{{"response":{{"header":{{"resultCode":"00","resultMsg":"NORMAL SERVICE."}},"body":{{"items":{{"item":[{}]}},"numOfRows":{rows},"pageNo":{page_no},"totalCount":{total}}}}}}}"#,
        items.join(",")
    )
}

fn fetch_args<'a>(base: &'a str, out: &'a str) -> Vec<&'a str> {
    vec![
        "fetch",
        "--endpoint",
        base,
        "--out",
        out,
        "--param",
        "_type=json",
        "--rows",
        "2",
        "--rate",
        "1000",
        "--max-retries",
        "2",
        "--timeout-secs",
        "5",
        "--deadline-secs",
        "30",
        "--allow-plaintext-loopback",
    ]
}

#[test]
fn fetch_pages_retries_and_writes_ndjson_without_leaking_the_key() {
    let dir = tmp("fetch-ok");
    let out = dir.join("items.ndjson");
    let out_s = out.to_str().unwrap().to_string();
    let (base, seen, server) = serve(vec![
        (503, "busy".into()),
        (200, page(3, 1, 2, 2)),
        (200, page(3, 2, 2, 1)),
    ]);
    let o = run(&fetch_args(&base, &out_s), Some(KEY));
    server.join().unwrap();
    let all = text(&o);
    assert_eq!(o.status.code(), Some(0), "{all}");
    assert_no_key(&all);
    assert!(all.contains("serviceKey=REDACTED"), "{all}");
    assert!(all.contains(r#""outcome":"complete""#), "{all}");
    let lines: Vec<String> = std::fs::read_to_string(&out)
        .unwrap()
        .lines()
        .map(str::to_string)
        .collect();
    assert_eq!(lines, [r#"{"id":"0"}"#, r#"{"id":"1"}"#, r#"{"id":"2"}"#]);
    assert!(no_partials(&dir));
    let seen = seen.lock().unwrap();
    assert_eq!(seen.len(), 3);
    for line in seen.iter() {
        assert!(
            line.contains(&format!("serviceKey={KEY_ENC}&")),
            "encoded exactly once: {line}"
        );
        assert!(!line.contains("%25"), "double encoding: {line}");
    }
    assert!(seen[2].contains("pageNo=2&numOfRows=2"), "{}", seen[2]);
}

#[test]
fn fetch_reads_the_key_from_a_file_in_encoded_form() {
    let dir = tmp("fetch-file");
    let key_file = dir.join("serviceKey");
    std::fs::write(&key_file, format!("{KEY_ENC}\n")).unwrap();
    let out = dir.join("items.ndjson");
    let out_s = out.to_str().unwrap().to_string();
    let key_s = key_file.to_str().unwrap().to_string();
    let (base, seen, server) = serve(vec![(200, page(1, 1, 2, 1))]);
    let mut args = fetch_args(&base, &out_s);
    args.extend(["--service-key-file", &key_s]);
    let o = run(&args, None);
    server.join().unwrap();
    assert_eq!(o.status.code(), Some(0), "{}", text(&o));
    assert_no_key(&text(&o));
    assert!(seen.lock().unwrap()[0].contains(&format!("serviceKey={KEY_ENC}&")));
}

#[test]
fn fetch_quarantine_writes_no_output_and_scrubs_the_saved_body() {
    let dir = tmp("fetch-quarantine");
    let out = dir.join("items.ndjson");
    let qdir = dir.join("quarantine");
    let out_s = out.to_str().unwrap().to_string();
    let q_s = qdir.to_str().unwrap().to_string();
    let echo = format!(
        "<html>bad request serviceKey={KEY_ENC} {KEY_ENC_LOWER_HEX} {{\"k\":\"{KEY_JSON_ESCAPED}\"}}</html>"
    );
    let (base, _, server) = serve(vec![(200, echo)]);
    let mut args = fetch_args(&base, &out_s);
    args.extend(["--quarantine-dir", &q_s]);
    let o = run(&args, Some(KEY));
    server.join().unwrap();
    assert_eq!(o.status.code(), Some(3), "{}", text(&o));
    assert_no_key(&text(&o));
    assert!(!out.exists() && no_partials(&dir));
    let saved = std::fs::read_to_string(qdir.join("page-1.body")).unwrap();
    assert_no_key(&saved);
    assert!(saved.contains("serviceKey=REDACTED"), "{saved}");
}

#[test]
fn fetch_mid_run_failure_discards_partial_output() {
    let dir = tmp("fetch-fail");
    let out = dir.join("items.ndjson");
    let out_s = out.to_str().unwrap().to_string();
    let err = std::fs::read_to_string(fixture("xml_service_error_30.xml")).unwrap();
    let (base, _, server) = serve(vec![(200, page(3, 1, 2, 2)), (200, err)]);
    let o = run(&fetch_args(&base, &out_s), Some(KEY));
    server.join().unwrap();
    let all = text(&o);
    assert_eq!(o.status.code(), Some(1), "{all}");
    assert!(
        all.contains("result_code_30_SERVICE_KEY_IS_NOT_REGISTERED_ERROR"),
        "{all}"
    );
    assert!(!out.exists() && no_partials(&dir));
}

#[test]
fn the_key_is_never_accepted_or_echoed_from_argv() {
    let base = "https://apis.data.go.kr/1360000/Example/getList";
    let extras: Vec<Vec<String>> = vec![
        vec!["--service-key".into(), KEY.into()],
        vec![format!("--service-key={KEY}")],
        vec!["--serviceKey".into(), KEY.into()],
        vec!["--param".into(), format!("serviceKey={KEY}")],
        vec!["--param".into(), format!("ServiceKey={KEY}")],
    ];
    for extra in &extras {
        let mut args = vec![
            "fetch",
            "--endpoint",
            base,
            "--out",
            "/nonexistent/x.ndjson",
        ];
        args.extend(extra.iter().map(String::as_str));
        let o = run(&args, Some("unused-env-key"));
        assert_eq!(o.status.code(), Some(2), "{args:?}: {}", text(&o));
        assert_no_key(&text(&o));
    }
}

#[test]
fn endpoint_with_a_query_is_refused_without_echo() {
    let url = format!("https://apis.data.go.kr/x?serviceKey={KEY_ENC}");
    let o = run(
        &["fetch", "--endpoint", &url, "--out", "/nonexistent/x"],
        Some(KEY),
    );
    assert_eq!(o.status.code(), Some(2));
    assert_no_key(&text(&o));
}

#[test]
fn missing_or_bad_key_is_a_usage_error_without_the_value() {
    let o = run(
        &[
            "fetch",
            "--endpoint",
            "https://apis.data.go.kr/x",
            "--out",
            "/nonexistent/x",
        ],
        None,
    );
    assert_eq!(o.status.code(), Some(2));
    assert!(
        text(&o).contains("DATAGOKR_SERVICE_KEY is not set"),
        "{}",
        text(&o)
    );
    let bad = format!("{KEY_ENC}%25");
    let o = run(
        &[
            "fetch",
            "--endpoint",
            "https://apis.data.go.kr/x",
            "--out",
            "/nonexistent/x",
        ],
        Some(&bad),
    );
    assert_eq!(o.status.code(), Some(2));
    assert_no_key(&text(&o));
}

#[test]
fn parse_writes_ndjson_for_good_files_only() {
    let dir = tmp("parse");
    let out = dir.join("p.ndjson");
    let out_s = out.to_str().unwrap();
    let o = run(
        &[
            "parse",
            &fixture("json_normal.json"),
            &fixture("xml_single_item.xml"),
            "--out",
            out_s,
        ],
        None,
    );
    assert_eq!(o.status.code(), Some(0), "{}", text(&o));
    assert_eq!(std::fs::read_to_string(&out).unwrap().lines().count(), 4);
    let summaries: Vec<serde_json::Value> = String::from_utf8(o.stdout)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(summaries[0]["class"], "ok");
    assert_eq!(summaries[1]["format"], "xml");

    std::fs::remove_file(&out).unwrap();
    let o = run(
        &[
            "parse",
            &fixture("json_normal.json"),
            &fixture("json_nodata_03.json"),
            "--out",
            out_s,
        ],
        None,
    );
    assert_eq!(o.status.code(), Some(3));
    assert!(!out.exists());
}

#[test]
fn parse_exit_codes_per_class() {
    let code = |f: &str, extra: &[&str]| {
        let fx = fixture(f);
        let mut args = vec!["parse", fx.as_str()];
        args.extend_from_slice(extra);
        run(&args, None).status.code()
    };
    assert_eq!(code("json_empty_items.json", &[]), Some(0));
    assert_eq!(code("xml_service_error_30.xml", &[]), Some(1));
    assert_eq!(code("json_retryable_05.json", &[]), Some(1));
    assert_eq!(code("html_gateway_error.html", &[]), Some(3));
    assert_eq!(code("json_normal.json", &["--status", "503"]), Some(1));
    assert_eq!(run(&["parse"], None).status.code(), Some(2));
    assert_eq!(run(&["bogus"], None).status.code(), Some(2));
}

#[test]
fn fetch_ignores_proxy_environment_variables() {
    let dir = tmp("fetch-proxy");
    let out = dir.join("items.ndjson");
    let out_s = out.to_str().unwrap().to_string();
    // A proxy that refuses connections: if it were used, the fetch would fail.
    let dead = TcpListener::bind("127.0.0.1:0").unwrap();
    let proxy = format!("http://127.0.0.1:{}", dead.local_addr().unwrap().port());
    drop(dead);
    let (base, seen, server) = serve(vec![(200, page(1, 1, 2, 1))]);
    let env: Vec<(&str, &str)> = [
        "HTTP_PROXY",
        "http_proxy",
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
    ]
    .iter()
    .map(|k| (*k, proxy.as_str()))
    .chain([("NO_PROXY", ""), ("no_proxy", "")])
    .collect();
    let o = run_env(&fetch_args(&base, &out_s), Some(KEY), &env);
    // Check before joining: if the proxy were used, the server would never be contacted.
    assert_eq!(o.status.code(), Some(0), "{}", text(&o));
    server.join().unwrap();
    assert_eq!(seen.lock().unwrap().len(), 1);
}

#[cfg(unix)]
#[test]
fn output_does_not_follow_a_planted_partial_symlink() {
    let dir = tmp("symlink");
    let victim = dir.join("victim.txt");
    std::fs::write(&victim, "untouched").unwrap();
    let out = dir.join("p.ndjson");
    std::os::unix::fs::symlink(&victim, dir.join("p.ndjson.partial")).unwrap();
    let o = run(
        &[
            "parse",
            &fixture("json_normal.json"),
            "--out",
            out.to_str().unwrap(),
        ],
        None,
    );
    assert_eq!(o.status.code(), Some(0), "{}", text(&o));
    assert_eq!(std::fs::read_to_string(&victim).unwrap(), "untouched");
    assert_eq!(std::fs::read_to_string(&out).unwrap().lines().count(), 3);
    let leftovers: Vec<String> = std::fs::read_dir(&dir)
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .filter(|n| n.starts_with(".p.ndjson."))
        .collect();
    assert!(leftovers.is_empty(), "{leftovers:?}");
}

#[test]
fn parse_item_cap_quarantines() {
    let o = run(
        &[
            "parse",
            &fixture("json_normal.json"),
            "--max-items-per-page",
            "2",
        ],
        None,
    );
    assert_eq!(o.status.code(), Some(3));
    assert!(text(&o).contains("too_many_items"), "{}", text(&o));
}
