//! Fixture-based tests: saved response bodies -> decision, envelope and items.

use datagokr::decision::decide;
use datagokr::envelope::{Format, Kind};
use datagokr::result_code::Class;
use serde_json::json;

fn fixture(name: &str) -> Vec<u8> {
    let path = format!("{}/tests/fixtures/{name}", env!("CARGO_MANIFEST_DIR"));
    std::fs::read(&path).unwrap_or_else(|e| panic!("{path}: {e}"))
}

#[test]
fn every_fixture_has_the_expected_decision() {
    // (file, class, reason, items, format)
    let cases: &[(&str, Class, &str, usize, Option<Format>)] = &[
        (
            "json_normal.json",
            Class::Ok,
            "result_code_00_NORMAL_SERVICE",
            3,
            Some(Format::Json),
        ),
        (
            "json_single_item.json",
            Class::Ok,
            "result_code_00_NORMAL_SERVICE",
            1,
            Some(Format::Json),
        ),
        (
            "json_empty_items.json",
            Class::Ok,
            "result_code_00_NORMAL_SERVICE",
            0,
            Some(Format::Json),
        ),
        (
            "json_bare_items_array.json",
            Class::Ok,
            "result_code_00_NORMAL_SERVICE",
            2,
            Some(Format::Json),
        ),
        (
            "json_nodata_03.json",
            Class::Quarantine,
            "result_code_03_NODATA_ERROR",
            0,
            Some(Format::Json),
        ),
        (
            "json_retryable_05.json",
            Class::Retryable,
            "result_code_05_SERVICETIMEOUT_ERROR",
            0,
            Some(Format::Json),
        ),
        (
            "json_fail_11.json",
            Class::Fail,
            "result_code_11_NO_MANDATORY_REQUEST_PARAMETERS_ERROR",
            0,
            Some(Format::Json),
        ),
        (
            "json_unknown_code.json",
            Class::Fail,
            "unknown_result_code",
            0,
            Some(Format::Json),
        ),
        (
            "json_missing_header.json",
            Class::Quarantine,
            "missing_result_code",
            1,
            Some(Format::Json),
        ),
        (
            "xml_normal.xml",
            Class::Ok,
            "result_code_00_NORMAL_SERVICE",
            2,
            Some(Format::Xml),
        ),
        (
            "xml_single_item.xml",
            Class::Ok,
            "result_code_00_NORMAL_SERVICE",
            1,
            Some(Format::Xml),
        ),
        (
            "xml_empty_items.xml",
            Class::Ok,
            "result_code_00_NORMAL_SERVICE",
            0,
            Some(Format::Xml),
        ),
        (
            "xml_service_error_30.xml",
            Class::Fail,
            "result_code_30_SERVICE_KEY_IS_NOT_REGISTERED_ERROR",
            0,
            Some(Format::Xml),
        ),
        (
            "xml_service_error_22.xml",
            Class::Retryable,
            "result_code_22_LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR",
            0,
            Some(Format::Xml),
        ),
        (
            "xml_doctype_refused.xml",
            Class::Quarantine,
            "xml_doctype_refused",
            0,
            None,
        ),
        (
            "html_gateway_error.html",
            Class::Quarantine,
            "no_envelope",
            0,
            None,
        ),
    ];
    let listed: std::collections::BTreeSet<&str> = cases.iter().map(|c| c.0).collect();
    let on_disk: std::collections::BTreeSet<String> =
        std::fs::read_dir(format!("{}/tests/fixtures", env!("CARGO_MANIFEST_DIR")))
            .unwrap()
            .map(|e| e.unwrap().file_name().into_string().unwrap())
            .collect();
    assert_eq!(
        on_disk
            .iter()
            .map(String::as_str)
            .collect::<std::collections::BTreeSet<_>>(),
        listed,
        "every fixture is covered by exactly one case"
    );
    for (file, class, reason, items, format) in cases {
        let d = decide(200, &fixture(file));
        assert_eq!((d.class, d.reason.as_str()), (*class, *reason), "{file}");
        assert_eq!(d.envelope.as_ref().map(|e| e.format), *format, "{file}");
        assert_eq!(
            d.envelope.as_ref().map_or(0, |e| e.items.len()),
            *items,
            "{file}"
        );
    }
}

#[test]
fn json_normal_items_and_paging() {
    let env = decide(200, &fixture("json_normal.json")).envelope.unwrap();
    assert_eq!(
        (env.num_of_rows, env.page_no, env.total_count),
        (Some(10), Some(1), Some(3))
    );
    assert_eq!(env.result_msg.as_deref(), Some("NORMAL SERVICE."));
    assert_eq!(
        env.items[1],
        json!({"stationName": "Station B", "dataTime": "2026-12-01 10:00", "pm10Value": "-"})
    );
}

#[test]
fn single_item_json_and_xml_normalise_to_the_same_shape() {
    let j = decide(200, &fixture("json_single_item.json"))
        .envelope
        .unwrap();
    let x = decide(200, &fixture("xml_single_item.xml"))
        .envelope
        .unwrap();
    assert_eq!(j.items.len(), 1);
    assert_eq!(
        x.items,
        vec![json!({"stationName": "Station A", "pm10Value": "31"})]
    );
}

#[test]
fn xml_normal_values_are_strings_with_entities_resolved() {
    let env = decide(200, &fixture("xml_normal.xml")).envelope.unwrap();
    assert_eq!(
        (env.num_of_rows, env.page_no, env.total_count),
        (Some(10), Some(1), Some(2))
    );
    assert_eq!(
        env.items[1],
        json!({"stationName": "Station B & C", "dataTime": "2026-12-01 10:00", "pm10Value": ""})
    );
}

#[test]
fn xml_service_error_envelope_is_read() {
    let env = decide(200, &fixture("xml_service_error_30.xml"))
        .envelope
        .unwrap();
    assert_eq!(env.kind, Kind::ServiceError);
    assert_eq!(env.result_code.as_deref(), Some("30"));
    assert_eq!(
        env.result_msg.as_deref(),
        Some("SERVICE_KEY_IS_NOT_REGISTERED_ERROR / SERVICE ERROR")
    );
}

#[test]
fn http_status_overrides_the_body() {
    assert_eq!(
        decide(503, &fixture("json_normal.json")).class,
        Class::Retryable
    );
    assert_eq!(
        decide(429, &fixture("json_normal.json")).class,
        Class::Retryable
    );
    let d = decide(403, &fixture("xml_service_error_30.xml"));
    assert_eq!(d.class, Class::Fail);
    assert_eq!(
        d.reason,
        "http_403_result_code_30_SERVICE_KEY_IS_NOT_REGISTERED_ERROR"
    );
}
