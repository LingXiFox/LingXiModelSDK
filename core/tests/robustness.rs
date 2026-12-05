//! Runtime robustness: handle misuse, cancel/close races, backpressure and
//! arbitrary byte fragmentation on every framing the SDKs must parse.

use std::ffi::{c_void, CStr, CString};
use std::io::{Read, Write};
use std::net::TcpListener;
use std::os::raw::c_char as RawChar;
use std::thread;
use std::time::{Duration, Instant};

use lingxi_core::{NativeClient, NativeProtocol, NativeRequestConfig};
use serde_json::{json, Value};

extern "C" {
    fn lingxi_stream_open(request_json: *const RawChar) -> *mut c_void;
    fn lingxi_stream_next(handle: *mut c_void, timeout_ms: u64) -> *mut RawChar;
    fn lingxi_stream_cancel(handle: *mut c_void);
    fn lingxi_stream_close(handle: *mut c_void);
    fn lingxi_string_free(ptr: *mut RawChar);
}

fn take(ptr: *mut RawChar) -> Value {
    assert!(!ptr.is_null(), "the ABI returned NULL instead of an envelope");
    let text = unsafe { CStr::from_ptr(ptr) }.to_str().unwrap().to_string();
    unsafe { lingxi_string_free(ptr) };
    serde_json::from_str(&text).expect("envelope is JSON")
}

fn c_string(value: Value) -> CString {
    CString::new(value.to_string()).unwrap()
}

/// Deterministic chunk sizes so a fragmentation failure can be bisected.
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

/// Serves one raw body in seeded chunks, with an optional pause between them.
fn serve_chunks(body: Vec<u8>, content_type: &'static str, chunk_max: usize, pause: Duration) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    thread::spawn(move || {
        for incoming in listener.incoming() {
            let Ok(mut socket) = incoming else { break };
            let mut scratch = [0u8; 8192];
            let _ = socket.read(&mut scratch);
            let head = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\nTransfer-Encoding: chunked\r\n\r\n"
            );
            if socket.write_all(head.as_bytes()).is_err() {
                break;
            }
            for chunk in seeded_chunks(&body, 0x5eed, chunk_max) {
                let framed = format!("{:x}\r\n", chunk.len());
                if socket.write_all(framed.as_bytes()).is_err() {
                    break;
                }
                if socket.write_all(&chunk).is_err() {
                    break;
                }
                if socket.write_all(b"\r\n").is_err() {
                    break;
                }
                let _ = socket.flush();
                if !pause.is_zero() {
                    thread::sleep(pause);
                }
            }
            let _ = socket.write_all(b"0\r\n\r\n");
            let _ = socket.flush();
        }
    });
    format!("http://{addr}")
}

fn cfg(base_url: &str) -> NativeRequestConfig {
    let mut config = NativeRequestConfig::new(base_url.to_string(), Some("test-key".into()));
    config.allow_insecure_http = true;
    config.timeout = Duration::from_secs(10);
    config.stream_idle_timeout = Duration::from_secs(10);
    config
}

fn crc32(bytes: &[u8]) -> u32 {
    let mut crc = !0u32;
    for byte in bytes {
        crc ^= u32::from(*byte);
        for _ in 0..8 {
            crc = (crc >> 1) ^ (0xedb8_8320 & 0u32.wrapping_sub(crc & 1));
        }
    }
    !crc
}

