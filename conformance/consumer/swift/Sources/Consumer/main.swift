// Distribution consumer for the Swift package products.
//
// Depends on the published products by path and drives them through their
// public API only.

import Foundation
import LingXiModelSDK
import LingXiNativeProvider
import LingXiProviderRegistry
import LingXiUnifiedProvider

nonisolated(unsafe) var failures = 0
func check(_ name: String, _ ok: Bool, _ detail: String = "") {
    if ok {
        print("PASS \(name)")
    } else {
        failures += 1
        print("FAIL \(name): \(detail)")
    }
}

let environment = ProcessInfo.processInfo.environment
let upstream = environment["LINGXI_CONSUMER_UPSTREAM"] ?? ""
let catalogPath = environment["LINGXI_CONSUMER_CATALOG"] ?? ""
let registryPath = environment["LINGXI_CONSUMER_REGISTRY"] ?? ""

let request = LmpRequest(
    model: "claude-opus-5-5",
    messages: [LmpMessage(role: "user", text: "hello")],
    maxTokens: 64
)

let native = NativeClient()
let unified = UnifiedClient(native: native)

// catalog
if let data = FileManager.default.contents(atPath: catalogPath) {
    do {
        let catalog = try LingXiModelCatalog.decoded(from: data)
        let found = catalog.model(id: "prov10/gpt-5") != nil
        check("catalog", catalog.totalModels == 5 && found, "models=\(catalog.totalModels) found=\(found)")
    } catch {
        check("catalog", false, "\(error)")
    }
} else {
    check("catalog", false, "fixture unreadable")
}

// registry
if let data = FileManager.default.contents(atPath: registryPath) {
    do {
        let registry = try ProviderRegistry.decoded(from: data)
        let resolved = try registry.resolveEndpoint(
            providerID: "anthropic",
            protocol: .anthropicMessages
        )
        check("registry", resolved.baseURL.hasPrefix("https://"), "base=\(resolved.baseURL)")
    } catch {
        check("registry", false, "\(error)")
    }
} else {
    check("registry", false, "registry unreadable")
}

// native + unified + stream + tool call + error + cancel
let semaphore = DispatchSemaphore(value: 0)
Task {
    do {
        let raw = try await native.request(
            protocol: .anthropicMessages,
            cfg: NativeRequestConfig(
                baseURL: upstream,
                apiKey: "consumer-key",
                allowInsecureHTTP: true
            ),
            model: "claude-opus-5-5",
            payload: [
                "model": "claude-opus-5-5",
                "messages": [["role": "user", "content": "hello"]],
                "max_tokens": 64,
            ]
        )
        let content = raw["content"] as? [Any] ?? []
        check("native", !content.isEmpty, "content=\(content.prefix(1))")
    } catch {
        check("native", false, "\(error)")
    }

    var unifiedResponse: LmpResponse?
    do {
        let response = try await unified.complete(
            protocol: .anthropicMessages,
            baseURL: upstream,
            apiKey: "consumer-key",
            request: request
        )
        unifiedResponse = response
        check("unified", !response.content.isEmpty, "content=\(response.content.count)")
    } catch {
        check("unified", false, "\(error)")
    }

    do {
        var events: [LmpStreamEvent] = []
        for try await event in unified.stream(
            protocol: .anthropicMessages,
            baseURL: upstream,
            apiKey: "consumer-key",
            request: request
        ) {
            events.append(event)
        }
        var last = "other"
        if case .messageEnd = events.last { last = "message_end" }
        if case .error = events.last { last = "error" }
        check("stream", events.count > 1 && last == "message_end", "events=\(events.count) last=\(last)")
    } catch {
        check("stream", false, "\(error)")
    }

    if let response = unifiedResponse {
        var callID = ""
        var callName = ""
        for block in response.content {
            if case .toolCall(let id, let name, _, _) = block {
                callID = id
                callName = name
            }
        }
        check("tool_call", !callID.isEmpty && !callName.isEmpty, "id=\(callID) name=\(callName)")
    } else {
        check("tool_call", false, "no unified response")
    }

    do {
        _ = try await unified.complete(
            protocol: .anthropicMessages,
            baseURL: "http://127.0.0.1:1",
            apiKey: "consumer-key",
            request: request
        )
        check("error", false, "a refused connection produced no error")
    } catch {
        check("error", true)
    }

    do {
        var seen = 0
        for try await _ in unified.stream(
            protocol: .anthropicMessages,
            baseURL: upstream,
            apiKey: "consumer-key",
            request: request
        ) {
            seen += 1
            break // leaving the sequence cancels the underlying session
        }
        check("cancel", seen >= 1, "events=\(seen)")
    } catch {
        check("cancel", false, "\(error)")
    }

    semaphore.signal()
}
semaphore.wait()

if failures > 0 {
    FileHandle.standardError.write("consumer FAILED: \(failures) checks\n".data(using: .utf8)!)
    exit(1)
}
print("consumer passed: 8 checks")