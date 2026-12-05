package unified

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"testing"

	"github.com/LingXiFox/LingXiModelSDK/sdk/go/native"
)

// The replay corpora under conformance/replay are shared by every SDK. Their
// expectations were produced by an independent Python reference model, never by
// this implementation, so a pass here means the Go adapters agree with the
// spec-derived oracle rather than with themselves.

const replayDir = "../../../conformance/replay"

type replayIndex struct {
	Entries []replayEntry `json:"entries"`
}

type replayEntry struct {
	ID       string `json:"id"`
	Protocol string `json:"protocol"`
	Stream   bool   `json:"stream"`
	Files    struct {
		Turns []struct {
			Index        int    `json:"index"`
			Request      string `json:"request"`
			Response     string `json:"response"`
			StreamFrames string `json:"streamFrames"`
		} `json:"turns"`
		Expectations string `json:"expectations"`
	} `json:"files"`
}

func loadReplayIndex(t *testing.T) replayIndex {
	t.Helper()
	b, err := os.ReadFile(filepath.Join(replayDir, "index.json"))
	if err != nil {
		t.Fatalf("read index.json: %v", err)
	}
	var index replayIndex
	if err := json.Unmarshal(b, &index); err != nil {
		t.Fatalf("parse index.json: %v", err)
	}
	return index
}

func readReplayJSON(t *testing.T, path string) map[string]any {
	t.Helper()
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read %s: %v", path, err)
	}
	var value map[string]any
	if err := json.Unmarshal(b, &value); err != nil {
		t.Fatalf("parse %s: %v", path, err)
	}
	return value
}

// normalizedTypes round-trips through JSON so numbers compare the same way the
// corpus recorded them.
func normalizedTypes(t *testing.T, value any) any {
	t.Helper()
	b, err := json.Marshal(value)
	if err != nil {
		t.Fatalf("marshal: %v", err)
	}
	var out any
	if err := json.Unmarshal(b, &out); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	return out
}

func subsetMismatch(path string, expected, actual any, problems *[]string) {
	switch exp := expected.(type) {
	case map[string]any:
		act, ok := actual.(map[string]any)
		if !ok {
			*problems = append(*problems, fmt.Sprintf("%s: expected object, got %T", path, actual))
			return
		}
		for key, value := range exp {
			other, present := act[key]
			if !present {
				*problems = append(*problems, fmt.Sprintf("%s.%s: missing", path, key))
				continue
			}
			subsetMismatch(path+"."+key, value, other, problems)
		}
	case []any:
		act, ok := actual.([]any)
		if !ok {
			*problems = append(*problems, fmt.Sprintf("%s: expected array, got %T", path, actual))
			return
		}
		if len(act) < len(exp) {
			*problems = append(*problems, fmt.Sprintf("%s: expected at least %d items, got %d", path, len(exp), len(act)))
		}
		for i, value := range exp {
			if i < len(act) {
				subsetMismatch(fmt.Sprintf("%s[%d]", path, i), value, act[i], problems)
			}
		}
	default:
		if !reflect.DeepEqual(expected, actual) {
			*problems = append(*problems, fmt.Sprintf("%s: expected %v, got %v", path, expected, actual))
		}
	}
}

func assertSubset(t *testing.T, context string, expected, actual any) {
	t.Helper()
	var problems []string
	subsetMismatch("$", expected, actual, &problems)
	if len(problems) > 0 {
		message := ""
		for i, problem := range problems {
			if i > 0 {
				message += "\n  "
			}
			message += problem
		}
		t.Fatalf("%s:\n  %s", context, message)
	}
}

func replaceSuffix(path, from, to string) string {
	base := filepath.Base(path)
	return filepath.Join(filepath.Dir(path), base[:len(base)-len(from)]+to)
}

func stringField(event map[string]any, key string) string {
	value, _ := event[key].(string)
	return value
}

func numberValue(value any) float64 {
	number, _ := value.(float64)
	return number
}

