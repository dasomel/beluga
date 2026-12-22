//! Parsing of data.go.kr response envelopes, JSON and XML.
//!
//! Shapes handled:
//! - Standard: `response.header.{resultCode,resultMsg}` and
//!   `response.body.{items,numOfRows,pageNo,totalCount}` (the `response` wrapper is optional).
//! - Service error: `OpenAPI_ServiceResponse.cmmMsgHeader.{returnReasonCode,returnAuthMsg,errMsg}`,
//!   which the portal gateway returns as XML (key not registered, quota exceeded, ...) even when
//!   JSON was requested. The Java starter cannot read it (it parses JSON only).
//!
//! Items are normalised as in `EgovOpenApiItemsNormalizer`: `items` missing, null or `""` -> no
//! items; `items` an array -> those items; `items.item` an array -> those items; `items.item` a
//! single object -> one item (the portal's single-result quirk); `items` an object without
//! `item` -> one item. Stricter than Java: a non-empty string in `items`/`item` and an item that
//! is not an object are parse errors (quarantine), not silently empty.
//!
//! XML is converted to the same JSON tree first: an element with only text becomes a string,
//! an empty element becomes `""`, child elements become object members, repeated names become
//! arrays, attributes become `@name` members. XML has no types, so every XML item value is a
//! string. A DOCTYPE is refused (no DTD, no entity expansion: no XXE, no billion laughs) and
//! only the five predefined entities and character references are resolved.

use quick_xml::events::Event;
use serde_json::{Map, Value};

/// Deepest nesting accepted in either format.
pub const MAX_DEPTH: usize = 64;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    Json,
    Xml,
}

impl Format {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Json => "json",
            Self::Xml => "xml",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    /// `response.header` / `response.body`.
    Standard,
    /// `OpenAPI_ServiceResponse.cmmMsgHeader`.
    ServiceError,
}

/// A parsed envelope. Items are always JSON objects.
#[derive(Clone, Debug, PartialEq)]
pub struct Envelope {
    pub format: Format,
    pub kind: Kind,
    pub result_code: Option<String>,
    pub result_msg: Option<String>,
    pub num_of_rows: Option<u64>,
    pub page_no: Option<u64>,
    pub total_count: Option<u64>,
    pub items: Vec<Value>,
}

/// Resource limits for parsing one untrusted body.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Limits {
    /// Most items accepted on one page. More is `too_many_items` (quarantine), checked while
    /// streaming XML (count of `item` elements) and after parsing JSON.
    pub max_items: usize,
    /// Most nodes in one body: XML elements, or JSON values counted before the tree is built.
    pub max_nodes: usize,
    /// Most nodes that hold other nodes (JSON objects and arrays, XML elements with child
    /// elements). Each costs a map or vector, so this bounds a flood of tiny objects.
    pub max_containers: usize,
}

impl Limits {
    /// Limits derived from a per-page item cap: nodes `max(500_000, 50 * items)`, containers
    /// `4 * items + 64` (an item, an optional nested object or two, and the envelope).
    pub fn for_items(max_items: usize) -> Self {
        Self {
            max_items,
            max_nodes: 500_000usize.max(max_items.saturating_mul(50)),
            max_containers: max_items.saturating_mul(4).saturating_add(64),
        }
    }
}

impl Default for Limits {
    fn default() -> Self {
        Self::for_items(10_000)
    }
}

/// Why a body is not a usable envelope. Messages name the problem, never body content.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ParseError {
    EmptyBody,
    NotUtf8,
    /// Neither JSON nor XML (HTML error page, plain text, ...).
    Unrecognised,
    MalformedJson,
    MalformedXml,
    XmlDoctypeRefused,
    XmlEncodingUnsupported,
    XmlUnknownEntity,
    /// A character reference to a character XML 1.0 does not allow (NUL, most C0 controls,
    /// U+FFFE/U+FFFF), also when it reaches an attribute value.
    XmlInvalidChar,
    TooDeep,
    /// More items than [`Limits::max_items`].
    TooManyItems,
    /// More nodes or containers than [`Limits`] allows.
    TooManyNodes,
    /// Valid JSON/XML without a known envelope.
    NoEnvelope,
    /// A paging field that is not a non-negative integer.
    BadNumber(&'static str),
    /// `items` or `items.item` is a non-empty string or a number/boolean.
    ItemsShape,
    ItemNotObject,
}

