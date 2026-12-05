//! Phase 9 real-world replay conformance.
//!
//! Every expectation here comes from `conformance/replay/importers/reference.py`,
//! an implementation independent of this crate. The shipping core is checked
//! against those recorded expectations for request translation, response
//! normalization and stream reassembly; the same corpora are then served over
//! loopback HTTP by `conformance/replay/server/replay_server.py` so wire
//! framing, chunking and fault injection go through NativeClient too.

use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::Duration;

use lingxi_core::lmp::{
    normalize_response, normalize_stream_events, translate_request, LmpRequest, LmpResponse,
};
use lingxi_core::sse::{SseEvent, SseParser};
use lingxi_core::{NativeClient, NativeProtocol, NativeRequestConfig};
use serde_json::{json, Map, Value};

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..")
}

fn replay_root() -> PathBuf {
    repo_root().join("conformance").join("replay")
}

fn read_json(path: &Path) -> Value {
    let bytes = std::fs::read(path).unwrap_or_else(|e| panic!("read {}: {e}", path.display()));
    serde_json::from_slice(&bytes).unwrap_or_else(|e| panic!("parse {}: {e}", path.display()))
}

fn protocol(name: &str) -> NativeProtocol {
    NativeProtocol::parse_str(name).unwrap_or_else(|| panic!("unknown protocol {name}"))
}

fn corpora() -> Vec<(String, Value)> {
    let index = read_json(&replay_root().join("index.json"));
    index["entries"]
        .as_array()
        .expect("index.entries must be an array")
        .iter()
        .map(|entry| {
            (
                entry["id"]
                    .as_str()
                    .expect("corpus id")
                    .to_string(),
                entry.clone(),
            )
        })
        .collect()
}

fn turns<'a>(entry: &'a Value) -> &'a [Value] {
    entry["files"]["turns"]
        .as_array()
        .expect("files.turns must be an array")
}

fn companion(request: &Path, suffix: &str) -> PathBuf {
    let name = request
        .file_name()
        .unwrap()
        .to_string_lossy()
        .replace(".request.json", suffix);
    request.with_file_name(name)
}

/// subset_mismatch, the Rust half of the shared replay semantics: objects may
/// carry extra keys, arrays are element-wise and at least as long, scalars
/// must be exact. Extra fields are legitimate protocol extensions; missing or
/// changed expected fields are not.
fn subset_mismatch(expected: &Value, actual: &Value, path: &str, out: &mut Vec<String>) {
    match (expected, actual) {
        (Value::Object(exp), Value::Object(act)) => {
            for (key, value) in exp {
                match act.get(key) {
                    None => out.push(format!("{path}.{key}: missing")),
                    Some(other) => subset_mismatch(value, other, &format!("{path}.{key}"), out),
                }
            }
        }
        (Value::Array(exp), Value::Array(act)) => {
            if act.len() < exp.len() {
                out.push(format!(
                    "{path}: expected at least {} items, got {}",
                    exp.len(),
                    act.len()
                ));
            }
            for (index, value) in exp.iter().enumerate() {
                if let Some(other) = act.get(index) {
                    subset_mismatch(value, other, &format!("{path}[{index}]"), out);
                }
            }
        }
        _ => {
            if expected != actual {
                out.push(format!("{path}: expected {expected}, got {actual}"));
            }
        }
    }
}

fn assert_subset(expected: &Value, actual: &Value, context: &str) {
    let mut problems = Vec::new();
    subset_mismatch(expected, actual, "$", &mut problems);
    assert!(
        problems.is_empty(),
        "{context}:\n  {}",
        problems.join("\n  ")
    );
}

/// Anthropic accepts `system`/`tool_result.content` as a string or as an array
/// of text blocks. The corpus stores the canonical string projection so this
/// representational choice cannot be mistaken for a fidelity defect.
fn flatten_text(value: &Value) -> Value {
    match value {
        Value::String(_) => value.clone(),
        Value::Array(items) => {
            let parts: Vec<String> = items
                .iter()
                .filter_map(|item| {
                    if item.is_string() {
                        item.as_str().map(str::to_string)
                    } else if item.get("type").and_then(Value::as_str) == Some("text") {
                        item.get("text").and_then(Value::as_str).map(str::to_string)
                    } else {
                        None
                    }
                })
                .collect();
            Value::String(parts.join("\n"))
        }
        other => other.clone(),
    }
}