// anthropicCanonical collapses the dual string|array forms Anthropic accepts
// for `system` and `tool_result.content`. The corpus stores the string
// projection, so this keeps a representational choice from reading as a
// fidelity defect.
func anthropicCanonical(payload map[string]any) map[string]any {
	flatten := func(value any) any {
		switch typed := value.(type) {
		case string:
			return typed
		case []any:
			parts := make([]string, 0, len(typed))
			for _, item := range typed {
				if text, ok := item.(string); ok {
					parts = append(parts, text)
					continue
				}
				if block, ok := item.(map[string]any); ok && block["type"] == "text" {
					if text, ok := block["text"].(string); ok {
						parts = append(parts, text)
					}
				}
			}
			joined := ""
			for i, part := range parts {
				if i > 0 {
					joined += "\n"
				}
				joined += part
			}
			return joined
		default:
			return value
		}
	}
	out := map[string]any{}
	for key, value := range payload {
		out[key] = value
	}
	if system, present := out["system"]; present {
		out["system"] = flatten(system)
	}
	if messages, ok := out["messages"].([]any); ok {
		for _, raw := range messages {
			message, ok := raw.(map[string]any)
			if !ok {
				continue
			}
			blocks, ok := message["content"].([]any)
			if !ok {
				continue
			}
			for _, rawBlock := range blocks {
				block, ok := rawBlock.(map[string]any)
				if !ok || block["type"] != "tool_result" {
					continue
				}
				block["content"] = flatten(block["content"])
			}
		}
	}
	return out
}

func ptrOrNil(value *int64) any {
	if value == nil {
		return nil
	}
	return *value
}

// comparableContent builds the block list field by field. Go's ContentBlock
// tags use omitempty, so round-tripping through JSON would drop an empty
// thinking or text string that the reference explicitly records as "".
func comparableContent(t *testing.T, blocks []ContentBlock) []any {
	t.Helper()
	out := []any{}
	for _, block := range blocks {
		entry := map[string]any{"type": block.Type}
		switch block.Type {
		case "text":
			entry["text"] = block.Text
		case "thinking":
			entry["thinking"] = block.Thinking
		case "tool_call":
			entry["id"] = block.ID
			entry["name"] = block.Name
			entry["arguments"] = normalizedTypes(t, block.Arguments)
		case "tool_result":
			entry["toolCallId"] = block.ToolCallID
			entry["content"] = block.Content
			entry["isError"] = block.IsError
		case "image_url":
			entry["url"] = block.URL
		case "image_base64", "audio":
			entry["mediaType"] = block.MediaType
			entry["data"] = block.Data
		}
		if block.Signature != "" {
			entry["signature"] = block.Signature
		}
		out = append(out, normalizedTypes(t, entry))
	}
	return out
}

func comparableResponse(t *testing.T, resp *Response) map[string]any {
	t.Helper()
	optional := func(value string) any {
		if value == "" {
			return nil
		}
		return value
	}
	usage := map[string]any{
		"inputTokens":      resp.Usage.InputTokens,
		"outputTokens":     resp.Usage.OutputTokens,
		"totalTokens":      resp.Usage.TotalTokens,
		"reasoningTokens":  ptrOrNil(resp.Usage.ReasoningTokens),
		"cacheReadTokens":  ptrOrNil(resp.Usage.CacheReadTokens),
		"cacheWriteTokens": ptrOrNil(resp.Usage.CacheWriteTokens),
	}
	return map[string]any{
		"id":           optional(resp.ID),
		"model":        optional(resp.Model),
		"content":      comparableContent(t, resp.Content),
		"finishReason": optional(resp.FinishReason),
		"usage":        normalizedTypes(t, usage),
	}
}

