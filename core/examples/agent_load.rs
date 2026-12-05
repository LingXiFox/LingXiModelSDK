//! Agent-shaped load driver: throughput, latency percentiles and resource use.
//!
//! Each worker runs the shape of a real agent turn — a completion, an
//! incremental stream that is read to its first event, then a second stream
//! that is cancelled mid-flight — and records how long the SDK took for each.
//! A raw HTTP baseline against the same upstream and payload is measured
//! alongside, so the reported SDK overhead is a difference rather than an
//! assumption.
//!
//! Environment:
//!   LINGXI_LOAD_URL         loopback upstream from conformance/load/load_server.py
//!   LINGXI_LOAD_CONCURRENCY workers (default 8)
//!   LINGXI_LOAD_SECONDS     wall time per run (default 20)
//!
//! Credentials are synthetic and the upstream is loopback-only.

use std::collections::HashMap;
use std::env;
use std::process::ExitCode;
use std::sync::Arc;
use std::time::{Duration, Instant};

use lingxi_core::lmp::{ContentBlock, LmpMessage, LmpRequest, LmpStreamEvent, Role, UnifiedClient};
use lingxi_core::NativeProtocol;
use serde_json::json;
use tokio::sync::Mutex;

fn setting(name: &str) -> Option<String> {
    env::var(name).ok().filter(|value| !value.trim().is_empty())
}

fn resident_kib() -> Option<u64> {
    if let Ok(contents) = std::fs::read_to_string("/proc/self/statm") {
        let pages: u64 = contents.split_whitespace().nth(1)?.parse().ok()?;
        return Some(pages * 4);
    }
    let output = std::process::Command::new("ps")
        .args(["-o", "rss=", "-p", &std::process::id().to_string()])
        .output()
        .ok()?;
    String::from_utf8_lossy(&output.stdout).trim().parse().ok()
}

fn open_fds() -> Option<usize> {
    Some(std::fs::read_dir("/dev/fd").ok()?.count())
}

fn request() -> LmpRequest {
    LmpRequest {
        model: "load".into(),
        messages: vec![LmpMessage {
            role: Role::User,
            content: vec![ContentBlock::Text {
                text: "Reply with the word pong.".into(),
                signature: None,
            }],
        }],
        max_tokens: Some(64),
        temperature: None,
        tools: vec![],
        tool_choice: None,
        thinking: None,
        response_format: None,
        timeout_ms: Some(15_000),
        provider_extensions: HashMap::new().into_iter().collect(),
    }
}

#[derive(Default)]
struct Metrics {
    completions: Vec<u64>,
    first_event: Vec<u64>,
    cancels: Vec<u64>,
    baseline: Vec<u64>,
    upstream_service: Vec<u64>,
    failures: u64,
    requests: u64,
}

fn percentile(sorted: &[u64], p: f64) -> u64 {
    if sorted.is_empty() {
        return 0;
    }
    let index = ((sorted.len() as f64 - 1.0) * p).round() as usize;
    sorted[index.min(sorted.len() - 1)]
}

fn summarize(values: &mut Vec<u64>) -> serde_json::Value {
    values.sort_unstable();
    json!({
        "count": values.len(),
        "p50_us": percentile(values, 0.50),
        "p95_us": percentile(values, 0.95),
        "p99_us": percentile(values, 0.99),
        "max_us": values.last().copied().unwrap_or(0),
    })
}

