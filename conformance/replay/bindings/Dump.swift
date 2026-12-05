import Foundation

// Executes replay jobs through the Swift RustCore bridge.
//
// This file is compiled together with Sources/LingXiNativeProvider/RustCore.swift
// rather than imported as a module, so the replay dumper does not add a product
// to the public package. Build it as main.swift:
//
//   cp Dump.swift /tmp/main.swift
//   swiftc -o dump /tmp/main.swift Sources/LingXiNativeProvider/RustCore.swift
let jobsPath = CommandLine.arguments[1]
guard let data = FileManager.default.contents(atPath: jobsPath),
      let document = try JSONSerialization.jsonObject(with: data) as? [String: Any],
      let jobs = document["jobs"] as? [[String: Any]]
else {
    FileHandle.standardError.write("cannot read jobs file\n".data(using: .utf8)!)
    exit(2)
}

let core = try RustCore.shared()
var results: [[String: Any]] = []

for job in jobs {
    let id = job["id"] as? String ?? ""
    let protocolName = job["protocol"] as? String ?? ""
    let kind = job["kind"] as? String ?? ""
    var entry: [String: Any] = ["id": id]
    do {
        let value: Any
        switch kind {
        case "normalize":
            value = try core.normalizeResponse(protocol: protocolName, raw: job["payload"] as? [String: Any] ?? [:])
        case "translate":
            value = try core.translateRequest(protocol: protocolName, request: job["payload"] as? [String: Any] ?? [:])
        case "stream":
            value = try core.normalizeStreamEvents(protocol: protocolName, events: job["payload"] as? [[String: Any]] ?? [])
        default:
            throw NSError(domain: "replay", code: 1, userInfo: [NSLocalizedDescriptionKey: "unknown job kind \(kind)"])
        }
        entry["ok"] = true
        entry["value"] = value
    } catch {
        entry["ok"] = false
        entry["error"] = "\(error)"
    }
    results.append(entry)
}

let payload = try JSONSerialization.data(withJSONObject: ["results": results])
FileHandle.standardOutput.write(payload)
