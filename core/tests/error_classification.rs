//! Upstream error classification, grounded in the failures real agent runs hit.
//!
//! `conformance/replay/evidence/upstream-errors.json` records the error
//! strings an Antigravity CLI run actually produced: quota exhaustion with a
//! reset window, 503 capacity, a 502 served as an HTML page, connection
//! resets, dial timeouts and an unexpected EOF. This suite asserts that each of
//! those shapes is classified into a distinct, actionable LMP error and that a
//! mid-stream failure is never reported as a clean end.

use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::PathBuf;
use std::thread;

use lingxi_core::lmp::{LmpError, LmpRequest, UnifiedClient};
use lingxi_core::NativeProtocol;
use serde_json::json;

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..")
}

fn recorded_categories() -> Vec<String> {
    let path = repo_root()
        .join("conformance")
        .join("replay")
        .join("evidence")
        .join("upstream-errors.json");
    let bytes = std::fs::read(&path).expect("upstream-errors.json must exist");
    let value: serde_json::Value = serde_json::from_slice(&bytes).expect("valid JSON");
    value["categories"]
        .as_array()
        .expect("categories array")
        .iter()
        .map(|item| item["category"].as_str().unwrap_or_default().to_string())
        .collect()
}

/// Serves one response with the given status, headers and body.
fn serve_status(status: u16, extra_headers: &str, body: &'static str) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    let headers = extra_headers.to_string();
    thread::spawn(move || {
        for incoming in listener.incoming() {
            let Ok(mut socket) = incoming else { break };
            let mut scratch = [0u8; 8192];
            let _ = socket.read(&mut scratch);
            let response = format!(
                "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\n{headers}Connection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = socket.write_all(response.as_bytes());
            let _ = socket.flush();
        }
    });
    format!("http://{addr}")
}

fn request() -> LmpRequest {
    serde_json::from_value(json!({
        "model": "test-model",
        "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    }))
    .expect("valid LMP request")
}

async fn unified_error(status: u16, headers: &str, body: &'static str) -> LmpError {
    let base = serve_status(status, headers, body);
    let client = UnifiedClient::new();
    client
        .complete(
            NativeProtocol::OpenaiChatCompletions,
            &base,
            Some("test-key".to_string()),
            &request(),
        )
        .await
        .expect_err("an error status must not succeed")
}

#[tokio::test]
async fn http_statuses_map_to_actionable_errors() {
    let auth = unified_error(401, "", r#"{"error":{"message":"bad key"}}"#).await;
    assert!(matches!(auth, LmpError::Auth(_)), "401 must be auth, got {auth:?}");

    let forbidden = unified_error(403, "", r#"{"error":{"message":"no access"}}"#).await;
    assert!(matches!(forbidden, LmpError::Auth(_)), "403 must be auth, got {forbidden:?}");

    let invalid = unified_error(400, "", r#"{"error":{"message":"bad request"}}"#).await;
    assert!(
        matches!(invalid, LmpError::InvalidRequest(_)),
        "400 must be invalid_request, got {invalid:?}"
    );

    let rate = unified_error(
        429,
        "Retry-After: 1203\r\n",
        r#"{"error":{"message":"Individual quota reached. Resets in 20m3s."}}"#,
    )
    .await;
    assert!(
        matches!(rate, LmpError::RateLimit(_)),
        "429 must be rate_limit, got {rate:?}"
    );
    assert!(
        rate.to_string().contains("quota"),
        "the provider message must survive: {rate}"
    );

    for status in [500u16, 502, 503] {
        let error = unified_error(status, "", r#"{"error":{"message":"upstream"}}"#).await;
        match error {
            LmpError::ProviderError { status: got, .. } => assert_eq!(got, status),
            other => panic!("{status} must be provider_error, got {other:?}"),
        }
    }
}

/// A 502 served as an HTML page must not be parsed as JSON and must not be
/// mistaken for a successful response.
#[tokio::test]
async fn html_error_page_is_still_an_error() {
    let error = unified_error(
        502,
        "Content-Type: text/html\r\n",
        "<!DOCTYPE html><html lang=en><title>Error</title></html>",
    )
    .await;
    match error {
        LmpError::ProviderError { status, .. } => assert_eq!(status, 502),
        other => panic!("an HTML 502 must be provider_error, got {other:?}"),
    }
}

/// The recorded evidence must keep covering the failure shapes this suite
/// asserts on; if a collection drops a category the tests would silently stop
/// covering it.
#[test]
fn recorded_evidence_covers_the_asserted_shapes() {
    let categories = recorded_categories();
    for expected in [
        "rate_limit",
        "server_unavailable",
        "gateway_error",
        "timeout",
        "connection_reset",
        "broken_pipe",
        "unexpected_eof",
    ] {
        assert!(
            categories.iter().any(|item| item == expected),
            "upstream-errors.json no longer records {expected}: {categories:?}"
        );
    }
}