/// One Amazon Event Stream frame, built the way the wire format requires.
///
/// The payload is the event's *inner* body. The AWS wire does not repeat the
/// event name inside the frame: a real `:event-type: metadata` frame carries
/// `{"metrics":{...}}`, and the SDKs build `{"metadata": {...}}` from the
/// header. Our decoder therefore wraps by header, and `conformance/native/
/// aws_bedrock_stream.eventstream` follows the same shape.
fn eventstream_frame(event: &str, payload: &Value) -> Vec<u8> {
    fn header(name: &str, value: &str) -> Vec<u8> {
        let name_bytes = name.as_bytes();
        let value_bytes = value.as_bytes();
        let mut out = vec![name_bytes.len() as u8];
        out.extend_from_slice(name_bytes);
        out.push(7);
        out.extend_from_slice(&(value_bytes.len() as u16).to_be_bytes());
        out.extend_from_slice(value_bytes);
        out
    }
    let body = serde_json::to_vec(payload).unwrap();
    let mut headers = header(":event-type", event);
    headers.extend(header(":content-type", "application/json"));
    headers.extend(header(":message-type", "event"));
    let total = 12 + headers.len() + body.len() + 4;
    let mut prelude = Vec::new();
    prelude.extend_from_slice(&(total as u32).to_be_bytes());
    prelude.extend_from_slice(&(headers.len() as u32).to_be_bytes());
    let prelude_crc = crc32(&prelude);
    let mut frame = prelude;
    frame.extend_from_slice(&prelude_crc.to_be_bytes());
    frame.extend_from_slice(&headers);
    frame.extend_from_slice(&body);
    let message_crc = crc32(&frame);
    frame.extend_from_slice(&message_crc.to_be_bytes());
    frame
}

#[test]
fn forged_and_stale_handles_are_rejected_without_dereferencing() {
    // A handle is an opaque monotonic id, never a real allocation, so a forged
    // value must be refused rather than dereferenced.
    for forged in [0x1 as usize, 0xdead_beef_usize, usize::MAX] {
        let handle = forged as *mut c_void;
        let envelope = take(unsafe { lingxi_stream_next(handle, 10) });
        assert_eq!(envelope["ok"], json!(false), "forged handle {forged:#x} was accepted");
        unsafe {
            lingxi_stream_cancel(handle);
            lingxi_stream_close(handle);
            lingxi_stream_close(handle);
        }
    }
    let null = std::ptr::null_mut::<c_void>();
    let envelope = take(unsafe { lingxi_stream_next(null, 10) });
    assert_eq!(envelope["ok"], json!(false));
}

#[test]
fn close_while_a_read_is_blocked_is_safe() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    thread::spawn(move || {
        if let Ok((mut socket, _)) = listener.accept() {
            let mut scratch = [0u8; 8192];
            let _ = socket.read(&mut scratch);
            let head = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n";
            let _ = socket.write_all(head.as_bytes());
            // Never send a frame: the reader stays blocked until close.
            thread::sleep(Duration::from_secs(5));
        }
    });
    let url = format!("http://{addr}");
    let request = c_string(json!({
        "protocol": "openai_chat_completions",
        "baseUrl": url,
        "apiKey": "test-key",
        "payload": {"model": "m", "messages": [{"role": "user", "content": "hi"}]},
        "idleTimeoutMs": 30000,
    }));
    let handle = unsafe { lingxi_stream_open(request.as_ptr()) };
    assert!(!handle.is_null());
    let token = handle as usize;
    let reader = thread::spawn(move || {
        let started = Instant::now();
        let envelope = take(unsafe { lingxi_stream_next(token as *mut c_void, 0) });
        (envelope, started.elapsed())
    });
    thread::sleep(Duration::from_millis(120));
    unsafe { lingxi_stream_close(handle) };
    let (envelope, elapsed) = reader.join().expect("reader thread panicked");
    assert_eq!(envelope["ok"], json!(false), "a closed handle must not deliver events");
    assert!(
        elapsed < Duration::from_secs(3),
        "close did not release the blocked reader: {elapsed:?}"
    );
    // Closing twice after a concurrent read must stay safe.
    unsafe {
        lingxi_stream_close(handle);
        lingxi_stream_cancel(handle);
    }
}