// foldStream mirrors reference.summarize_stream: usage frames merge
// incrementally and the final total falls back to input+output.
func foldStream(events []map[string]any) map[string]any {
	var messageID any
	text := ""
	thinking := ""
	order := []int{}
	calls := map[int]map[string]any{}
	signatures := []any{}
	var finish any
	var usage map[string]any

	for _, event := range events {
		switch event["type"] {
		case "message_start":
			if id := stringField(event, "id"); id != "" {
				messageID = id
			}
		case "text_delta":
			text += stringField(event, "delta")
			if sig := stringField(event, "signature"); sig != "" {
				signatures = append(signatures, []any{"text", sig})
			}
		case "thinking_delta":
			thinking += stringField(event, "delta")
			if sig := stringField(event, "signature"); sig != "" {
				signatures = append(signatures, []any{"thinking", sig})
			}
		case "tool_call_delta":
			index := int(numberValue(event["index"]))
			call, present := calls[index]
			if !present {
				call = map[string]any{"index": index, "id": nil, "name": nil, "arguments": ""}
				calls[index] = call
				order = append(order, index)
			}
			if id := stringField(event, "id"); id != "" {
				call["id"] = id
			}
			if name := stringField(event, "name"); name != "" {
				call["name"] = name
			}
			call["arguments"] = call["arguments"].(string) + stringField(event, "argumentsDelta")
			if sig := stringField(event, "signature"); sig != "" {
				signatures = append(signatures, []any{"tool_call", sig})
			}
		case "usage":
			update, ok := event["usage"].(map[string]any)
			if !ok {
				continue
			}
			if usage == nil {
				usage = map[string]any{
					"inputTokens": 0, "outputTokens": 0, "totalTokens": nil,
					"reasoningTokens": nil, "cacheReadTokens": nil, "cacheWriteTokens": nil,
				}
			}
			for _, key := range []string{"inputTokens", "outputTokens"} {
				if value, present := update[key]; present && numberValue(value) != 0 {
					usage[key] = value
				}
			}
			for _, key := range []string{"totalTokens", "reasoningTokens", "cacheReadTokens", "cacheWriteTokens"} {
				if value, present := update[key]; present && value != nil {
					usage[key] = value
				}
			}
		case "message_end":
			finish = nil
			if value, present := event["finishReason"]; present && value != nil {
				finish = value
			}
		}
	}

	toolCalls := []any{}
	for _, index := range order {
		call := calls[index]
		arguments, _ := call["arguments"].(string)
		if arguments == "" {
			call["arguments"] = map[string]any{}
		} else {
			var parsed any
			if err := json.Unmarshal([]byte(arguments), &parsed); err != nil {
				parsed = map[string]any{}
			}
			if _, ok := parsed.(map[string]any); !ok {
				parsed = map[string]any{}
			}
			call["arguments"] = parsed
		}
		toolCalls = append(toolCalls, call)
	}

	var finalUsage any
	if usage != nil {
		if usage["totalTokens"] == nil {
			usage["totalTokens"] = numberValue(usage["inputTokens"]) + numberValue(usage["outputTokens"])
		}
		finalUsage = usage
	}

	return map[string]any{
		"id":           messageID,
		"text":         text,
		"thinking":     thinking,
		"toolCalls":    toolCalls,
		"signatures":   signatures,
		"finishReason": finish,
		"usage":        finalUsage,
	}
}

func eventsAsMaps(t *testing.T, pushed []StreamEvent) []map[string]any {
	t.Helper()
	out := make([]map[string]any, 0, len(pushed))
	for _, event := range pushed {
		b, err := json.Marshal(event)
		if err != nil {
			t.Fatalf("marshal stream event: %v", err)
		}
		var asMap map[string]any
		if err := json.Unmarshal(b, &asMap); err != nil {
			t.Fatalf("unmarshal stream event: %v", err)
		}
		out = append(out, asMap)
	}
	return out
}

func TestReplayNormalizationMatchesReference(t *testing.T) {
	index := loadReplayIndex(t)
	checked := 0
	for _, entry := range index.Entries {
		dir := filepath.Join(replayDir, "corpora", entry.ID)
		proto := native.Protocol(entry.Protocol)
		for _, turn := range entry.Files.Turns {
			responsePath := filepath.Join(dir, turn.Response)
			expectedPath := replaceSuffix(filepath.Join(dir, turn.Request), ".request.json", ".expected.json")
			raw := readReplayJSON(t, responsePath)
			expected := readReplayJSON(t, expectedPath)
			resp, err := NormalizeResponse(proto, raw)
			if err != nil {
				t.Fatalf("%s turn %d: NormalizeResponse failed: %v", entry.ID, turn.Index, err)
			}
			assertSubset(t,
				fmt.Sprintf("%s turn %d normalization", entry.ID, turn.Index),
				normalizedTypes(t, expected["response"]),
				normalizedTypes(t, comparableResponse(t, resp)),
			)
			checked++
		}
	}
	if checked == 0 {
		t.Fatal("no responses were replayed")
	}
}

