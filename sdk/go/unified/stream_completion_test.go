package unified

import (
	"encoding/json"
	"testing"

	"github.com/LingXiFox/LingXiModelSDK/sdk/go/native"
)

// Stream completion semantics, shared with core/tests/stream_completion.rs and
// sdk/typescript/tests/stream_completion.test.ts. Every supported protocol must
// distinguish a completed stream from a body that simply ended.

func framesOf(events ...[2]string) []native.SSEEvent {
	out := make([]native.SSEEvent, 0, len(events))
	for _, item := range events {
		out = append(out, native.SSEEvent{Event: item[0], Data: item[1]})
	}
	return out
}

func normalizeAll(t *testing.T, proto native.Protocol, frames []native.SSEEvent) []StreamEvent {
	t.Helper()
	normalizer := NewStreamNormalizer(proto)
	var events []StreamEvent
	for _, frame := range frames {
		pushed, err := normalizer.Push(frame)
		if err != nil {
			t.Fatalf("%s: push failed: %v", proto, err)
		}
		events = append(events, pushed...)
	}
	events = append(events, normalizer.Finish()...)
	return events
}

func hasMessageEnd(events []StreamEvent) bool {
	for _, event := range events {
		if event.Type == "message_end" {
			return true
		}
	}
	return false
}

func terminalError(events []StreamEvent) *StreamEvent {
	for i := range events {
		if events[i].Type == "error" {
			return &events[i]
		}
	}
	return nil
}

func TestTruncatedStreamIsNeverACleanEnd(t *testing.T) {
	cases := []struct {
		protocol native.Protocol
		frames   []native.SSEEvent
	}{
		{native.ProtocolOpenAIChatCompletions, framesOf([2]string{"", `{"choices":[{"delta":{"content":"partial"}}]}`})},
		{native.ProtocolAzureOpenAI, framesOf([2]string{"", `{"choices":[{"delta":{"content":"partial"}}]}`})},
		{native.ProtocolOpenAIResponses, framesOf([2]string{"response.output_text.delta", `{"type":"response.output_text.delta","delta":"partial"}`})},
		{native.ProtocolAnthropicMessages, framesOf(
			[2]string{"message_start", `{"type":"message_start","message":{"id":"m1"}}`},
			[2]string{"content_block_delta", `{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"partial"}}`},
		)},
		{native.ProtocolGoogleGemini, framesOf([2]string{"", `{"candidates":[{"content":{"parts":[{"text":"partial"}]}}]}`})},
		{native.ProtocolGoogleVertexAI, framesOf([2]string{"", `{"candidates":[{"content":{"parts":[{"text":"partial"}]}}]}`})},
		{native.ProtocolAWSBedrock, framesOf([2]string{"contentBlockDelta", `{"contentBlockDelta":{"contentBlockIndex":0,"delta":{"text":"partial"}}}`})},
		{native.ProtocolOllama, framesOf([2]string{"", `{"message":{"content":"partial"},"done":false}`})},
		{native.ProtocolCohere, framesOf([2]string{"content-delta", `{"delta":{"message":{"content":{"text":"partial"}}}}`})},
	}

	for _, item := range cases {
		events := normalizeAll(t, item.protocol, item.frames)
		if hasMessageEnd(events) {
			t.Fatalf("%s: a body without a terminal frame must not end cleanly: %+v", item.protocol, events)
		}
		failure := terminalError(events)
		if failure == nil {
			t.Fatalf("%s: expected a terminal error, got %+v", item.protocol, events)
		}
		if failure.Code != "truncated_stream" {
			t.Fatalf("%s: wrong error code %q", item.protocol, failure.Code)
		}
	}
}

func TestTerminalFramesEndCleanly(t *testing.T) {
	cases := []struct {
		protocol native.Protocol
		frames   []native.SSEEvent
	}{
		{native.ProtocolOpenAIChatCompletions, framesOf([2]string{"", `{"choices":[{"delta":{},"finish_reason":"stop"}]}`})},
		{native.ProtocolOpenAIResponses, framesOf([2]string{"response.completed", `{"type":"response.completed","response":{"id":"r1","status":"completed"}}`})},
		{native.ProtocolAnthropicMessages, framesOf(
			[2]string{"message_delta", `{"type":"message_delta","delta":{"stop_reason":"end_turn"}}`},
			[2]string{"message_stop", `{"type":"message_stop"}`},
		)},
		{native.ProtocolGoogleGemini, framesOf([2]string{"", `{"candidates":[{"content":{"parts":[]},"finishReason":"STOP"}]}`})},
		{native.ProtocolAWSBedrock, framesOf([2]string{"messageStop", `{"messageStop":{"stopReason":"end_turn"}}`})},
		{native.ProtocolOllama, framesOf([2]string{"", `{"message":{"content":"hi"},"done":true,"done_reason":"stop"}`})},
		{native.ProtocolCohere, framesOf([2]string{"message-end", `{"delta":{"finish_reason":"COMPLETE"}}`})},
	}

	for _, item := range cases {
		events := normalizeAll(t, item.protocol, item.frames)
		if !hasMessageEnd(events) {
			t.Fatalf("%s: a terminal frame must end the stream cleanly, got %+v", item.protocol, events)
		}
		if failure := terminalError(events); failure != nil {
			t.Fatalf("%s: unexpected terminal error %+v", item.protocol, failure)
		}
	}
}