impl ParseError {
    /// Stable snake_case reason, used as the quarantine reason.
    pub fn reason(&self) -> String {
        match self {
            Self::EmptyBody => "empty_body".into(),
            Self::NotUtf8 => "body_not_utf8".into(),
            Self::Unrecognised => "unrecognised_body".into(),
            Self::MalformedJson => "malformed_json".into(),
            Self::MalformedXml => "malformed_xml".into(),
            Self::XmlDoctypeRefused => "xml_doctype_refused".into(),
            Self::XmlEncodingUnsupported => "xml_encoding_unsupported".into(),
            Self::XmlUnknownEntity => "xml_unknown_entity".into(),
            Self::XmlInvalidChar => "xml_invalid_char".into(),
            Self::TooDeep => "nesting_too_deep".into(),
            Self::TooManyItems => "too_many_items".into(),
            Self::TooManyNodes => "too_many_nodes".into(),
            Self::NoEnvelope => "no_envelope".into(),
            Self::BadNumber(field) => format!("bad_number_{field}"),
            Self::ItemsShape => "items_shape".into(),
            Self::ItemNotObject => "item_not_object".into(),
        }
    }
}

impl std::fmt::Display for ParseError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.reason())
    }
}

impl std::error::Error for ParseError {}

/// Parses a body with the default [`Limits`].
pub fn parse(body: &[u8]) -> Result<Envelope, ParseError> {
    parse_with(body, &Limits::default())
}

/// Parses a body, detecting JSON or XML from the first non-whitespace character.
pub fn parse_with(body: &[u8], limits: &Limits) -> Result<Envelope, ParseError> {
    let text = std::str::from_utf8(body).map_err(|_| ParseError::NotUtf8)?;
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    match text.trim_start().as_bytes().first() {
        None => Err(ParseError::EmptyBody),
        Some(b'{') => parse_json(text, limits),
        Some(b'<') => parse_xml(text, limits),
        Some(_) => Err(ParseError::Unrecognised),
    }
}

/// Parses a JSON body.
pub fn parse_json(text: &str, limits: &Limits) -> Result<Envelope, ParseError> {
    let (containers, nodes) = json_shape(text);
    if containers > limits.max_containers || nodes > limits.max_nodes {
        return Err(ParseError::TooManyNodes);
    }
    let value: Value = serde_json::from_str(text).map_err(|e| {
        if e.to_string().contains("recursion limit") {
            ParseError::TooDeep
        } else {
            ParseError::MalformedJson
        }
    })?;
    if depth(&value) > MAX_DEPTH {
        return Err(ParseError::TooDeep);
    }
    from_tree(value, Format::Json, limits)
}

/// Parses an XML body.
pub fn parse_xml(text: &str, limits: &Limits) -> Result<Envelope, ParseError> {
    let tree = xml_to_tree(text, limits)?;
    from_tree(tree, Format::Xml, limits)
}

/// Counts JSON containers (`{`, `[`) and values (containers plus `,` separators) outside
/// strings, without building anything. An estimate, good enough for a limit.
fn json_shape(text: &str) -> (usize, usize) {
    let (mut containers, mut nodes) = (0usize, 1usize);
    let (mut in_string, mut escaped) = (false, false);
    for b in text.bytes() {
        if in_string {
            match (escaped, b) {
                (true, _) => escaped = false,
                (false, b'\\') => escaped = true,
                (false, b'"') => in_string = false,
                _ => {}
            }
            continue;
        }
        match b {
            b'"' => in_string = true,
            b'{' | b'[' => {
                containers += 1;
                nodes += 1;
            }
            b',' => nodes += 1,
            _ => {}
        }
    }
    (containers, nodes)
}

fn depth(value: &Value) -> usize {
    // Iterative, so a hostile document cannot overflow the stack here.
    let mut max = 0;
    let mut stack = vec![(value, 1usize)];
    while let Some((v, d)) = stack.pop() {
        max = max.max(d);
        match v {
            Value::Array(a) => stack.extend(a.iter().map(|c| (c, d + 1))),
            Value::Object(o) => stack.extend(o.values().map(|c| (c, d + 1))),
            _ => {}
        }
    }
    max
}

