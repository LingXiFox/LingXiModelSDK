import cn.lingxifox.modelsdk.JsonWriter;
import cn.lingxifox.modelsdk.LingXiModelCatalog;
import cn.lingxifox.modelsdk.NativeClient;
import cn.lingxifox.modelsdk.ProviderRegistry;
import cn.lingxifox.modelsdk.RustCoreBridge;
import cn.lingxifox.modelsdk.StreamSession;
import cn.lingxifox.modelsdk.UnifiedClient;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Distribution consumer for the published JAR. Public API only. */
public final class Consumer {
    private static int failures = 0;

    private static void check(String name, boolean ok, String detail) {
        if (ok) {
            System.out.println("PASS " + name);
        } else {
            failures++;
            System.out.println("FAIL " + name + ": " + detail);
        }
    }

    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        String upstream = System.getenv("LINGXI_CONSUMER_UPSTREAM");
        String catalogPath = System.getenv("LINGXI_CONSUMER_CATALOG");
        String registryPath = System.getenv("LINGXI_CONSUMER_REGISTRY");
        String protocol = "anthropic_messages";

        try {
            LingXiModelCatalog catalog = LingXiModelCatalog.decode(Files.readAllBytes(Path.of(catalogPath)));
            check("catalog", catalog.providers().size() == 3, "providers=" + catalog.providers().size());
        } catch (Exception error) {
            check("catalog", false, error.toString());
        }

        try {
            ProviderRegistry registry = ProviderRegistry.fromJson(Files.readString(Path.of(registryPath)));
            String endpoint = registry.resolveEndpoint("anthropic", protocol, null, false);
            check("registry", registry.size() >= 300 && endpoint.startsWith("https://"),
                "providers=" + registry.size() + " base=" + endpoint);
        } catch (Exception error) {
            check("registry", false, error.toString());
        }

        try {
            Map<String, Object> prepare = new LinkedHashMap<>();
            prepare.put("protocol", protocol);
            prepare.put("baseUrl", upstream);
            prepare.put("apiKey", "consumer-key");
            prepare.put("allowInsecureHttp", true);
            prepare.put("payload", Map.of(
                "model", "claude-opus-5-5",
                "messages", List.of(Map.of("role", "user", "content", "hello")),
                "max_tokens", 64));
            Map<String, Object> target = RustCoreBridge.shared().prepareNative(prepare);
            Map<String, Object> body = (Map<String, Object>) target.get("body");
            Map<String, String> headers = new LinkedHashMap<>();
            Object rawHeaders = target.get("headers");
            if (rawHeaders instanceof Map<?, ?> map) {
                map.forEach((key, value) -> headers.put(String.valueOf(key), String.valueOf(value)));
            }
            Map<String, Object> raw = new NativeClient().postJson(
                String.valueOf(target.get("url")), headers, JsonWriter.write(body), true);
            List<Object> content = (List<Object>) raw.get("content");
            check("native", content != null && !content.isEmpty(), "content=" + raw.get("content"));
        } catch (Exception error) {
            check("native", false, error.toString());
        }

        Map<String, Object> request = new LinkedHashMap<>();
        request.put("model", "claude-opus-5-5");
        request.put("maxTokens", 64);
        request.put("messages", List.of(Map.of(
            "role", "user",
            "content", List.of(Map.of("type", "text", "text", "hello")))));

        UnifiedClient unified = new UnifiedClient();
        Map<String, Object> response = null;
        try {
            response = unified.complete(protocol, upstream, "consumer-key", request);
            List<Object> content = (List<Object>) response.get("content");
            check("unified", content != null && !content.isEmpty(), "content=" + response.get("content"));
        } catch (Exception error) {
            check("unified", false, error.toString());
        }

        try (StreamSession session = unified.stream(protocol, upstream, "consumer-key", request)) {
            List<Map<String, Object>> events = new ArrayList<>();
            Map<String, Object> event;
            while ((event = session.next()) != null) {
                events.add(event);
            }
            String last = events.isEmpty() ? "" : String.valueOf(events.get(events.size() - 1).get("type"));
            check("stream", events.size() > 1 && "message_end".equals(last),
                "events=" + events.size() + " last=" + last);
        } catch (Exception error) {
            check("stream", false, error.toString());
        }

        try {
            List<Object> content = response == null ? List.of() : (List<Object>) response.get("content");
            Map<String, Object> call = null;
            for (Object item : content) {
                Map<String, Object> block = (Map<String, Object>) item;
                if ("tool_call".equals(block.get("type"))) {
                    call = block;
                    break;
                }
            }
            check("tool_call", call != null && call.get("id") != null && call.get("name") != null,
                "call=" + call);
        } catch (Exception error) {
            check("tool_call", false, error.toString());
        }

        try {
            unified.complete(protocol, "http://127.0.0.1:1", "consumer-key", request);
            check("error", false, "a refused connection produced no error");
        } catch (Exception error) {
            check("error", true, "");
        }

        try (StreamSession session = unified.stream(protocol, upstream, "consumer-key", request)) {
            Map<String, Object> first = session.next();
            session.cancel();
            check("cancel", first != null, "no event before cancel");
        } catch (Exception error) {
            check("cancel", false, error.toString());
        }

        if (failures > 0) {
            System.err.println("consumer FAILED: " + failures + " checks");
            System.exit(1);
        }
        System.out.println("consumer passed: 8 checks");
    }
}