fn canonical_request(protocol_name: &str, payload: &Value) -> Value {
    if protocol_name != "anthropic_messages" {
        return payload.clone();
    }
    let mut out = payload.clone();
    if let Some(system) = out.get("system").cloned() {
        out["system"] = flatten_text(&system);
    }
    if let Some(messages) = out.get_mut("messages").and_then(Value::as_array_mut) {
        for message in messages {
            if let Some(blocks) = message.get_mut("content").and_then(Value::as_array_mut) {
                for block in blocks {
                    if block.get("type").and_then(Value::as_str) == Some("tool_result") {
                        let content = block.get("content").cloned().unwrap_or(Value::Null);
                        block["content"] = flatten_text(&content);
                    }
                }
            }
        }
    }
    out
}

fn frames_to_events(frames: &[Value]) -> Vec<SseEvent> {
    frames
        .iter()
        .map(|frame| SseEvent {
            event: frame.get("event").and_then(Value::as_str).map(str::to_string),
            data: frame
                .get("data")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string(),
            id: frame.get("id").and_then(Value::as_str).map(str::to_string),
        })
        .collect()
}

const USAGE_KEYS: [&str; 6] = [
    "inputTokens",
    "outputTokens",
    "totalTokens",
    "reasoningTokens",
    "cacheReadTokens",
    "cacheWriteTokens",
];

fn blank_usage() -> Map<String, Value> {
    USAGE_KEYS
        .iter()
        .map(|key| ((*key).to_string(), Value::Null))
        .collect()
}

fn merge_usage(current: Option<Map<String, Value>>, update: &Map<String, Value>) -> Map<String, Value> {
    let mut current = current.unwrap_or_else(blank_usage);
    for key in ["inputTokens", "outputTokens"] {
        if update.get(key).and_then(Value::as_u64).unwrap_or(0) != 0 {
            current.insert(key.to_string(), update[key].clone());
        }
    }
    for key in ["totalTokens", "reasoningTokens", "cacheReadTokens", "cacheWriteTokens"] {
        if let Some(value) = update.get(key) {
            if !value.is_null() {
                current.insert(key.to_string(), value.clone());
            }
        }
    }
    current
}

/// Independent fold, matching reference.summarize_stream. It turns the
/// SDK's normalized event list into the same comparable shape the corpus
/// stored, so usage deltas and event ordering are actually asserted.
fn fold_stream(events: &[Value]) -> Value {
    let mut id: Option<String> = None;
    let mut text = String::new();
    let mut thinking = String::new();
    let mut order: Vec<i64> = Vec::new();
    let mut calls: BTreeMap<i64, (Option<String>, Option<String>, String)> = BTreeMap::new();
    let mut signatures: Vec<Value> = Vec::new();
    let mut finish: Option<String> = None;
    let mut usage: Option<Map<String, Value>> = None;

    for event in events {
        match event.get("type").and_then(Value::as_str).unwrap_or("") {
            "message_start" => {
                id = event.get("id").and_then(Value::as_str).map(str::to_string);
            }
            "text_delta" => {
                text.push_str(event.get("delta").and_then(Value::as_str).unwrap_or(""));
                if let Some(sig) = event.get("signature").and_then(Value::as_str) {
                    signatures.push(json!(["text", sig]));
                }
            }
            "thinking_delta" => {
                thinking.push_str(event.get("delta").and_then(Value::as_str).unwrap_or(""));
                if let Some(sig) = event.get("signature").and_then(Value::as_str) {
                    signatures.push(json!(["thinking", sig]));
                }
            }
            "tool_call_delta" => {
                let index = event.get("index").and_then(Value::as_i64).unwrap_or(0);
                let entry = calls.entry(index).or_insert_with(|| {
                    order.push(index);
                    (None, None, String::new())
                });
                if let Some(value) = event.get("id").and_then(Value::as_str) {
                    entry.0 = Some(value.to_string());
                }
                if let Some(value) = event.get("name").and_then(Value::as_str) {
                    entry.1 = Some(value.to_string());
                }
                entry
                    .2
                    .push_str(event.get("argumentsDelta").and_then(Value::as_str).unwrap_or(""));
                if let Some(sig) = event.get("signature").and_then(Value::as_str) {
                    signatures.push(json!(["tool_call", sig]));
                }
            }
            "usage" => {
                let update = event
                    .get("usage")
                    .and_then(Value::as_object)
                    .cloned()
                    .unwrap_or_default();
                usage = Some(merge_usage(usage, &update));
            }
            "message_end" => {
                finish = event
                    .get("finishReason")
                    .and_then(Value::as_str)
                    .map(str::to_string);
            }
            _ => {}
        }
    }

    let tool_calls: Vec<Value> = order
        .iter()
        .map(|index| {
            let (call_id, name, arguments) = &calls[index];
            let parsed = if arguments.is_empty() {
                json!({})
            } else {
                match serde_json::from_str::<Value>(arguments) {
                    Ok(value @ Value::Object(_)) => value,
                    _ => json!({}),
                }
            };
            json!({
                "index": index,
                "id": call_id,
                "name": name,
                "arguments": parsed,
            })
        })
        .collect();

    let usage_value = match usage {
        None => Value::Null,
        Some(mut usage) => {
            if usage.get("totalTokens").map(Value::is_null).unwrap_or(true) {
                let input = usage.get("inputTokens").and_then(Value::as_u64).unwrap_or(0);
                let output = usage.get("outputTokens").and_then(Value::as_u64).unwrap_or(0);
                usage.insert("totalTokens".into(), json!(input + output));
            }
            Value::Object(usage)
        }
    };

    json!({
        "id": id,
        "text": text,
        "thinking": thinking,
        "toolCalls": tool_calls,
        "signatures": signatures,
        "finishReason": finish,
        "usage": usage_value,
    })
}