fn from_tree(mut root: Value, format: Format, limits: &Limits) -> Result<Envelope, ParseError> {
    // Take the items out first (no copy of the item array), then read the rest.
    let items = take_items(&mut root);
    let root = root.as_object().ok_or(ParseError::NoEnvelope)?;
    if let Some(err) = root.get("OpenAPI_ServiceResponse") {
        let header = err.get("cmmMsgHeader").ok_or(ParseError::NoEnvelope)?;
        let msg = [
            text_field(header, "returnAuthMsg"),
            text_field(header, "errMsg"),
        ]
        .into_iter()
        .flatten()
        .collect::<Vec<_>>()
        .join(" / ");
        return Ok(Envelope {
            format,
            kind: Kind::ServiceError,
            result_code: text_field(header, "returnReasonCode"),
            result_msg: if msg.is_empty() { None } else { Some(msg) },
            num_of_rows: None,
            page_no: None,
            total_count: None,
            items: Vec::new(),
        });
    }
    let response = match root.get("response") {
        Some(Value::Object(r)) => r,
        Some(_) => return Err(ParseError::NoEnvelope),
        None if root.contains_key("header") || root.contains_key("body") => root,
        None => return Err(ParseError::NoEnvelope),
    };
    let header = response.get("header");
    let body = match response.get("body") {
        Some(Value::Object(b)) => Some(b),
        None | Some(Value::Null) => None,
        Some(Value::String(s)) if s.trim().is_empty() => None,
        Some(_) => return Err(ParseError::NoEnvelope),
    };
    let number = |field: &'static str| -> Result<Option<u64>, ParseError> {
        match body.and_then(|b| b.get(field)) {
            None | Some(Value::Null) => Ok(None),
            Some(Value::Number(n)) => n.as_u64().map(Some).ok_or(ParseError::BadNumber(field)),
            Some(Value::String(s)) if s.trim().is_empty() => Ok(None),
            Some(Value::String(s)) => {
                let s = s.trim();
                if s.len() > 19 || !s.bytes().all(|b| b.is_ascii_digit()) {
                    return Err(ParseError::BadNumber(field));
                }
                s.parse()
                    .map(Some)
                    .map_err(|_| ParseError::BadNumber(field))
            }
            Some(_) => Err(ParseError::BadNumber(field)),
        }
    };
    Ok(Envelope {
        format,
        kind: Kind::Standard,
        result_code: header.and_then(|h| text_field(h, "resultCode")),
        result_msg: header.and_then(|h| text_field(h, "resultMsg")),
        num_of_rows: number("numOfRows")?,
        page_no: number("pageNo")?,
        total_count: number("totalCount")?,
        items: normalize_items(items, limits.max_items)?,
    })
}

/// Removes `body.items` (with or without the `response` wrapper) from the tree.
fn take_items(root: &mut Value) -> Option<Value> {
    let root = root.as_object_mut()?;
    let response = match root.get("response") {
        Some(Value::Object(_)) => root.get_mut("response")?.as_object_mut()?,
        _ => root,
    };
    response.get_mut("body")?.as_object_mut()?.remove("items")
}

/// A header field as text: strings as-is, numbers formatted (`3` -> `"3"`).
fn text_field(parent: &Value, name: &str) -> Option<String> {
    match parent.get(name)? {
        Value::String(s) => Some(s.trim().to_string()),
        Value::Number(n) => Some(n.to_string()),
        _ => None,
    }
}

fn is_empty_marker(v: &Value) -> bool {
    match v {
        Value::Null => true,
        Value::String(s) => s.trim().is_empty(),
        _ => false,
    }
}

