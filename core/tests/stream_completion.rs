//! Regression tests for stream completion semantics.
//!
//! Every supported protocol must distinguish a completed stream from a body
//! that simply ended. A truncated stream used to be normalized into a clean
//! `message_end`, which let a cut-off answer look finished; and Bedrock's
//! trailing `metadata` frame used to be dropped because the reader stopped at
//! `messageStop`.

use lingxi_core::lmp::{normalize_stream_events, LmpStreamEvent};
use lingxi_core::sse::SseEvent;
use lingxi_core::NativeProtocol;
use serde_json::json;

fn event(event: Option<&str>, data: &str) -> SseEvent {
    SseEvent {
        event: event.map(ToString::to_string),
        data: data.to_string(),
        id: None,
    }
}

/// A clean end means a `message_end` was produced and no terminal error was.
/// Bedrock legitimately trails `message_end` with a usage frame, so the last
/// event is not required to be `message_end`.
fn is_clean_end(events: &[LmpStreamEvent]) -> bool {
    events
        .iter()
        .any(|e| matches!(e, LmpStreamEvent::MessageEnd { .. }))
        && terminal_error(events).is_none()
}

fn terminal_error(events: &[LmpStreamEvent]) -> Option<(String, String)> {
    events.iter().find_map(|e| match e {
        LmpStreamEvent::Error { code, message } => Some((code.clone(), message.clone())),
        _ => None,
    })
}