fn normalized_stream(proto: NativeProtocol, frames: &[Value]) -> Value {
    let events = normalize_stream_events(proto, &frames_to_events(frames))
        .unwrap_or_else(|e| panic!("normalize_stream_events failed: {e}"));
    let serialized: Vec<Value> = events
        .iter()
        .map(|event| serde_json::to_value(event).expect("serialize LmpStreamEvent"))
        .collect();
    fold_stream(&serialized)
}

fn comparable_response(response: &LmpResponse) -> Value {
    json!({
        "id": response.id,
        "model": response.model,
        "content": serde_json::to_value(&response.content).expect("serialize content"),
        "finishReason": response.finish_reason,
        "usage": serde_json::to_value(&response.usage).expect("serialize usage"),
    })
}

#[test]
fn replay_translation_matches_independent_reference() {
    let mut checked = 0;
    for (corpus_id, entry) in corpora() {
        let protocol_name = entry["protocol"].as_str().unwrap();
        if !matches!(
            protocol_name,
            "anthropic_messages" | "openai_responses" | "google_gemini" | "google_vertex_ai"
        ) {
            continue; // the independent reference translates only these
        }
        let dir = replay_root().join("corpora").join(&corpus_id);
        let proto = protocol(protocol_name);
        for turn in turns(&entry) {
            let request_path = dir.join(turn["request"].as_str().unwrap());
            let lmp_path = companion(&request_path, ".lmp.json");
            if !lmp_path.is_file() {
                continue;
            }
            let lmp: LmpRequest = serde_json::from_value(read_json(&lmp_path))
                .unwrap_or_else(|e| panic!("{}: {e}", lmp_path.display()));
            let translated = translate_request(proto, &lmp)
                .unwrap_or_else(|e| panic!("{corpus_id}: translate_request failed: {e}"));
            let recorded = read_json(&request_path);
            let expected = canonical_request(protocol_name, &recorded);
            assert_subset(
                &expected,
                &canonical_request(protocol_name, &translated),
                &format!("{corpus_id} turn {} translation", turn["index"]),
            );
            checked += 1;
        }
    }
    assert!(checked > 0, "no translated turns were replayed");
}

#[test]
fn replay_normalization_matches_independent_reference() {
    let mut checked = 0;
    for (corpus_id, entry) in corpora() {
        let dir = replay_root().join("corpora").join(&corpus_id);
        let proto = protocol(entry["protocol"].as_str().unwrap());
        for turn in turns(&entry) {
            let request_path = dir.join(turn["request"].as_str().unwrap());
            let expected_path = companion(&request_path, ".expected.json");
            let expected = read_json(&expected_path);
            let response = read_json(&dir.join(turn["response"].as_str().unwrap()));
            let normalized = normalize_response(proto, &response)
                .unwrap_or_else(|e| panic!("{corpus_id}: normalize_response failed: {e}"));
            assert_subset(
                &expected["response"],
                &comparable_response(&normalized),
                &format!("{corpus_id} turn {} normalization", turn["index"]),
            );
            checked += 1;
        }
    }
    assert!(checked > 0, "no responses were replayed");
}