/// Normalises `body.items` into a list of objects (see module docs), taking ownership so the
/// item array is moved, not copied. More than `max_items` items is [`ParseError::TooManyItems`].
pub fn normalize_items(items: Option<Value>, max_items: usize) -> Result<Vec<Value>, ParseError> {
    let item_node = match items {
        None => return Ok(Vec::new()),
        Some(v) if is_empty_marker(&v) => return Ok(Vec::new()),
        Some(v @ Value::Array(_)) => v,
        Some(Value::Object(mut o)) => match o.remove("item") {
            Some(item) => item,
            None if o.is_empty() => return Ok(Vec::new()),
            None => Value::Object(o),
        },
        Some(_) => return Err(ParseError::ItemsShape),
    };
    let list: Vec<Value> = match item_node {
        v if is_empty_marker(&v) => Vec::new(),
        Value::Array(a) => a,
        v @ Value::Object(_) => vec![v],
        _ => return Err(ParseError::ItemsShape),
    };
    if list.len() > max_items {
        return Err(ParseError::TooManyItems);
    }
    if list.iter().any(|v| !v.is_object()) {
        return Err(ParseError::ItemNotObject);
    }
    Ok(list)
}

// ------------------------------------------------------------------ XML -> tree ------

struct Frame {
    name: String,
    members: Map<String, Value>,
    text: String,
    /// Has a child element (counted once against `max_containers`).
    container: bool,
}

impl Frame {
    fn new(name: String) -> Self {
        Self {
            name,
            members: Map::new(),
            text: String::new(),
            container: false,
        }
    }

    fn into_value(self) -> Value {
        if self.members.is_empty() {
            return Value::String(self.text);
        }
        let mut members = self.members;
        // Whitespace between child elements is formatting, not content.
        if !self.text.trim().is_empty() {
            members.insert("#text".into(), Value::String(self.text));
        }
        Value::Object(members)
    }
}

fn add_member(members: &mut Map<String, Value>, name: String, value: Value) {
    match members.get_mut(&name) {
        None => {
            members.insert(name, value);
        }
        // XML text and attributes never produce arrays, so an array here is a repetition.
        Some(Value::Array(list)) => list.push(value),
        Some(existing) => {
            let first = existing.take();
            *existing = Value::Array(vec![first, value]);
        }
    }
}

fn resolve_entity(name: &str) -> Result<char, ParseError> {
    match name {
        "lt" => Ok('<'),
        "gt" => Ok('>'),
        "amp" => Ok('&'),
        "apos" => Ok('\''),
        "quot" => Ok('"'),
        _ => {
            let num = name.strip_prefix('#').ok_or(ParseError::XmlUnknownEntity)?;
            let code = match num.strip_prefix('x').or_else(|| num.strip_prefix('X')) {
                Some(hex) => u32::from_str_radix(hex, 16),
                None => num.parse::<u32>(),
            }
            .map_err(|_| ParseError::XmlUnknownEntity)?;
            let ch = char::from_u32(code).ok_or(ParseError::XmlInvalidChar)?;
            if is_xml_char(ch) {
                Ok(ch)
            } else {
                Err(ParseError::XmlInvalidChar)
            }
        }
    }
}

/// XML 1.0 `Char`: #x9 | #xA | #xD | [#x20-#xD7FF] | [#xE000-#xFFFD] | [#x10000-#x10FFFF].
fn is_xml_char(c: char) -> bool {
    matches!(c, '\u{9}' | '\u{A}' | '\u{D}' | '\u{20}'..='\u{D7FF}' | '\u{E000}'..='\u{FFFD}' | '\u{10000}'..='\u{10FFFF}')
}

