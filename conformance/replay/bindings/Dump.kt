import cn.lingxifox.modelsdk.Json
import cn.lingxifox.modelsdk.KotlinBridge
import java.io.File

/** Executes replay jobs through the Kotlin FFM bridge. */
@Suppress("UNCHECKED_CAST")
fun main(args: Array<String>) {
    val document = Json.parse(File(args[0]).readText()) as Map<String, Any?>
    val jobs = document["jobs"] as List<Any?>
    val bridge = KotlinBridge.shared()
    val results = mutableListOf<Any?>()

    for (raw in jobs) {
        val job = raw as Map<String, Any?>
        val id = job["id"] as String
        val protocol = job["protocol"] as String
        val payload = job["payload"]
        val result = LinkedHashMap<String, Any?>()
        result["id"] = id
        try {
            val value = when (job["kind"] as String) {
                "normalize" -> bridge.normalizeResponse(protocol, payload as Map<String, Any?>)
                "translate" -> bridge.translateRequest(protocol, payload as Map<String, Any?>)
                "stream" -> bridge.normalizeStreamEvents(protocol, payload as List<Map<String, Any?>>)
                else -> throw IllegalArgumentException("unknown job kind " + job["kind"])
            }
            result["ok"] = true
            result["value"] = value
        } catch (error: Exception) {
            result["ok"] = false
            result["error"] = error.javaClass.name + ": " + error.message
        }
        results.add(result)
    }

    print(Json.write(mapOf("results" to results)))
}