#[test]
fn replay_stream_matches_independent_reference() {
    let mut checked = 0;
    for (corpus_id, entry) in corpora() {
        if !entry["stream"].as_bool().unwrap_or(false) {
            continue;
        }
        let dir = replay_root().join("corpora").join(&corpus_id);
        let proto = protocol(entry["protocol"].as_str().unwrap());
        let expectations = read_json(&dir.join(entry["files"]["expectations"].as_str().unwrap()));
        for turn in turns(&entry) {
            let index = turn["index"].as_u64().unwrap();
            let frames = read_json(&dir.join(turn["streamFrames"].as_str().unwrap()));
            let folded = normalized_stream(proto, frames.as_array().unwrap());
            let expected = expectations["turns"]
                .as_array()
                .unwrap()
                .iter()
                .find(|item| item["index"].as_u64() == Some(index))
                .unwrap_or_else(|| panic!("{corpus_id}: no stream expectation for turn {index}"));
            assert_eq!(
                folded, expected["expectedStream"],
                "{corpus_id} turn {index}: reassembled stream disagrees"
            );
            checked += 1;
        }
    }
    assert!(checked > 0, "no streams were replayed");
}

/// A deterministic chunker so a failure can be bisected: chunk sizes come
/// from a fixed LCG seed, never from a wall-clock or OS random source.
fn seeded_chunks(blob: &[u8], seed: u64, max: usize) -> Vec<Vec<u8>> {
    let mut state = seed;
    let mut out = Vec::new();
    let mut offset = 0;
    while offset < blob.len() {
        state = state.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        let size = ((state >> 33) as usize % max).max(1);
        let end = (offset + size).min(blob.len());
        out.push(blob[offset..end].to_vec());
        offset = end;
    }
    out
}

#[test]
fn sse_parser_reassembles_utf8_split_across_chunks() {
    // Deliberately non-ASCII payload: chunk boundaries land inside multi-byte
    // characters, which is where byte-oriented parsers usually corrupt text.
    let data = "{\"type\":\"text_delta\",\"text\":\"本狐 — café — 日本語\"}";
    let mut blob = Vec::new();
    for line in ["event: message_start", "data: {\"type\":\"message_start\",\"id\":\"m1\"}", ""] {
        blob.extend_from_slice(line.as_bytes());
        blob.extend_from_slice(b"\n");
    }
    for line in ["event: content_block_delta", &format!("data: {data}"), ""] {
        blob.extend_from_slice(line.as_bytes());
        blob.extend_from_slice(b"\n");
    }

    let mut parser = SseParser::new();
    let mut events = Vec::new();
    for (index, chunk) in seeded_chunks(&blob, 0x5eed, 5).into_iter().enumerate() {
        events.extend(parser.push(&chunk));
        let _ = index;
    }
    events.extend(parser.finish());
    assert_eq!(events.len(), 2, "both SSE frames must survive arbitrary chunk boundaries");
    assert_eq!(events[0].data, "{\"type\":\"message_start\",\"id\":\"m1\"}");
    assert_eq!(events[1].data, data);
    assert!(events[1].data.contains("本狐 — café — 日本語"));
}

struct ReplayServer {
    child: Child,
    base: String,
    #[allow(dead_code)]
    protocol: String,
}

impl Drop for ReplayServer {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn spawn_server(corpus: &str, extra: &[&str]) -> ReplayServer {
    let script = replay_root().join("server").join("replay_server.py");
    let corpus_dir = replay_root().join("corpora").join(corpus);
    let mut command = Command::new("python3");
    command
        .arg(script)
        .arg("--corpus")
        .arg(corpus_dir)
        .arg("--port")
        .arg("0")
        .args(extra)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = command
        .spawn()
        .expect("spawn python3 conformance/replay/server/replay_server.py");
    let mut lines = BufReader::new(child.stdout.take().expect("server stdout")).lines();
    let base_line = lines.next().expect("server base line").expect("read base line");
    let protocol_line = lines
        .next()
        .expect("server protocol line")
        .expect("read protocol line");
    let base = base_line
        .strip_prefix("base=")
        .expect("server must print base=<url>")
        .to_string();
    assert!(protocol_line.starts_with("protocol="));
    ReplayServer {
        child,
        base,
        protocol: protocol_line.trim_start_matches("protocol=").to_string(),
    }
}

fn config(base: &str) -> NativeRequestConfig {
    let mut cfg = NativeRequestConfig::new(base, Some("replay-test-key".to_string()));
    cfg.allow_insecure_http = true;
    cfg.timeout = Duration::from_secs(30);
    cfg.stream_idle_timeout = Duration::from_secs(30);
    cfg
}

fn read_http_get(url: &str) -> String {
    let rest = url.trim_start_matches("http://");
    let (address, path) = match rest.split_once('/') {
        Some((authority, path)) => (authority.to_string(), format!("/{path}")),
        None => (rest.to_string(), "/".to_string()),
    };
    let mut stream = TcpStream::connect(&address).expect("connect to replay server");
    let request = format!("GET {path} HTTP/1.0\r\nHost: {address}\r\nConnection: close\r\n\r\n");
    stream.write_all(request.as_bytes()).expect("send GET");
    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).expect("read GET response");
    let text = String::from_utf8_lossy(&raw);
    let body = text.split_once("\r\n\r\n").expect("HTTP headers").1;
    body.to_string()
}