func TestOpenAIDoneSentinelCountsAsCompletion(t *testing.T) {
	for _, protocol := range []native.Protocol{native.ProtocolOpenAIChatCompletions, native.ProtocolAzureOpenAI} {
		events := normalizeAll(t, protocol, framesOf(
			[2]string{"", `{"choices":[{"delta":{"content":"hi"}}]}`},
			[2]string{"", "[DONE]"},
		))
		if !hasMessageEnd(events) || terminalError(events) != nil {
			t.Fatalf("%s: [DONE] must end the stream cleanly, got %+v", protocol, events)
		}
	}
}

func TestBedrockUsageAfterMessageStopIsDelivered(t *testing.T) {
	events := normalizeAll(t, native.ProtocolAWSBedrock, framesOf(
		[2]string{"contentBlockDelta", `{"contentBlockDelta":{"contentBlockIndex":0,"delta":{"text":"hi"}}}`},
		[2]string{"messageStop", `{"messageStop":{"stopReason":"end_turn"}}`},
		[2]string{"metadata", `{"metadata":{"usage":{"inputTokens":11,"outputTokens":7,"totalTokens":18}}}`},
	))
	var usage *Usage
	endAt, usageAt := -1, -1
	for i, event := range events {
		if event.Type == "usage" {
			usage = event.Usage
			usageAt = i
		}
		if event.Type == "message_end" && endAt < 0 {
			endAt = i
		}
	}
	if usage == nil {
		t.Fatalf("Bedrock metadata usage must reach LMP: %+v", events)
	}
	if usage.InputTokens != 11 || usage.OutputTokens != 7 || usage.TotalTokens != 18 {
		t.Fatalf("unexpected usage %+v", usage)
	}
	if endAt < 0 || usageAt < 0 || endAt > usageAt {
		t.Fatalf("Bedrock emits messageStop before metadata; expected message_end before usage: %+v", events)
	}
}

func TestExplicitZeroUsageIsNotSuppressed(t *testing.T) {
	events := normalizeAll(t, native.ProtocolOpenAIChatCompletions, framesOf(
		[2]string{"", `{"choices":[{"delta":{"content":"a"}}]}`},
		[2]string{"", `{"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":0,"completion_tokens":0}}`},
	))
	found := false
	for _, event := range events {
		if event.Type == "usage" {
			found = true
		}
	}
	if !found {
		t.Fatalf("an explicitly reported all-zero usage must still be emitted: %+v", events)
	}
}

func TestUnknownEventsAndExtensionsAreTolerated(t *testing.T) {
	events := normalizeAll(t, native.ProtocolOpenAIChatCompletions, framesOf(
		[2]string{"provider.custom_event", `{"anything":{"nested":true}}`},
		[2]string{"", `{"choices":[{"delta":{"content":"hi","vendor_extra":1}}],"future_field":[1,2,3]}`},
		[2]string{"", `{"choices":[{"delta":{},"finish_reason":"stop"}]}`},
	))
	text := ""
	for _, event := range events {
		if event.Type == "text_delta" {
			text += event.Delta
		}
	}
	if text != "hi" {
		t.Fatalf("unexpected text %q", text)
	}
	if !hasMessageEnd(events) {
		t.Fatalf("unknown events must not break the stream: %+v", events)
	}
}

func TestStreamedToolArgumentsKeepTheirCallID(t *testing.T) {
	events := normalizeAll(t, native.ProtocolAnthropicMessages, framesOf(
		[2]string{"content_block_start", `{"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"call_1","name":"lookup","input":{}}}`},
		[2]string{"content_block_delta", `{"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\"city\":"}}`},
		[2]string{"content_block_delta", `{"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"\"Tokyo\"}"}}`},
		[2]string{"message_delta", `{"type":"message_delta","delta":{"stop_reason":"tool_use"}}`},
		[2]string{"message_stop", `{"type":"message_stop"}`},
	))
	var id, name, arguments string
	for _, event := range events {
		if event.Type != "tool_call_delta" {
			continue
		}
		if event.ID != "" {
			id = event.ID
		}
		if event.Name != "" {
			name = event.Name
		}
		arguments += event.ArgumentsDelta
	}
	if id != "call_1" || name != "lookup" {
		t.Fatalf("tool call identity lost: id=%q name=%q", id, name)
	}
	var parsed map[string]any
	if err := json.Unmarshal([]byte(arguments), &parsed); err != nil {
		t.Fatalf("assembled arguments are not valid JSON: %q", arguments)
	}
	if parsed["city"] != "Tokyo" {
		t.Fatalf("unexpected arguments %+v", parsed)
	}
}
