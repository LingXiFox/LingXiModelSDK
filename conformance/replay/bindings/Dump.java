import cn.lingxifox.modelsdk.JsonParser;
import cn.lingxifox.modelsdk.JsonWriter;
import cn.lingxifox.modelsdk.RustCoreBridge;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Executes replay jobs through the Java FFM bridge. */
public final class Dump {
    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        Object parsed = JsonParser.parse(Files.readString(Path.of(args[0])));
        Map<String, Object> document = (Map<String, Object>) parsed;
        List<Object> jobs = (List<Object>) document.get("jobs");
        RustCoreBridge bridge = RustCoreBridge.shared();
        List<Object> results = new ArrayList<>();

        for (Object raw : jobs) {
            Map<String, Object> job = (Map<String, Object>) raw;
            String id = (String) job.get("id");
            String protocol = (String) job.get("protocol");
            String kind = (String) job.get("kind");
            Map<String, Object> result = new LinkedHashMap<>();
            result.put("id", id);
            try {
                Object value;
                switch (kind) {
                    case "normalize" ->
                        value = bridge.normalizeResponse(protocol, (Map<String, Object>) job.get("payload"));
                    case "translate" ->
                        value = bridge.translateRequest(protocol, (Map<String, Object>) job.get("payload"));
                    case "stream" ->
                        value = bridge.normalizeStreamEvents(
                            protocol, (List<Map<String, Object>>) job.get("payload"));
                    default -> throw new IllegalArgumentException("unknown job kind " + kind);
                }
                result.put("ok", true);
                result.put("value", value);
            } catch (Exception error) {
                result.put("ok", false);
                result.put("error", error.getClass().getName() + ": " + error.getMessage());
            }
            results.add(result);
        }

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("results", results);
        System.out.print(JsonWriter.write(out));
    }
}