func TestReplayTranslationMatchesReference(t *testing.T) {
	index := loadReplayIndex(t)
	checked := 0
	for _, entry := range index.Entries {
		// The independent reference implements request translation for these.
		switch entry.Protocol {
		case "anthropic_messages", "openai_responses", "google_gemini", "google_vertex_ai":
		default:
			continue
		}
		dir := filepath.Join(replayDir, "corpora", entry.ID)
		proto := native.Protocol(entry.Protocol)
		for _, turn := range entry.Files.Turns {
			requestPath := filepath.Join(dir, turn.Request)
			lmpPath := replaceSuffix(requestPath, ".request.json", ".lmp.json")
			lmpBytes, err := os.ReadFile(lmpPath)
			if err != nil {
				continue
			}
			var request Request
			if err := json.Unmarshal(lmpBytes, &request); err != nil {
				t.Fatalf("parse %s: %v", lmpPath, err)
			}
			translated, err := TranslateRequest(proto, request)
			if err != nil {
				t.Fatalf("%s turn %d: TranslateRequest failed: %v", entry.ID, turn.Index, err)
			}
			recorded := readReplayJSON(t, requestPath)
			expected, actual := recorded, translated
			if entry.Protocol == "anthropic_messages" {
				expected = anthropicCanonical(recorded)
				actual = anthropicCanonical(translated)
			}
			assertSubset(t,
				fmt.Sprintf("%s turn %d translation", entry.ID, turn.Index),
				normalizedTypes(t, expected),
				normalizedTypes(t, actual),
			)
			checked++
		}
	}
	if checked == 0 {
		t.Fatal("no translated turns were replayed")
	}
}

func TestReplayStreamMatchesReference(t *testing.T) {
	index := loadReplayIndex(t)
	checked := 0
	for _, entry := range index.Entries {
		if !entry.Stream {
			continue
		}
		dir := filepath.Join(replayDir, "corpora", entry.ID)
		proto := native.Protocol(entry.Protocol)
		expectations := readReplayJSON(t, filepath.Join(dir, entry.Files.Expectations))
		expectedTurns, _ := expectations["turns"].([]any)

		for _, turn := range entry.Files.Turns {
			framesBytes, err := os.ReadFile(filepath.Join(dir, turn.StreamFrames))
			if err != nil {
				t.Fatalf("read %s: %v", turn.StreamFrames, err)
			}
			var frames []map[string]any
			if err := json.Unmarshal(framesBytes, &frames); err != nil {
				t.Fatalf("parse %s: %v", turn.StreamFrames, err)
			}
			normalizer := NewStreamNormalizer(proto)
			events := []map[string]any{}
			for _, frame := range frames {
				pushed, err := normalizer.Push(native.SSEEvent{
					Event: stringField(frame, "event"),
					Data:  stringField(frame, "data"),
					ID:    stringField(frame, "id"),
				})
				if err != nil {
					t.Fatalf("%s turn %d: Push failed: %v", entry.ID, turn.Index, err)
				}
				events = append(events, eventsAsMaps(t, pushed)...)
			}
			events = append(events, eventsAsMaps(t, normalizer.Finish())...)

			var expected map[string]any
			for _, raw := range expectedTurns {
				candidate, ok := raw.(map[string]any)
				if !ok {
					continue
				}
				if int(numberValue(candidate["index"])) == turn.Index {
					expected, _ = candidate["expectedStream"].(map[string]any)
				}
			}
			if expected == nil {
				t.Fatalf("%s: no stream expectation for turn %d", entry.ID, turn.Index)
			}
			assertSubset(t,
				fmt.Sprintf("%s turn %d stream", entry.ID, turn.Index),
				normalizedTypes(t, expected),
				normalizedTypes(t, foldStream(events)),
			)
			checked++
		}
	}
	if checked == 0 {
		t.Fatal("no streams were replayed")
	}
}