fn xml_to_tree(text: &str, limits: &Limits) -> Result<Value, ParseError> {
    let mut reader = quick_xml::Reader::from_str(text);
    reader.config_mut().check_end_names = true;
    let mut stack: Vec<Frame> = Vec::new();
    let mut root: Option<(String, Value)> = None;
    let mut elements = 0usize;
    let mut containers = 0usize;
    let mut items = 0usize;
    loop {
        let event = reader.read_event().map_err(|_| ParseError::MalformedXml)?;
        match event {
            Event::Decl(decl) => {
                if let Some(enc) = decl.encoding() {
                    let enc = enc.map_err(|_| ParseError::MalformedXml)?;
                    let enc = enc.to_ascii_lowercase();
                    if enc != "utf-8" && enc != "utf8" {
                        return Err(ParseError::XmlEncodingUnsupported);
                    }
                }
            }
            Event::DocType(_) => return Err(ParseError::XmlDoctypeRefused),
            Event::Start(ref start) | Event::Empty(ref start) => {
                let is_empty = matches!(event, Event::Empty(_));
                if root.is_some() {
                    return Err(ParseError::MalformedXml);
                }
                if stack.len() >= MAX_DEPTH {
                    return Err(ParseError::TooDeep);
                }
                elements += 1;
                if elements > limits.max_nodes {
                    return Err(ParseError::TooManyNodes);
                }
                if let Some(parent) = stack.last_mut()
                    && !parent.container
                {
                    parent.container = true;
                    containers += 1;
                    if containers > limits.max_containers {
                        return Err(ParseError::TooManyNodes);
                    }
                }
                let name = start.local_name().as_ref().to_string();
                if name == "item" {
                    items += 1;
                    if items > limits.max_items {
                        return Err(ParseError::TooManyItems);
                    }
                }
                let mut frame = Frame::new(name);
                for attr in start.attributes() {
                    let attr = attr.map_err(|_| ParseError::MalformedXml)?;
                    if attr.key.as_ref().starts_with("xmlns") {
                        continue;
                    }
                    let key = attr.key.local_name().as_ref().to_string();
                    let value = attr
                        .normalized_value(quick_xml::XmlVersion::Implicit1_0)
                        .map_err(|_| ParseError::XmlUnknownEntity)?;
                    if !value.chars().all(is_xml_char) {
                        return Err(ParseError::XmlInvalidChar);
                    }
                    frame
                        .members
                        .insert(format!("@{key}"), Value::String(value.into_owned()));
                }
                if is_empty {
                    close(&mut stack, &mut root, frame);
                } else {
                    stack.push(frame);
                }
            }
            Event::End(_) => {
                let frame = stack.pop().ok_or(ParseError::MalformedXml)?;
                close(&mut stack, &mut root, frame);
            }
            Event::Text(t) => {
                let content = t.xml10_content();
                match stack.last_mut() {
                    Some(frame) => frame.text.push_str(&content),
                    None if content.trim().is_empty() => {}
                    None => return Err(ParseError::MalformedXml),
                }
            }
            Event::CData(c) => match stack.last_mut() {
                Some(frame) => frame.text.push_str(&c.xml10_content()),
                None => return Err(ParseError::MalformedXml),
            },
            Event::GeneralRef(r) => {
                let ch = resolve_entity(&r.xml10_content())?;
                match stack.last_mut() {
                    Some(frame) => frame.text.push(ch),
                    None => return Err(ParseError::MalformedXml),
                }
            }
            Event::Comment(_) | Event::PI(_) => {}
            Event::Eof => break,
        }
    }
    if !stack.is_empty() {
        return Err(ParseError::MalformedXml);
    }
    let (name, value) = root.ok_or(ParseError::MalformedXml)?;
    let mut top = Map::new();
    top.insert(name, value);
    Ok(Value::Object(top))
}

