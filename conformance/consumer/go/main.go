package main

// Distribution consumer for the Go module. Driven through the public packages
// only: catalog, native and unified.

import (
	"context"

	"fmt"
	"os"

	catalog "github.com/LingXiFox/LingXiModelSDK/sdk/go"
	"github.com/LingXiFox/LingXiModelSDK/sdk/go/native"
	"github.com/LingXiFox/LingXiModelSDK/sdk/go/unified"
)

var failures int

func check(name string, ok bool, detail string) {
	if ok {
		fmt.Printf("PASS %s\n", name)
		return
	}
	failures++
	fmt.Printf("FAIL %s: %s\n", name, detail)
}

func request() unified.Request {
	return unified.Request{
		Model: "claude-opus-5-5",
		Messages: []unified.Message{{
			Role:    "user",
			Content: []unified.ContentBlock{{Type: "text", Text: "hello"}},
		}},
		MaxTokens: 64,
	}
}

func main() {
	upstream := os.Getenv("LINGXI_CONSUMER_UPSTREAM")
	catalogPath := os.Getenv("LINGXI_CONSUMER_CATALOG")
	registryPath := os.Getenv("LINGXI_CONSUMER_REGISTRY")
	ctx := context.Background()

	raw, err := os.ReadFile(catalogPath)
	if err != nil {
		check("catalog", false, err.Error())
	} else if decoded, err := catalog.Decode(raw); err != nil {
		check("catalog", false, err.Error())
	} else {
		model, found := decoded.Model("prov10/gpt-5")
		check("catalog", decoded.TotalModels() == 5 && found,
			fmt.Sprintf("models=%d found=%v id=%s", decoded.TotalModels(), found, model.ID))
	}

	registryRaw, err := os.ReadFile(registryPath)
	if err != nil {
		check("registry", false, err.Error())
	} else if registry, err := native.ParseRegistry(registryRaw); err != nil {
		check("registry", false, err.Error())
	} else {
		_, baseURL, err := registry.ResolveEndpoint("anthropic", native.ProtocolAnthropicMessages, "", "", false)
		check("registry", err == nil && registry.Len() >= 300 && len(baseURL) > 8,
			fmt.Sprintf("providers=%d base=%s err=%v", registry.Len(), baseURL, err))
	}

	cfg := native.RequestConfig{BaseURL: upstream, APIKey: "consumer-key", AllowInsecureHTTP: true}
	nativeClient := native.NewClient()
	response, err := nativeClient.AnthropicMessages(ctx, cfg, map[string]any{
		"model":      "claude-opus-5-5",
		"messages":   []any{map[string]any{"role": "user", "content": "hello"}},
		"max_tokens": 64,
	})
	if err != nil {
		check("native", false, err.Error())
	} else {
		content, _ := response.Body["content"].([]any)
		check("native", response.Status == 200 && len(content) > 0,
			fmt.Sprintf("status=%d content=%v", response.Status, response.Body["content"]))
	}

	client := unified.NewClient()
	var unifiedResponse *unified.Response
	if out, err := client.Complete(ctx, native.ProtocolAnthropicMessages, upstream, "consumer-key", request()); err != nil {
		check("unified", false, err.Error())
	} else {
		unifiedResponse = out
		check("unified", len(out.Content) > 0, fmt.Sprintf("content=%d", len(out.Content)))
	}

	events, err := client.Stream(ctx, native.ProtocolAnthropicMessages, upstream, "consumer-key", request())
	if err != nil {
		check("stream", false, err.Error())
	} else {
		last := ""
		if len(events) > 0 {
			last = events[len(events)-1].Type
		}
		check("stream", len(events) > 1 && last == "message_end",
			fmt.Sprintf("events=%d last=%s", len(events), last))
	}

	call := unified.ContentBlock{}
	for _, block := range unifiedResponse.Content {
		if block.Type == "tool_call" {
			call = block
			break
		}
	}
	check("tool_call", call.ID != "" && call.Name != "" && call.Arguments != nil,
		fmt.Sprintf("call=%+v", call))

	refused := native.RequestConfig{BaseURL: "http://127.0.0.1:1", APIKey: "consumer-key", AllowInsecureHTTP: true}
	if _, err := nativeClient.AnthropicMessages(ctx, refused, map[string]any{"model": "m", "messages": []any{}}); err == nil {
		check("error", false, "a refused connection produced no error")
	} else {
		check("error", true, "")
	}

	seen := 0
	cancelErr := client.StreamEach(ctx, native.ProtocolAnthropicMessages, upstream, "consumer-key", request(),
		func(event unified.StreamEvent) error {
			seen++
			return fmt.Errorf("stop after the first event")
		})
	check("cancel", seen >= 1 && cancelErr != nil, fmt.Sprintf("events=%d err=%v", seen, cancelErr))

	if failures > 0 {
		fmt.Fprintf(os.Stderr, "consumer FAILED: %d checks\n", failures)
		os.Exit(1)
	}
	fmt.Println("consumer passed: 8 checks")
}
