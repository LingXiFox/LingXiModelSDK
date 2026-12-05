// Distribution consumer for the CMake package. Public API only.
//
// The SDK ships no HTTP client by design, so the consumer injects a minimal
// loopback transport: this is exactly the seam a host application fills.

#include "lingxi/catalog.hpp"
#include "lingxi/core.hpp"
#include "lingxi/http.hpp"
#include "lingxi/json.hpp"
#include "lingxi/native.hpp"
#include "lingxi/registry.hpp"
#include "lingxi/stream.hpp"
#include "lingxi/unified.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cstdlib>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>

namespace {

int failures = 0;

void check(const std::string& name, bool ok, const std::string& detail = "") {
    if (ok) {
        std::cout << "PASS " << name << "\n";
    } else {
        ++failures;
        std::cout << "FAIL " << name << ": " << detail << "\n";
    }
}

std::string read_file(const std::string& path) {
    std::ifstream input(path);
    std::stringstream buffer;
    buffer << input.rdbuf();
    return buffer.str();
}

std::string env(const char* name) {
    const char* value = std::getenv(name);
    return value == nullptr ? std::string() : std::string(value);
}

// Minimal HTTP/1.1 POST against a loopback upstream.
lingxi::HttpReply transport(
    const std::string& url,
    const std::map<std::string, std::string>& headers,
    const std::string& body,
    std::chrono::milliseconds) {
    const std::string prefix = "http://";
    if (url.rfind(prefix, 0) != 0) {
        throw std::runtime_error("only loopback http is supported by this consumer");
    }
    std::string rest = url.substr(prefix.size());
    const std::size_t slash = rest.find('/');
    std::string authority = slash == std::string::npos ? rest : rest.substr(0, slash);
    std::string path = slash == std::string::npos ? "/" : rest.substr(slash);
    const std::size_t colon = authority.find(':');
    std::string host = authority.substr(0, colon);
    int port = colon == std::string::npos ? 80 : std::stoi(authority.substr(colon + 1));

    int sock = ::socket(AF_INET, SOCK_STREAM, 0);
    if (sock < 0) throw std::runtime_error("socket failed");
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(static_cast<uint16_t>(port));
    ::inet_pton(AF_INET, host.c_str(), &addr.sin_addr);
    if (::connect(sock, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
        ::close(sock);
        throw std::runtime_error("connect failed");
    }

    std::ostringstream request;
    request << "POST " << path << " HTTP/1.1\r\n";
    request << "Host: " << authority << "\r\n";
    request << "Content-Type: application/json\r\n";
    request << "Accept: application/json, text/event-stream\r\n";
    for (const auto& entry : headers) {
        request << entry.first << ": " << entry.second << "\r\n";
    }
    request << "Content-Length: " << body.size() << "\r\n";
    request << "Connection: close\r\n\r\n";
    request << body;
    const std::string payload = request.str();
    if (::send(sock, payload.data(), payload.size(), 0) < 0) {
        ::close(sock);
        throw std::runtime_error("send failed");
    }

    std::string raw;
    char chunk[8192];
    ssize_t read = 0;
    while ((read = ::recv(sock, chunk, sizeof(chunk), 0)) > 0) {
        raw.append(chunk, static_cast<std::size_t>(read));
    }
    ::close(sock);

    lingxi::HttpReply reply;
    const std::size_t header_end = raw.find("\r\n\r\n");
    if (header_end == std::string::npos) throw std::runtime_error("malformed response");
    const std::string head = raw.substr(0, header_end);
    reply.body = raw.substr(header_end + 4);
    const std::size_t status_end = head.find("\r\n");
    const std::string status_line = head.substr(0, status_end);
    const std::size_t first_space = status_line.find(' ');
    reply.status_code = first_space == std::string::npos
        ? 0
        : std::stoi(status_line.substr(first_space + 1, 3));
    return reply;
}

}  // namespace

int main() {
    const std::string upstream = env("LINGXI_CONSUMER_UPSTREAM");
    const std::string catalog_path = env("LINGXI_CONSUMER_CATALOG");
    const std::string registry_path = env("LINGXI_CONSUMER_REGISTRY");
    const std::string protocol = "anthropic_messages";

    try {
        auto catalog = lingxi::catalog::ModelCatalog::decode(read_file(catalog_path));
        check("catalog", catalog.providers().size() == 3,
              "providers=" + std::to_string(catalog.providers().size()));
    } catch (const std::exception& error) {
        check("catalog", false, error.what());
    }

    try {
        auto resolved = lingxi::registry::resolve_endpoint(read_file(registry_path), "anthropic", protocol);
        check("registry", resolved.endpoint.rfind("https://", 0) == 0, "base=" + resolved.endpoint);
    } catch (const std::exception& error) {
        check("registry", false, error.what());
    }

    lingxi::NativeClient native(transport);
    lingxi::native::PrepareOptions options;
    options.allow_insecure_http = true;

    try {
        lingxi::json::Value payload(lingxi::json::Object{});
        payload.set("model", lingxi::json::Value("claude-opus-5-5"));
        lingxi::json::Array messages;
        lingxi::json::Value message(lingxi::json::Object{});
        message.set("role", lingxi::json::Value("user"));
        message.set("content", lingxi::json::Value("hello"));
        messages.push_back(message);
        payload.set("messages", lingxi::json::Value(messages));
        payload.set("max_tokens", lingxi::json::Value(64));
        auto raw = native.post(protocol, upstream, std::string("consumer-key"),
                               std::string("claude-opus-5-5"), payload, options);
        const lingxi::json::Value* content = raw.find("content");
        check("native", content != nullptr && content->is_array() && !content->array().empty(),
              "content missing");
    } catch (const std::exception& error) {
        check("native", false, error.what());
    }

    lingxi::json::Value request(lingxi::json::Object{});
    request.set("model", lingxi::json::Value("claude-opus-5-5"));
    request.set("maxTokens", lingxi::json::Value(64));
    lingxi::json::Array history;
    lingxi::json::Value turn(lingxi::json::Object{});
    turn.set("role", lingxi::json::Value("user"));
    lingxi::json::Array blocks;
    lingxi::json::Value block(lingxi::json::Object{});
    block.set("type", lingxi::json::Value("text"));
    block.set("text", lingxi::json::Value("hello"));
    blocks.push_back(block);
    turn.set("content", lingxi::json::Value(blocks));
    history.push_back(turn);
    request.set("messages", lingxi::json::Value(history));

    lingxi::json::Value unified_response;
    try {
        auto prepared = lingxi::unified::prepare(protocol, upstream, std::string("consumer-key"),
                                                 std::string("claude-opus-5-5"), request, options);
        auto reply = transport(prepared.target.url, prepared.target.headers,
                               prepared.target.body.dump(), std::chrono::milliseconds(60000));
        if (reply.status_code < 200 || reply.status_code > 299) {
            throw std::runtime_error("upstream HTTP " + std::to_string(reply.status_code));
        }
        unified_response = lingxi::unified::normalize_response(
            protocol, lingxi::json::Value::parse(reply.body));
        const lingxi::json::Value* content = unified_response.find("content");
        check("unified", content != nullptr && content->is_array() && !content->array().empty(),
              "content missing");
    } catch (const std::exception& error) {
        check("unified", false, error.what());
    }

    try {
        lingxi::json::Value open_request(lingxi::json::Object{});
        open_request.set("protocol", lingxi::json::Value(protocol));
        open_request.set("baseUrl", lingxi::json::Value(upstream));
        open_request.set("apiKey", lingxi::json::Value("consumer-key"));
        open_request.set("payload", request);
        open_request.set("unified", lingxi::json::Value(true));
        open_request.set("allowInsecureHttp", lingxi::json::Value(true));
        auto session = lingxi::StreamSession::open(open_request);
        std::vector<lingxi::json::Value> events;
        while (auto event = session.next(60000)) {
            events.push_back(*event);
        }
        const lingxi::json::Value* last = events.empty() ? nullptr : &events.back();
        const std::string type = last != nullptr && last->find("type") != nullptr
            ? last->find("type")->string() : "";
        check("stream", events.size() > 1 && type == "message_end",
              "events=" + std::to_string(events.size()) + " last=" + type);
    } catch (const std::exception& error) {
        check("stream", false, error.what());
    }

    try {
        const lingxi::json::Value* content = unified_response.find("content");
        bool found = false;
        if (content != nullptr && content->is_array()) {
            for (const auto& block : content->array()) {
                const lingxi::json::Value* type = block.find("type");
                if (type != nullptr && type->is_string() && type->string() == "tool_call") {
                    const lingxi::json::Value* id = block.find("id");
                    const lingxi::json::Value* name = block.find("name");
                    found = id != nullptr && name != nullptr && id->is_string() && !id->string().empty();
                    break;
                }
            }
        }
        check("tool_call", found, "no tool_call block");
    } catch (const std::exception& error) {
        check("tool_call", false, error.what());
    }

    try {
        lingxi::native::PrepareOptions refused = options;
        auto target = lingxi::native::prepare(protocol, "http://127.0.0.1:1", std::string("k"),
                                              std::string("m"), lingxi::json::Value(lingxi::json::Object{}),
                                              refused);
        transport(target.url, target.headers, target.body.dump(), std::chrono::milliseconds(2000));
        check("error", false, "a refused connection produced no error");
    } catch (const std::exception&) {
        check("error", true);
    }

    try {
        lingxi::json::Value open_request(lingxi::json::Object{});
        open_request.set("protocol", lingxi::json::Value(protocol));
        open_request.set("baseUrl", lingxi::json::Value(upstream));
        open_request.set("apiKey", lingxi::json::Value("consumer-key"));
        open_request.set("payload", request);
        open_request.set("unified", lingxi::json::Value(true));
        open_request.set("allowInsecureHttp", lingxi::json::Value(true));
        auto session = lingxi::StreamSession::open(open_request);
        const bool seen = session.next(60000).has_value();
        session.cancel();
        session.close();
        check("cancel", seen, "no event before cancel");
    } catch (const std::exception& error) {
        check("cancel", false, error.what());
    }

    if (failures > 0) {
        std::cerr << "consumer FAILED: " << failures << " checks\n";
        return 1;
    }
    std::cout << "consumer passed: 8 checks\n";
    return 0;
}