fn close(stack: &mut [Frame], root: &mut Option<(String, Value)>, frame: Frame) {
    let name = frame.name.clone();
    let value = frame.into_value();
    match stack.last_mut() {
        Some(parent) => add_member(&mut parent.members, name, value),
        None => *root = Some((name, value)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn items_normalization_matches_java_cases() {
        let cases = [
            (json!({"item": [{"n": "a"}, {"n": "b"}]}), 2),
            (json!({"item": {"n": "solo"}}), 1),
            (json!([{"n": "x"}]), 1),
            (json!({"n": "bare-object"}), 1),
            (json!(""), 0),
            (json!(null), 0),
            (json!({}), 0),
            (json!({"item": ""}), 0),
            (json!({"item": []}), 0),
        ];
        for (items, n) in cases {
            assert_eq!(
                normalize_items(Some(items.clone()), 100).unwrap().len(),
                n,
                "{items}"
            );
        }
        assert_eq!(normalize_items(None, 100).unwrap().len(), 0);
    }

    #[test]
    fn items_stricter_than_java() {
        assert_eq!(
            normalize_items(Some(json!("oops")), 100),
            Err(ParseError::ItemsShape)
        );
        assert_eq!(
            normalize_items(Some(json!(5)), 100),
            Err(ParseError::ItemsShape)
        );
        assert_eq!(
            normalize_items(Some(json!({"item": "x"})), 100),
            Err(ParseError::ItemsShape)
        );
        assert_eq!(
            normalize_items(Some(json!(["a"])), 100),
            Err(ParseError::ItemNotObject)
        );
    }

    #[test]
    fn numbers_as_numbers_or_strings() {
        let env = parse(
            br#"{"response":{"header":{"resultCode":"00"},"body":{"numOfRows":"10","pageNo":1,"totalCount":" 25 ","items":""}}}"#,
        )
        .unwrap();
        assert_eq!(
            (env.num_of_rows, env.page_no, env.total_count),
            (Some(10), Some(1), Some(25))
        );
        for bad in [
            r#""-1""#,
            r#""1.5""#,
            "-1",
            "1.5",
            "true",
            r#""99999999999999999999""#,
        ] {
            let body = format!(
                r#"{{"response":{{"header":{{"resultCode":"00"}},"body":{{"totalCount":{bad}}}}}}}"#
            );
            assert_eq!(
                parse(body.as_bytes()).unwrap_err(),
                ParseError::BadNumber("totalCount"),
                "{bad}"
            );
        }
    }

    #[test]
    fn json_without_response_wrapper_and_numeric_code() {
        let env =
            parse(br#"{"header":{"resultCode":0,"resultMsg":"OK"},"body":{"items":[]}}"#).unwrap();
        assert_eq!(env.result_code.as_deref(), Some("0"));
        assert_eq!(env.kind, Kind::Standard);
    }

    #[test]
    fn unrecognised_and_malformed_bodies() {
        assert_eq!(parse(b"").unwrap_err(), ParseError::EmptyBody);
        assert_eq!(parse(b"  \n").unwrap_err(), ParseError::EmptyBody);
        assert_eq!(
            parse(b"SERVICE ERROR").unwrap_err(),
            ParseError::Unrecognised
        );
        assert_eq!(
            parse(b"{\"response\":").unwrap_err(),
            ParseError::MalformedJson
        );
        assert_eq!(parse(&[0xff, 0xfe]).unwrap_err(), ParseError::NotUtf8);
        assert_eq!(
            parse(br#"{"other":1}"#).unwrap_err(),
            ParseError::NoEnvelope
        );
        assert_eq!(
            parse(b"<html><body>502</body></html>").unwrap_err(),
            ParseError::NoEnvelope
        );
        assert_eq!(parse(b"<a><b></a>").unwrap_err(), ParseError::MalformedXml);
        assert_eq!(parse(b"<a/><b/>").unwrap_err(), ParseError::MalformedXml);
    }

    #[test]
    fn deep_nesting_is_refused() {
        let deep_json = format!("{}{}", "[".repeat(100), "]".repeat(100));
        let body = format!(r#"{{"response":{{"body":{{"items":{deep_json}}}}}}}"#);
        assert_eq!(parse(body.as_bytes()).unwrap_err(), ParseError::TooDeep);
        let deep_xml = format!("{}{}", "<a>".repeat(100), "</a>".repeat(100));
        assert_eq!(parse(deep_xml.as_bytes()).unwrap_err(), ParseError::TooDeep);
    }

    #[test]
    fn xml_entities_attributes_and_cdata() {
        let xml = r#"<?xml version="1.0" encoding="UTF-8"?>
<response><header><resultCode>00</resultCode><resultMsg>A &amp; B &#x41;&#66;</resultMsg></header>
<body><items><item id="7"><name><![CDATA[<x>]]></name><empty/></item></items><totalCount>1</totalCount></body></response>"#;
        let env = parse(xml.as_bytes()).unwrap();
        assert_eq!(env.result_msg.as_deref(), Some("A & B AB"));
        assert_eq!(
            env.items,
            vec![json!({"@id": "7", "name": "<x>", "empty": ""})]
        );
        assert_eq!(env.format, Format::Xml);
    }

    #[test]
    fn xml_doctype_unknown_entity_and_encoding_are_refused() {
        let xxe = r#"<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><response>&x;</response>"#;
        assert_eq!(
            parse(xxe.as_bytes()).unwrap_err(),
            ParseError::XmlDoctypeRefused
        );
        assert_eq!(
            parse(b"<response>&x;</response>").unwrap_err(),
            ParseError::XmlUnknownEntity
        );
        assert_eq!(
            parse(br#"<?xml version="1.0" encoding="EUC-KR"?><response/>"#).unwrap_err(),
            ParseError::XmlEncodingUnsupported
        );
    }

    #[test]
    fn xml_repeated_items_become_an_array() {
        let xml = "<response><header><resultCode>00</resultCode></header><body><items>\
                   <item><a>1</a></item><item><a>2</a></item><item><a>3</a></item></items></body></response>";
        let env = parse(xml.as_bytes()).unwrap();
        assert_eq!(
            env.items,
            vec![json!({"a": "1"}), json!({"a": "2"}), json!({"a": "3"})]
        );
    }

    #[test]
    fn item_and_element_caps() {
        let limits = Limits {
            max_items: 2,
            max_nodes: 40,
            max_containers: 12,
        };
        let xml = |n: usize| {
            format!(
                "<response><header><resultCode>00</resultCode></header><body><items>{}</items></body></response>",
                "<item><a>1</a></item>".repeat(n)
            )
        };
        assert_eq!(
            parse_with(xml(2).as_bytes(), &limits).unwrap().items.len(),
            2
        );
        assert_eq!(
            parse_with(xml(3).as_bytes(), &limits).unwrap_err(),
            ParseError::TooManyItems
        );
        let json = |n: usize| {
            let items = vec![r#"{"a":1}"#; n].join(",");
            format!(
                r#"{{"response":{{"header":{{"resultCode":"00"}},"body":{{"items":{{"item":[{items}]}}}}}}}}"#
            )
        };
        assert_eq!(
            parse_with(json(2).as_bytes(), &limits).unwrap().items.len(),
            2
        );
        assert_eq!(
            parse_with(json(3).as_bytes(), &limits).unwrap_err(),
            ParseError::TooManyItems
        );
        let flood = format!("<response>{}</response>", "<x/>".repeat(40));
        assert_eq!(
            parse_with(flood.as_bytes(), &limits).unwrap_err(),
            ParseError::TooManyNodes
        );
        let nested = format!("<response>{}</response>", "<x><y/></x>".repeat(12));
        assert_eq!(
            parse_with(nested.as_bytes(), &limits).unwrap_err(),
            ParseError::TooManyNodes,
            "13 containers"
        );
        let tiny_objects = format!(
            r#"{{"response":{{"body":{{"items":[{}]}}}}}}"#,
            vec!["{}"; 20].join(",")
        );
        assert_eq!(
            parse_with(tiny_objects.as_bytes(), &limits).unwrap_err(),
            ParseError::TooManyNodes
        );
        let many_values = format!(
            r#"{{"response":{{"body":{{"x":[{}]}}}}}}"#,
            vec!["1"; 50].join(",")
        );
        assert_eq!(
            parse_with(many_values.as_bytes(), &limits).unwrap_err(),
            ParseError::TooManyNodes
        );
        // Braces and commas inside strings are not counted.
        let in_strings = format!(
            r#"{{"response":{{"header":{{"resultCode":"00","resultMsg":"{}"}}}}}}"#,
            "{[,\\\"".repeat(100)
        );
        assert!(parse_with(in_strings.as_bytes(), &limits).is_ok());
    }

    #[test]
    fn disallowed_char_refs_are_refused() {
        for bad in [
            "&#0;", "&#x0;", "&#1;", "&#x1F;", "&#xFFFE;", "&#xFFFF;", "&#xD800;",
        ] {
            let xml =
                format!("<response><header><resultMsg>a{bad}b</resultMsg></header></response>");
            assert_eq!(
                parse(xml.as_bytes()).unwrap_err(),
                ParseError::XmlInvalidChar,
                "{bad}"
            );
        }
        let attr =
            r#"<response><header a="x&#0;y"><resultCode>00</resultCode></header></response>"#;
        // quick-xml's attribute normaliser already refuses it; either way the body is refused.
        assert!(matches!(
            parse(attr.as_bytes()).unwrap_err(),
            ParseError::XmlInvalidChar | ParseError::XmlUnknownEntity
        ));
        let ok = "<response><header><resultCode>00</resultCode><resultMsg>&#9;&#xA;&#x10FFFF;</resultMsg></header></response>";
        assert!(parse(ok.as_bytes()).is_ok());
    }
}
