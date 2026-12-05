using System.Text.Json;
using LingXiModelSDK.Core;

// Executes replay jobs through the C# P/Invoke bridge.
var jobsPath = args[0];
using var document = JsonDocument.Parse(File.ReadAllText(jobsPath));
var jobs = document.RootElement.GetProperty("jobs");
var bridge = CoreBridge.Shared;
var results = new List<object>();

foreach (var job in jobs.EnumerateArray())
{
    var id = job.GetProperty("id").GetString()!;
    var protocol = job.GetProperty("protocol").GetString()!;
    var kind = job.GetProperty("kind").GetString()!;
    var payload = job.GetProperty("payload").GetRawText();
    try
    {
        object value = kind switch
        {
            "normalize" => bridge.NormalizeResponse(protocol, payload),
            "translate" => bridge.TranslateRequest(protocol, payload),
            "stream" => bridge.NormalizeStreamEvents(protocol, payload),
            _ => throw new InvalidOperationException("unknown job kind " + kind),
        };
        results.Add(new Dictionary<string, object?> { ["id"] = id, ["ok"] = true, ["value"] = value });
    }
    catch (Exception error)
    {
        results.Add(new Dictionary<string, object?>
        {
            ["id"] = id,
            ["ok"] = false,
            ["error"] = error.GetType().Name + ": " + error.Message,
        });
    }
}

Console.Write(JsonSerializer.Serialize(new Dictionary<string, object?> { ["results"] = results }));