#[tokio::test]
async fn replay_server_non_stream_round_trip() {
    let server = spawn_server("openai-opencode-session", &[]);
    let entry = corpora()
        .into_iter()
        .find(|(id, _)| id == "openai-opencode-session")
        .expect("corpus")
        .1;
    let dir = replay_root().join("corpora").join("openai-opencode-session");
    let client = NativeClient::new();
    let cfg = config(&server.base);

    // Drive the whole multi-turn session: the server matches each request
    // against the recorded provider request for that turn, so a translation or
    // marshalling drift anywhere in the history shows up as a mismatch.
    for turn in turns(&entry) {
        let request = read_json(&dir.join(turn["request"].as_str().unwrap()));
        let recorded = read_json(&dir.join(turn["response"].as_str().unwrap()));
        let response = client
            .request_json(NativeProtocol::OpenaiResponses, &cfg, None, &request)
            .await
            .expect("replay request");
        assert_eq!(response.status, 200);
        assert_eq!(
            response.body, recorded,
            "turn {}: NativeClient must return the recorded wire payload",
            turn["index"]
        );
    }

    let state: Value = serde_json::from_str(&read_http_get(&format!("{}/__replay__/state", server.base)))
        .expect("state JSON");
    assert_eq!(state["served"], json!(turns(&entry).len()));
    // The server records one entry per served turn; every entry's problems
    // list must be empty for the requests the SDK sent to count as matches.
    let mismatches = state["mismatches"].as_array().expect("mismatches array");
    assert_eq!(mismatches.len(), turns(&entry).len());
    for entry in mismatches {
        assert_eq!(
            entry["problems"],
            json!([]),
            "the request the SDK sent must match the recorded provider request"
        );
    }
}

#[tokio::test]
async fn replay_server_stream_round_trip_with_chunking() {
    let server = spawn_server(
        "openai-opencode-session-stream",
        &["--force-stream", "--chunk", "7", "--delay-ms", "1"],
    );
    let entry = corpora()
        .into_iter()
        .find(|(id, _)| id == "openai-opencode-session-stream")
        .expect("corpus")
        .1;
    let dir = replay_root()
        .join("corpora")
        .join("openai-opencode-session-stream");
    let turn = &turns(&entry)[0];
    let request = read_json(&dir.join(turn["request"].as_str().unwrap()));
    let expectations = read_json(&dir.join(entry["files"]["expectations"].as_str().unwrap()));
    let index = turn["index"].as_u64().unwrap();
    let expected = expectations["turns"]
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["index"].as_u64() == Some(index))
        .unwrap()["expectedStream"]
        .clone();

    let events = NativeClient::new()
        .request_stream(
            NativeProtocol::OpenaiResponses,
            &config(&server.base),
            None,
            &request,
        )
        .await
        .expect("chunked replay stream");
    assert!(!events.is_empty(), "stream must deliver frames");
    let normalized = normalize_stream_events(NativeProtocol::OpenaiResponses, &events)
        .expect("normalize the chunked replay stream");
    let serialized: Vec<Value> = normalized
        .iter()
        .map(|event| serde_json::to_value(event).expect("serialize LmpStreamEvent"))
        .collect();
    let folded = fold_stream(&serialized);
    assert_eq!(folded, expected, "chunked SSE must reassemble to the recorded message");
}

#[tokio::test]
async fn replay_server_disconnect_is_reported() {
    let server = spawn_server(
        "openai-opencode-session-stream",
        &["--force-stream", "--chunk", "50", "--disconnect-after", "2"],
    );
    let dir = replay_root()
        .join("corpora")
        .join("openai-opencode-session-stream");
    let request = read_json(&dir.join("turns/0001.request.json"));
    let result = NativeClient::new()
        .request_stream(
            NativeProtocol::OpenaiResponses,
            &config(&server.base),
            None,
            &request,
        )
        .await;
    assert!(
        result.is_err(),
        "a dropped upstream body must surface as an error, got {:?}",
        result.map(|events| events.len())
    );
}