#[tokio::test]
async fn a_slow_consumer_still_receives_every_event_in_order() {
    let mut body = String::new();
    for index in 0..40 {
        body.push_str(&format!(
            "data: {}\n\n",
            json!({"id": "c1", "choices": [{"delta": {"content": format!("piece-{index} ")}}]})
        ));
    }
    body.push_str("data: [DONE]\n\n");
    // The upstream writes faster than the consumer reads; nothing may be lost
    // and the order must survive.
    let url = serve_chunks(body.into_bytes(), "text/event-stream", 64, Duration::ZERO);
    let mut handle = NativeClient::new()
        .open_stream_events(
            NativeProtocol::OpenaiChatCompletions,
            &cfg(&url),
            None,
            &json!({"model": "m", "messages": [{"role": "user", "content": "hi"}]}),
        )
        .await
        .expect("open stream");
    let mut text = String::new();
    let mut events = 0;
    while let Some(event) = handle.next_event().await.expect("event") {
        events += 1;
        // The trailing "[DONE]" sentinel is a control marker, not JSON.
        let Ok(value) = serde_json::from_str::<Value>(&event.data) else {
            continue;
        };
        if let Some(content) = value["choices"][0]["delta"]["content"].as_str() {
            text.push_str(content);
            // A slow consumer: pause between reads.
            tokio::time::sleep(Duration::from_millis(1)).await;
        }
    }
    assert_eq!(events, 41, "every frame must arrive");
    let expected: String = (0..40).map(|index| format!("piece-{index} ")).collect();
    assert_eq!(text, expected, "a slow consumer must not lose or reorder frames");
}

#[tokio::test]
async fn ndjson_survives_arbitrary_fragmentation() {
    let mut body = String::new();
    for index in 0..12 {
        body.push_str(&format!(
            "{}\n",
            json!({"model": "m", "message": {"role": "assistant", "content": format!("nd-{index} ")}, "done": false})
        ));
    }
    body.push_str(&format!(
        "{}\n",
        json!({"model": "m", "message": {"role": "assistant", "content": ""}, "done": true,
               "done_reason": "stop", "prompt_eval_count": 7, "eval_count": 12})
    ));
    // 1-byte chunks split every JSON token and every multi-byte boundary.
    let url = serve_chunks(body.into_bytes(), "application/x-ndjson", 3, Duration::ZERO);
    let events = NativeClient::new()
        .request_stream(
            NativeProtocol::Ollama,
            &cfg(&url),
            None,
            &json!({"model": "m", "messages": [{"role": "user", "content": "hi"}]}),
        )
        .await
        .expect("ndjson stream");
    assert_eq!(events.len(), 13, "every NDJSON line must survive fragmentation");
    let joined: String = events
        .iter()
        .filter_map(|event| serde_json::from_str::<Value>(&event.data).ok())
        .filter_map(|value| value["message"]["content"].as_str().map(str::to_string))
        .collect();
    let expected: String = (0..12).map(|index| format!("nd-{index} ")).collect();
    assert_eq!(joined, expected);
}

#[tokio::test]
async fn amazon_event_stream_survives_arbitrary_fragmentation() {
    let mut body = Vec::new();
    body.extend(eventstream_frame("messageStart", &json!({"role": "assistant"})));
    for index in 0..10 {
        body.extend(eventstream_frame(
            "contentBlockDelta",
            &json!({"contentBlockIndex": 0, "delta": {"text": format!("es-{index} ")}}),
        ));
    }
    body.extend(eventstream_frame("messageStop", &json!({"stopReason": "end_turn"})));
    // 5-byte chunks cut the binary prelude, headers and CRCs apart.
    let url = serve_chunks(body, "application/vnd.amazon.eventstream", 5, Duration::ZERO);
    let events = NativeClient::new()
        .request_stream(
            NativeProtocol::AwsBedrock,
            &cfg(&url),
            Some("model"),
            &json!({"messages": [{"role": "user", "content": [{"text": "hi"}]}]}),
        )
        .await
        .expect("event stream");
    assert_eq!(events.len(), 12, "every binary frame must survive fragmentation");
    let text: String = events
        .iter()
        .filter_map(|event| serde_json::from_str::<Value>(&event.data).ok())
        .filter_map(|value| {
            value["contentBlockDelta"]["delta"]["text"]
                .as_str()
                .map(str::to_string)
        })
        .collect();
    let expected: String = (0..10).map(|index| format!("es-{index} ")).collect();
    assert_eq!(text, expected);
}