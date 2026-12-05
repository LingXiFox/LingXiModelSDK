#include "lingxi/core.hpp"
#include "lingxi/json.hpp"

#include <fstream>
#include <iostream>
#include <sstream>
#include <string>

// Executes replay jobs through the C++ C-ABI facade.
int main(int argc, char** argv) {
    if (argc < 2) {
        std::cerr << "usage: dump <jobs.json>\n";
        return 2;
    }
    std::ifstream input(argv[1]);
    std::stringstream buffer;
    buffer << input.rdbuf();
    lingxi::json::Value document;
    try {
        document = lingxi::json::Value::parse(buffer.str());
    } catch (const std::exception& error) {
        std::cerr << "parse jobs: " << error.what() << "\n";
        return 2;
    }

    const lingxi::json::Value* jobs = document.find("jobs");
    if (jobs == nullptr || !jobs->is_array()) {
        std::cerr << "jobs.json has no jobs array\n";
        return 2;
    }

    lingxi::json::Array results;
    for (const lingxi::json::Value& job : jobs->array()) {
        const lingxi::json::Value* id = job.find("id");
        const lingxi::json::Value* protocol = job.find("protocol");
        const lingxi::json::Value* kind = job.find("kind");
        const lingxi::json::Value* payload = job.find("payload");
        lingxi::json::Object entry;
        entry.emplace_back("id", id != nullptr ? *id : lingxi::json::Value());
        try {
            lingxi::json::Value value;
            if (kind->string() == "normalize") {
                value = lingxi::Core::normalize_response(protocol->string(), *payload);
            } else if (kind->string() == "translate") {
                value = lingxi::Core::translate_request(protocol->string(), *payload);
            } else if (kind->string() == "stream") {
                value = lingxi::Core::normalize_stream_events(protocol->string(), *payload);
            } else {
                throw std::runtime_error("unknown job kind " + kind->string());
            }
            entry.emplace_back("ok", lingxi::json::Value(true));
            entry.emplace_back("value", value);
        } catch (const std::exception& error) {
            entry.emplace_back("ok", lingxi::json::Value(false));
            entry.emplace_back("error", lingxi::json::Value(std::string(error.what())));
        }
        results.emplace_back(entry);
    }

    lingxi::json::Object out;
    out.emplace_back("results", lingxi::json::Value(results));
    std::cout << lingxi::json::Value(out).dump();
    return 0;
}