#[tokio::main]
async fn main() -> ExitCode {
    let Some(url) = setting("LINGXI_LOAD_URL") else {
        eprintln!("LINGXI_LOAD_URL is required (run conformance/load/load_server.py first)");
        return ExitCode::FAILURE;
    };
    let concurrency: usize = setting("LINGXI_LOAD_CONCURRENCY")
        .and_then(|value| value.parse().ok())
        .unwrap_or(8);
    let seconds: u64 = setting("LINGXI_LOAD_SECONDS")
        .and_then(|value| value.parse().ok())
        .unwrap_or(20);

    let client = Arc::new(UnifiedClient::new());
    let http = reqwest::Client::builder()
        .pool_max_idle_per_host(concurrency)
        .build()
        .expect("reqwest client");
    let metrics = Arc::new(Mutex::new(Metrics::default()));
    let deadline = Instant::now() + Duration::from_secs(seconds);
    let started = Instant::now();
    let rss_start = resident_kib();
    let fds_start = open_fds();

    let mut handles = Vec::new();
    for _ in 0..concurrency {
        let client = Arc::clone(&client);
        let http = http.clone();
        let url = url.clone();
        let metrics = Arc::clone(&metrics);
        handles.push(tokio::spawn(async move {
            while Instant::now() < deadline {
                let mut guard = metrics.lock().await;
                guard.requests += 1;
                drop(guard);

                // 1. completion through the SDK
                let at = Instant::now();
                match client
                    .complete(
                        NativeProtocol::OpenaiChatCompletions,
                        &url,
                        Some("load-key".to_owned()),
                        &request(),
                    )
                    .await
                {
                    Ok(response) if !response.text().is_empty() => {
                        let mut guard = metrics.lock().await;
                        guard.completions.push(at.elapsed().as_micros() as u64);
                    }
                    Ok(_) => {
                        let mut guard = metrics.lock().await;
                        guard.failures += 1;
                    }
                    Err(error) => {
                        eprintln!("completion failed: {error}");
                        let mut guard = metrics.lock().await;
                        guard.failures += 1;
                    }
                }

                // 2. incremental stream, timed to its first event
                let at = Instant::now();
                match client
                    .open_stream(
                        NativeProtocol::OpenaiChatCompletions,
                        &url,
                        Some("load-key".to_owned()),
                        &request(),
                    )
                    .await
                {
                    Ok(mut stream) => match stream.next_event().await {
                        Ok(Some(LmpStreamEvent::TextDelta { .. })) => {
                            let mut guard = metrics.lock().await;
                            guard.first_event.push(at.elapsed().as_micros() as u64);
                        }
                        Ok(_) => {
                            let mut guard = metrics.lock().await;
                            guard.failures += 1;
                        }
                        Err(error) => {
                            eprintln!("stream failed: {error}");
                            let mut guard = metrics.lock().await;
                            guard.failures += 1;
                        }
                    },
                    Err(error) => {
                        eprintln!("stream open failed: {error}");
                        let mut guard = metrics.lock().await;
                        guard.failures += 1;
                    }
                }

                // 3. mid-stream cancellation, timed to the cancel returning
                let at = Instant::now();
                if let Ok(mut stream) = client
                    .open_stream(
                        NativeProtocol::OpenaiChatCompletions,
                        &url,
                        Some("load-key".to_owned()),
                        &request(),
                    )
                    .await
                {
                    let _ = stream.next_event().await;
                    stream.cancel();
                    let mut guard = metrics.lock().await;
                    guard.cancels.push(at.elapsed().as_micros() as u64);
                }

                // 4. raw HTTP baseline for the same payload, to separate SDK
                //    work from transport and upstream service time
                let at = Instant::now();
                let response = http
                    .post(format!("{url}/v1/chat/completions"))
                    .header("Content-Type", "application/json")
                    .body(
                        json!({
                            "model": "load",
                            "messages": [{"role": "user", "content": "Reply with the word pong."}],
                            "max_tokens": 64
                        })
                        .to_string(),
                    )
                    .send()
                    .await;
                match response {
                    Ok(response) => {
                        let service = response
                            .headers()
                            .get("x-upstream-service-us")
                            .and_then(|value| value.to_str().ok())
                            .and_then(|value| value.parse::<u64>().ok())
                            .unwrap_or(0);
                        let _ = response.bytes().await;
                        let mut guard = metrics.lock().await;
                        guard.baseline.push(at.elapsed().as_micros() as u64);
                        guard.upstream_service.push(service);
                    }
                    Err(error) => {
                        eprintln!("baseline failed: {error}");
                        let mut guard = metrics.lock().await;
                        guard.failures += 1;
                    }
                }
            }
        }));
    }
    for handle in handles {
        let _ = handle.await;
    }

    let elapsed = started.elapsed();
    let mut guard = metrics.lock().await;
    let rss_end = resident_kib();
    let fds_end = open_fds();
    let report = json!({
        "concurrency": concurrency,
        "seconds": elapsed.as_secs_f64(),
        "rounds": guard.requests,
        "requestsPerSecond": (guard.requests as f64 * 4.0) / elapsed.as_secs_f64(),
        "failures": guard.failures,
        "sdkCompletion": summarize(&mut guard.completions),
        "sdkFirstEvent": summarize(&mut guard.first_event),
        "sdkCancel": summarize(&mut guard.cancels),
        "rawHttpBaseline": summarize(&mut guard.baseline),
        "upstreamService": summarize(&mut guard.upstream_service),
        "rssKiB": {"start": rss_start, "end": rss_end},
        "openFds": {"start": fds_start, "end": fds_end},
    });
    println!("{}", serde_json::to_string_pretty(&report).expect("json"));
    if guard.failures > 0 {
        return ExitCode::FAILURE;
    }
    ExitCode::SUCCESS
}