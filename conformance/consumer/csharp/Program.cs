using System.Text.Json;
using LingXiModelSDK;
using LingXiModelSDK.Catalog;
using LingXiModelSDK.Core;
using LingXiModelSDK.Lmp;
using LingXiModelSDK.Native;
using LingXiModelSDK.Registry;
using LingXiModelSDK.Unified;

// Distribution consumer for the published NuGet package. Public API only.
var failures = 0;
void Check(string name, bool ok, string detail = "")
{
    if (ok) Console.WriteLine($"PASS {name}");
    else { failures++; Console.WriteLine($"FAIL {name}: {detail}"); }
}

var upstream = Environment.GetEnvironmentVariable("LINGXI_CONSUMER_UPSTREAM") ?? "";
var catalogPath = Environment.GetEnvironmentVariable("LINGXI_CONSUMER_CATALOG") ?? "";
var registryPath = Environment.GetEnvironmentVariable("LINGXI_CONSUMER_REGISTRY") ?? "";
const string protocol = "anthropic_messages";

try
{
    var catalog = ModelCatalog.Decode(File.ReadAllText(catalogPath));
    Check("catalog", catalog.Providers.Count == 3, $"providers={catalog.Providers.Count}");
}
catch (Exception error) { Check("catalog", false, error.ToString()); }

try
{
    var registry = ProviderRegistry.FromJson(File.ReadAllText(registryPath));
    var endpoint = registry.ResolveEndpoint("anthropic", protocol);
    Check("registry", registry.Count >= 300 && endpoint.StartsWith("https://"),
        $"providers={registry.Count} base={endpoint}");
}
catch (Exception error) { Check("registry", false, error.ToString()); }

using var native = new NativeClient();
try
{
    var prepared = native.Prepare(new NativeRequest
    {
        Protocol = protocol,
        BaseUrl = upstream,
        ApiKey = "consumer-key",
        AllowInsecureHttp = true,
        Payload = JsonDocument.Parse(
            "{\"model\":\"claude-opus-5-5\",\"messages\":[{\"role\":\"user\",\"content\":\"hello\"}],\"max_tokens\":64}"
        ).RootElement,
    });
    using var document = await native.PostJsonAsync(prepared.Url, prepared.Headers, prepared.Body, true);
    var content = document.RootElement.TryGetProperty("content", out var value) && value.ValueKind == JsonValueKind.Array;
    Check("native", content, $"body={document.RootElement}");
}
catch (Exception error) { Check("native", false, error.ToString()); }

using var unified = new UnifiedClient(native);
var request = new LmpRequest
{
    Model = "claude-opus-5-5",
    MaxTokens = 64,
    Messages = new[] { LmpMessage.User("hello") },
};

LmpResponse? response = null;
try
{
    response = await unified.CompleteAsync(protocol, upstream, "consumer-key", request);
    Check("unified", response.Content.Count > 0, $"content={response.Content.Count}");
}
catch (Exception error) { Check("unified", false, error.ToString()); }

try
{
    var events = await unified.StreamAllAsync(protocol, upstream, "consumer-key", request);
    var last = events.Count > 0 ? events[^1].Type : "";
    Check("stream", events.Count > 1 && last == "message_end", $"events={events.Count} last={last}");
}
catch (Exception error) { Check("stream", false, error.ToString()); }

try
{
    var call = response?.Content.OfType<LmpToolCallBlock>().FirstOrDefault();
    Check("tool_call", call is not null && !string.IsNullOrEmpty(call.Id) && !string.IsNullOrEmpty(call.Name),
        $"call={call}");
}
catch (Exception error) { Check("tool_call", false, error.ToString()); }

try
{
    await unified.CompleteAsync(protocol, "http://127.0.0.1:1", "consumer-key", request);
    Check("error", false, "a refused connection produced no error");
}
catch (Exception) { Check("error", true); }

try
{
    var seen = 0;
    await foreach (var _ in unified.StreamAsync(protocol, upstream, "consumer-key", request))
    {
        seen++;
        break; // leaving the sequence cancels the session
    }
    Check("cancel", seen >= 1, $"events={seen}");
}
catch (Exception error) { Check("cancel", false, error.ToString()); }

if (failures > 0)
{
    Console.Error.WriteLine($"consumer FAILED: {failures} checks");
    return 1;
}
Console.WriteLine("consumer passed: 8 checks");
return 0;
