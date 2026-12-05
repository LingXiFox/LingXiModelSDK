//! Distribution consumer for the Rust crates.
//!
//! Depends on the published crates by path and drives them through their public
//! API only.

use std::collections::HashMap;

use lingxi_core::lmp::{ContentBlock, LmpMessage, LmpRequest, LmpStreamEvent, Role, UnifiedClient};
use lingxi_core::{NativeClient, NativeProtocol, NativeRequestConfig};
use lingxi_model_sdk::decode_catalog;

fn request() -> LmpRequest {
    LmpRequest {
        model: "claude-opus-5-5".into(),
        messages: vec![LmpMessage {
            role: Role::User,
            content: vec![ContentBlock::Text {
                text: "hello".into(),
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

#[tokio::main]
async fn main() {
    let upstream = std::env::var("LINGXI_CONSUMER_UPSTREAM").unwrap_or_default();
    let catalog_path = std::env::var("LINGXI_CONSUMER_CATALOG").unwrap_or_default();
    let registry_path = std::env::var("LINGXI_CONSUMER_REGISTRY").unwrap_or_default();
    let mut failures = 0;
    let mut check = |name: &str, ok: bool, detail: String| {
        if ok {
            println!("PASS {name}");
        } else {
            failures += 1;
            println!("FAIL {name}: {detail}");
        }
    };

    match std::fs::read(&catalog_path)
        .map_err(|e| e.to_string())
        .and_then(|bytes| decode_catalog(&bytes).map_err(|e| e.to_string()))
    {
        Ok(catalog) => {
            let found = catalog.model("prov10/gpt-5").is_some();
            check(
                "catalog",
                catalog.total_models() == 5 && found,
                format!("models={} found={found}", catalog.total_models()),
            );
        }
        Err(error) => check("catalog", false, error),
    }

    match std::fs::read(&registry_path)
        .map_err(|e| e.to_string())
        .and_then(|bytes| {
            lingxi_core::ProviderRegistry::from_json(&bytes).map_err(|e| e.to_string())
        }) {
        Ok(registry) => {
            let resolved = registry.resolve_endpoint(
                "anthropic",
                NativeProtocol::AnthropicMessages,
                None,
                None,
                false,
            );
            check(
                "registry",
                resolved.is_ok(),
                format!("providers={} err={resolved:?}", registry.len()),
            );
        }
        Err(error) => check("registry", false, error),
    }

    let mut cfg = NativeRequestConfig::new(upstream.clone(), Some("consumer-key".into()));
    cfg.allow_insecure_http = true;
    let native = NativeClient::new();

    match native
        .anthropic_messages(
            &cfg,
            &serde_json::json!({
                "model": "claude-opus-5-5",
                "messages": [{"role": "user", "content": "hello"}],
                "max_tokens": 64
            }),
        )
        .await
    {
        Ok(response) => check(
            "native",
            response.status == 200 && response.body["content"].as_array().is_some_and(|c| !c.is_empty()),
            format!("status={} body={}", response.status, response.body),
        ),
        Err(error) => check("native", false, error.to_string()),
    }

    let unified = UnifiedClient::new();
    let unified_response = match unified
        .complete(
            NativeProtocol::AnthropicMessages,
            &upstream,
            Some("consumer-key".into()),
            &request(),
        )
        .await
    {
        Ok(response) => {
            check("unified", !response.content.is_empty(), format!("content={:?}", response.content));
            Some(response)
        }
        Err(error) => {
            check("unified", false, error.to_string());
            None
        }
    };

    match unified
        .stream(
            NativeProtocol::AnthropicMessages,
            &upstream,
            Some("consumer-key".into()),
            &request(),
        )
        .await
    {
        Ok(events) => {
            let last = events.last().map(|event| match event {
                LmpStreamEvent::MessageEnd { .. } => "message_end",
                LmpStreamEvent::Error { .. } => "error",
                _ => "other",
            });
            check(
                "stream",
                events.len() > 1 && last == Some("message_end"),
                format!("events={} last={last:?}", events.len()),
            );
        }
        Err(error) => check("stream", false, error.to_string()),
    }

    match unified_response {
        Some(response) => {
            let call = response.content.iter().find_map(|block| match block {
                ContentBlock::ToolCall { id, name, arguments, .. } => {
                    Some((id.clone(), name.clone(), arguments.clone()))
                }
                _ => None,
            });
            check(
                "tool_call",
                call.as_ref().is_some_and(|(id, name, args)| !id.is_empty() && !name.is_empty() && !args.is_null()),
                format!("call={call:?}"),
            );
        }
        None => check("tool_call", false, "no unified response".into()),
    }

    let mut refused = NativeRequestConfig::new("http://127.0.0.1:1".to_string(), Some("k".into()));
    refused.allow_insecure_http = true;
    match native
        .anthropic_messages(&refused, &serde_json::json!({"model": "m", "messages": []}))
        .await
    {
        Ok(_) => check("error", false, "a refused connection produced no error".into()),
        Err(_) => check("error", true, String::new()),
    }

    match unified
        .open_stream(
            NativeProtocol::AnthropicMessages,
            &upstream,
            Some("consumer-key".into()),
            &request(),
        )
        .await
    {
        Ok(mut stream) => {
            let seen = stream.next_event().await.is_ok();
            stream.cancel();
            check("cancel", seen, "no event before cancel".into());
        }
        Err(error) => check("cancel", false, error.to_string()),
    }

    if failures > 0 {
        eprintln!("consumer FAILED: {failures} checks");
        std::process::exit(1);
    }
    println!("consumer passed: 8 checks");
}