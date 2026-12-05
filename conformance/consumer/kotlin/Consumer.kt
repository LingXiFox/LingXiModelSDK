import cn.lingxifox.modelsdk.CatalogDecoder
import cn.lingxifox.modelsdk.Json
import cn.lingxifox.modelsdk.KotlinBridge
import cn.lingxifox.modelsdk.NativeClient
import cn.lingxifox.modelsdk.ProviderRegistry
import cn.lingxifox.modelsdk.UnifiedClient
import java.io.File

/** Distribution consumer for the published Kotlin JAR. Public API only. */
private var failures = 0

private fun check(name: String, ok: Boolean, detail: String) {
    if (ok) {
        println("PASS $name")
    } else {
        failures++
        println("FAIL $name: $detail")
    }
}

@Suppress("UNCHECKED_CAST")
fun main() {
    val upstream = System.getenv("LINGXI_CONSUMER_UPSTREAM")
    val catalogPath = System.getenv("LINGXI_CONSUMER_CATALOG")
    val registryPath = System.getenv("LINGXI_CONSUMER_REGISTRY")
    val protocol = "anthropic_messages"

    try {
        val catalog = CatalogDecoder.decode(File(catalogPath).readBytes())
        check("catalog", catalog.providers.size == 3, "providers=${catalog.providers.size}")
    } catch (error: Exception) {
        check("catalog", false, error.toString())
    }

    try {
        val registry = ProviderRegistry.fromJson(File(registryPath).readText())
        val endpoint = registry.resolveEndpoint("anthropic", protocol, null, false)
        check("registry", registry.size() >= 300 && endpoint.startsWith("https://"),
            "providers=${registry.size()} base=$endpoint")
    } catch (error: Exception) {
        check("registry", false, error.toString())
    }

    try {
        val prepared = KotlinBridge.shared().prepareNative(
            mapOf(
                "protocol" to protocol,
                "baseUrl" to upstream,
                "apiKey" to "consumer-key",
                "allowInsecureHttp" to true,
                "payload" to mapOf(
                    "model" to "claude-opus-5-5",
                    "messages" to listOf(mapOf("role" to "user", "content" to "hello")),
                    "max_tokens" to 64,
                ),
            )
        )
        val headers = (prepared["headers"] as? Map<*, *>)?.entries
            ?.associate { it.key.toString() to it.value.toString() } ?: emptyMap()
        val raw = NativeClient().postJson(
            prepared["url"].toString(),
            headers,
            Json.write(prepared["body"]),
            true,
        )
        val content = raw["content"] as? List<*>
        check("native", content != null && content.isNotEmpty(), "content=${raw["content"]}")
    } catch (error: Exception) {
        check("native", false, error.toString())
    }

    val request = mapOf(
        "model" to "claude-opus-5-5",
        "maxTokens" to 64,
        "messages" to listOf(
            mapOf("role" to "user", "content" to listOf(mapOf("type" to "text", "text" to "hello")))
        ),
    )

    val unified = UnifiedClient()
    var response: Map<String, Any?>? = null
    try {
        response = unified.complete(protocol, upstream, "consumer-key", request)
        val content = response["content"] as? List<*>
        check("unified", content != null && content.isNotEmpty(), "content=${response["content"]}")
    } catch (error: Exception) {
        check("unified", false, error.toString())
    }

    try {
        val events = unified.streamAll(protocol, upstream, "consumer-key", request)
        val last = events.lastOrNull()?.get("type")
        check("stream", events.size > 1 && last == "message_end", "events=${events.size} last=$last")
    } catch (error: Exception) {
        check("stream", false, error.toString())
    }

    try {
        val content = response?.get("content") as? List<*> ?: emptyList<Any?>()
        val call = content.map { it as Map<*, *> }.firstOrNull { it["type"] == "tool_call" }
        check("tool_call", call != null && call["id"] != null && call["name"] != null, "call=$call")
    } catch (error: Exception) {
        check("tool_call", false, error.toString())
    }

    try {
        unified.complete(protocol, "http://127.0.0.1:1", "consumer-key", request)
        check("error", false, "a refused connection produced no error")
    } catch (error: Exception) {
        check("error", true, "")
    }

    try {
        val session = unified.stream(protocol, upstream, "consumer-key", request)
        val first = session.next()
        session.cancel()
        session.close()
        check("cancel", first != null, "no event before cancel")
    } catch (error: Exception) {
        check("cancel", false, error.toString())
    }

    if (failures > 0) {
        System.err.println("consumer FAILED: $failures checks")
        kotlin.system.exitProcess(1)
    }
    println("consumer passed: 8 checks")
}