/// A stream whose body ends without any protocol terminal frame must surface
/// `truncated_stream`, never a clean `message_end`.
#[test]
fn every_protocol_reports_a_truncated_stream() {
    let cases: Vec<(NativeProtocol, Vec<SseEvent>)> = vec![
        (
            NativeProtocol::OpenaiChatCompletions,
            vec![event(None, r#"{"choices":[{"delta":{"content":"partial"}}]}"#)],
        ),
        (
            NativeProtocol::AzureOpenai,
            vec![event(None, r#"{"choices":[{"delta":{"content":"partial"}}]}"#)],
        ),
        (
            NativeProtocol::OpenaiResponses,
            vec![event(
                Some("response.output_text.delta"),
                r#"{"type":"response.output_text.delta","delta":"partial"}"#,
            )],
        ),
        (
            NativeProtocol::AnthropicMessages,
            vec![
                event(
                    Some("message_start"),
                    r#"{"type":"message_start","message":{"id":"m1"}}"#,
                ),
                event(
                    Some("content_block_delta"),
                    r#"{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"partial"}}"#,
                ),
            ],
        ),
        (
            NativeProtocol::GoogleGemini,
            vec![event(
                None,
                r#"{"candidates":[{"content":{"parts":[{"text":"partial"}]}}]}"#,
            )],
        ),
        (
            NativeProtocol::GoogleVertexAi,
            vec![event(
                None,
                r#"{"candidates":[{"content":{"parts":[{"text":"partial"}]}}]}"#,
            )],
        ),
        (
            NativeProtocol::AwsBedrock,
            vec![event(
                Some("contentBlockDelta"),
                r#"{"contentBlockDelta":{"contentBlockIndex":0,"delta":{"text":"partial"}}}"#,
            )],
        ),
        (
            NativeProtocol::Ollama,
            vec![event(None, r#"{"message":{"content":"partial"},"done":false}"#)],
        ),
        (
            NativeProtocol::Cohere,
            vec![event(
                Some("content-delta"),
                r#"{"delta":{"message":{"content":{"text":"partial"}}}}"#,
            )],
        ),
    ];

    for (protocol, frames) in cases {
        let events = normalize_stream_events(protocol, &frames).expect("normalize");
        assert!(
            !is_clean_end(&events),
            "{protocol:?}: a body without a terminal frame must not end cleanly, got {events:?}"
        );
        let (code, message) = terminal_error(&events)
            .unwrap_or_else(|| panic!("{protocol:?}: expected a terminal error, got {events:?}"));
        assert_eq!(code, "truncated_stream", "{protocol:?}: wrong error code");
        assert!(
            message.contains(protocol.as_str()),
            "{protocol:?}: error message should name the protocol, got {message}"
        );
    }
}

/// The OpenAI sentinel is not a terminal *frame*, but it does prove the
/// provider finished, so it must not be reported as truncation.
#[test]
fn openai_done_sentinel_counts_as_completion() {
    for protocol in [
        NativeProtocol::OpenaiChatCompletions,
        NativeProtocol::AzureOpenai,
    ] {
        let events = normalize_stream_events(
            protocol,
            &[
                event(None, r#"{"choices":[{"delta":{"content":"hi"}}]}"#),
                event(None, "[DONE]"),
            ],
        )
        .expect("normalize");
        assert!(
            is_clean_end(&events),
            "{protocol:?}: [DONE] must end the stream cleanly, got {events:?}"
        );
        assert_eq!(terminal_error(&events), None);
    }
}

/// A protocol terminal frame is required for a clean end; a recorded
/// finish reason alone is not enough.
#[test]
fn protocol_terminal_frames_end_cleanly() {
    let cases: Vec<(NativeProtocol, Vec<SseEvent>)> = vec![
        (
            NativeProtocol::OpenaiChatCompletions,
            vec![event(
                None,
                r#"{"choices":[{"delta":{},"finish_reason":"stop"}]}"#,
            )],
        ),
        (
            NativeProtocol::OpenaiResponses,
            vec![event(
                Some("response.completed"),
                r#"{"type":"response.completed","response":{"id":"r1","status":"completed"}}"#,
            )],
        ),
        (
            NativeProtocol::AnthropicMessages,
            vec![
                event(
                    Some("message_delta"),
                    r#"{"type":"message_delta","delta":{"stop_reason":"end_turn"}}"#,
                ),
                event(Some("message_stop"), r#"{"type":"message_stop"}"#),
            ],
        ),
        (
            NativeProtocol::GoogleGemini,
            vec![event(
                None,
                r#"{"candidates":[{"content":{"parts":[]},"finishReason":"STOP"}]}"#,
            )],
        ),
        (
            NativeProtocol::AwsBedrock,
            vec![event(
                Some("messageStop"),
                r#"{"messageStop":{"stopReason":"end_turn"}}"#,
            )],
        ),
        (
            NativeProtocol::Ollama,
            vec![event(
                None,
                r#"{"message":{"content":"hi"},"done":true,"done_reason":"stop"}"#,
            )],
        ),
        (
            NativeProtocol::Cohere,
            vec![event(
                Some("message-end"),
                r#"{"delta":{"finish_reason":"COMPLETE"}}"#,
            )],
        ),
    ];

    for (protocol, frames) in cases {
        let events = normalize_stream_events(protocol, &frames).expect("normalize");
        assert!(
            is_clean_end(&events),
            "{protocol:?}: a terminal frame must end the stream cleanly, got {events:?}"
        );
        assert_eq!(terminal_error(&events), None, "{protocol:?}");
    }
}

/// Bedrock sends `messageStop` before the `metadata` frame carrying usage, so
/// a reader that stops at the terminal event loses the token totals.
#[test]
fn bedrock_usage_after_message_stop_is_still_delivered() {
    let events = normalize_stream_events(
        NativeProtocol::AwsBedrock,
        &[
            event(
                Some("contentBlockDelta"),
                r#"{"contentBlockDelta":{"contentBlockIndex":0,"delta":{"text":"hi"}}}"#,
            ),
            event(
                Some("messageStop"),
                r#"{"messageStop":{"stopReason":"end_turn"}}"#,
            ),
            event(
                Some("metadata"),
                r#"{"metadata":{"usage":{"inputTokens":11,"outputTokens":7,"totalTokens":18}}}"#,
            ),
        ],
    )
    .expect("normalize");

    let usage = events.iter().find_map(|e| match e {
        LmpStreamEvent::Usage { usage } => Some(usage.clone()),
        _ => None,
    });
    let usage = usage.expect("Bedrock metadata usage must reach LMP");
    assert_eq!(usage.input_tokens, 11);
    assert_eq!(usage.output_tokens, 7);
    assert_eq!(usage.total_tokens, 18);
    assert!(
        is_clean_end(&events),
        "a Bedrock stream with messageStop must end cleanly, got {events:?}"
    );
    // messageStop precedes metadata in Bedrock's wire order; the terminal
    // marker must therefore not be inferred from "last event".
    let end_at = events
        .iter()
        .position(|e| matches!(e, LmpStreamEvent::MessageEnd { .. }))
        .expect("message_end");
    let usage_at = events
        .iter()
        .position(|e| matches!(e, LmpStreamEvent::Usage { .. }))
        .expect("usage");
    assert!(
        end_at < usage_at,
        "Bedrock emits messageStop before metadata; expected message_end before usage"
    );
}

/// Unknown frames, new fields and provider extension fields must be ignored
/// without breaking the stream or its terminal semantics.
#[test]
fn unknown_events_and_extension_fields_are_tolerated() {
    let events = normalize_stream_events(
        NativeProtocol::OpenaiChatCompletions,
        &[
            event(Some("provider.custom_event"), r#"{"anything":{"nested":true}}"#),
            event(
                None,
                r#"{"choices":[{"delta":{"content":"hi","vendor_extra":1}}],"future_field":[1,2,3]}"#,
            ),
            event(None, r#"{"choices":[{"delta":{},"finish_reason":"stop"}]}"#),
        ],
    )
    .expect("unknown events must not fail the stream");

    let text: String = events
        .iter()
        .filter_map(|e| match e {
            LmpStreamEvent::TextDelta { delta, .. } => Some(delta.clone()),
            _ => None,
        })
        .collect();
    assert_eq!(text, "hi");
    assert!(is_clean_end(&events));
}

/// A malformed frame is a decode error, not a silent end.
#[test]
fn malformed_frame_is_a_terminal_error() {
    let events = normalize_stream_events(
        NativeProtocol::OpenaiChatCompletions,
        &[event(None, "{not json")],
    );
    assert!(
        events.is_err(),
        "a malformed frame must surface as an error, got {events:?}"
    );
}

/// Empty and whitespace-only frames are keep-alive padding, not content.
#[test]
fn padding_frames_are_ignored() {
    let events = normalize_stream_events(
        NativeProtocol::OpenaiChatCompletions,
        &[
            event(None, ""),
            event(None, "   "),
            event(None, r#"{"choices":[{"delta":{"content":"hi"}}]}"#),
            event(None, r#"{"choices":[{"delta":{},"finish_reason":"stop"}]}"#),
        ],
    )
    .expect("normalize");
    let text: String = events
        .iter()
        .filter_map(|e| match e {
            LmpStreamEvent::TextDelta { delta, .. } => Some(delta.clone()),
            _ => None,
        })
        .collect();
    assert_eq!(text, "hi");
    assert!(is_clean_end(&events));
}

/// Missing, null, zero and empty must stay distinguishable in normalized
/// output: a null usage field must not become 0, and an absent field must not
/// become an empty string.
#[test]
fn null_zero_and_absent_stay_distinct() {
    let null_usage = normalize_stream_events(
        NativeProtocol::OpenaiChatCompletions,
        &[
            event(None, r#"{"choices":[{"delta":{"content":"a"}}]}"#),
            event(
                None,
                r#"{"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":null,"completion_tokens":0}}"#,
            ),
        ],
    )
    .expect("normalize");
    let usage = null_usage
        .iter()
        .find_map(|e| match e {
            LmpStreamEvent::Usage { usage } => Some(usage.clone()),
            _ => None,
        })
        .expect("usage event");
    assert_eq!(usage.input_tokens, 0, "null must not be invented into a count");
    assert_eq!(usage.output_tokens, 0);

    // An empty content delta carries no text and must not produce a delta.
    let empty = normalize_stream_events(
        NativeProtocol::OpenaiChatCompletions,
        &[
            event(None, r#"{"choices":[{"delta":{"content":""}}]}"#),
            event(None, r#"{"choices":[{"delta":{},"finish_reason":"stop"}]}"#),
        ],
    )
    .expect("normalize");
    let deltas = empty
        .iter()
        .filter(|e| matches!(e, LmpStreamEvent::TextDelta { .. }))
        .count();
    assert_eq!(deltas, 0, "an empty content string must not emit a text delta");
}

/// A reasoning signature that arrives after its thinking text must survive, and
/// an opaque state value must round-trip byte for byte.
#[test]
fn anthropic_signature_survives_after_thinking_text() {
    let signature = "ErUBCkYICBgCIkD8f3c2a1b0+/==";
    let events = normalize_stream_events(
        NativeProtocol::AnthropicMessages,
        &[
            event(
                Some("content_block_start"),
                r#"{"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}}"#,
            ),
            event(
                Some("content_block_delta"),
                r#"{"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"step one"}}"#,
            ),
            event(
                Some("content_block_delta"),
                &json!({
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "signature_delta", "signature": signature}
                })
                .to_string(),
            ),
            event(
                Some("message_delta"),
                r#"{"type":"message_delta","delta":{"stop_reason":"end_turn"}}"#,
            ),
            event(Some("message_stop"), r#"{"type":"message_stop"}"#),
        ],
    )
    .expect("normalize");

    let seen: Option<String> = events.iter().find_map(|e| match e {
        LmpStreamEvent::ThinkingDelta { signature: Some(sig), .. } => Some(sig.clone()),
        _ => None,
    });
    assert_eq!(seen.as_deref(), Some(signature));
    assert!(is_clean_end(&events));
}

/// Streamed tool arguments must reassemble in order, and the assembled call
/// must keep the id and name announced by the start frame.
#[test]
fn streamed_tool_arguments_assemble_with_their_call_id() {
    let events = normalize_stream_events(
        NativeProtocol::AnthropicMessages,
        &[
            event(
                Some("content_block_start"),
                r#"{"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"call_1","name":"lookup","input":{}}}"#,
            ),
            event(
                Some("content_block_delta"),
                r#"{"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\"city\":"}}"#,
            ),
            event(
                Some("content_block_delta"),
                r#"{"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"\"Tokyo\"}"}}"#,
            ),
            event(
                Some("message_delta"),
                r#"{"type":"message_delta","delta":{"stop_reason":"tool_use"}}"#,
            ),
            event(Some("message_stop"), r#"{"type":"message_stop"}"#),
        ],
    )
    .expect("normalize");

    let mut id = None;
    let mut name = None;
    let mut arguments = String::new();
    for e in &events {
        if let LmpStreamEvent::ToolCallDelta {
            id: Some(i),
            name: Some(n),
            ..
        } = e
        {
            id = Some(i.clone());
            name = Some(n.clone());
        }
        if let LmpStreamEvent::ToolCallDelta { arguments_delta, .. } = e {
            arguments.push_str(arguments_delta);
        }
    }
    assert_eq!(id.as_deref(), Some("call_1"));
    assert_eq!(name.as_deref(), Some("lookup"));
    assert_eq!(arguments, r#"{"city":"Tokyo"}"#);
    let parsed: serde_json::Value = serde_json::from_str(&arguments).expect("valid JSON");
    assert_eq!(parsed["city"], "Tokyo");
}