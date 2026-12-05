"""Distribution consumer for the published Python wheel.

Installed into a fresh virtualenv and driven through the public entry points
only. Every check prints PASS or FAIL.
"""

from __future__ import annotations

import json
import os
import sys

from lingxi_model_sdk import LingXiModelCatalog
from lingxi_model_sdk.native import NativeClient, NativeRequestConfig
from lingxi_model_sdk.registry import ProviderRegistry
from lingxi_model_sdk.unified import UnifiedClient

UPSTREAM = os.environ.get("LINGXI_CONSUMER_UPSTREAM", "")
CATALOG = os.environ.get("LINGXI_CONSUMER_CATALOG", "")
REGISTRY = os.environ.get("LINGXI_CONSUMER_REGISTRY", "")

results: list[tuple[str, bool, str | None]] = []


def check(name: str, ok: bool, detail: str | None = None) -> None:
    results.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f": {detail or ''}"))


def lmp_request() -> dict:
    return {
        "model": "claude-opus-5-5",
        "messages": [{"role": "user", "content": [{"type": "text", "text": "hello"}]}],
        "maxTokens": 64,
    }


def native_config(base_url: str) -> NativeRequestConfig:
    return NativeRequestConfig(base_url=base_url, api_key="consumer-key", allow_insecure_http=True)


def main() -> int:
    try:
        catalog = LingXiModelCatalog.decoded(open(CATALOG, "rb").read())
        found = catalog.model("prov10/gpt-5")
        check(
            "catalog",
            catalog.total_models == 5 and found is not None,
            f"models={catalog.total_models} found={found}",
        )
    except Exception as error:  # noqa: BLE001 - reported, never swallowed
        check("catalog", False, f"{type(error).__name__}: {error}")

    try:
        registry = ProviderRegistry.from_json(open(REGISTRY, encoding="utf-8").read())
        _, base_url = registry.resolve_endpoint("anthropic", "anthropic_messages")
        check(
            "registry",
            len(registry) >= 300 and base_url.startswith("https://"),
            f"providers={len(registry)} base={base_url}",
        )
    except Exception as error:  # noqa: BLE001
        check("registry", False, f"{type(error).__name__}: {error}")

    native = NativeClient()
    unified = UnifiedClient()

    try:
        cfg = native_config(UPSTREAM)
        target = native.prepare(
            "anthropic_messages",
            cfg,
            "claude-opus-5-5",
            {
                "model": "claude-opus-5-5",
                "messages": [{"role": "user", "content": "hello"}],
                "max_tokens": 64,
            },
        )
        body = native.post_json(
            target.url,
            target.headers,
            target.body,
            timeout=cfg.timeout,
            allow_insecure_http=cfg.allow_insecure_http,
        )
        check(
            "native",
            isinstance(body.get("content"), list) and bool(body["content"]),
            f"content={json.dumps(body.get('content'))[:120]}",
        )
    except Exception as error:  # noqa: BLE001
        check("native", False, f"{type(error).__name__}: {error}")

    unified_response = None
    try:
        unified_response = unified.complete(
            "anthropic_messages", UPSTREAM, "consumer-key", lmp_request(), native_config(UPSTREAM)
        )
        check(
            "unified",
            bool(unified_response.get("content")),
            f"content={json.dumps(unified_response.get('content'))[:120]}",
        )
    except Exception as error:  # noqa: BLE001
        check("unified", False, f"{type(error).__name__}: {error}")

    try:
        events = unified.stream_all(
            "anthropic_messages", UPSTREAM, "consumer-key", lmp_request(), native_config(UPSTREAM)
        )
        last = events[-1] if events else {}
        check(
            "stream",
            len(events) > 1 and last.get("type") == "message_end",
            f"events={len(events)} last={last.get('type')}",
        )
    except Exception as error:  # noqa: BLE001
        check("stream", False, f"{type(error).__name__}: {error}")

    try:
        blocks = (unified_response or {}).get("content") or []
        call = next((block for block in blocks if block.get("type") == "tool_call"), None)
        check(
            "tool_call",
            bool(call and call.get("id") and call.get("name") and "arguments" in call),
            f"call={json.dumps(call)[:160]}",
        )
    except Exception as error:  # noqa: BLE001
        check("tool_call", False, f"{type(error).__name__}: {error}")

    try:
        refused = native_config("http://127.0.0.1:1")
        target = native.prepare(
            "anthropic_messages", refused, "m", {"model": "m", "messages": []}
        )
        native.post_json(
            target.url,
            target.headers,
            target.body,
            timeout=2.0,
            allow_insecure_http=True,
        )
        check("error", False, "a refused connection produced no error")
    except Exception:  # noqa: BLE001 - any error is the expected outcome
        check("error", True)

    try:
        stream = unified.stream(
            "anthropic_messages", UPSTREAM, "consumer-key", lmp_request(), native_config(UPSTREAM)
        )
        seen = 0
        try:
            for _ in stream:
                seen += 1
                if seen >= 1:
                    stream.cancel()
                    break
        finally:
            stream.close()
        check("cancel", seen >= 1, f"events={seen}")
    except Exception as error:  # noqa: BLE001
        check("cancel", False, f"{type(error).__name__}: {error}")

    failed = [name for name, ok, _ in results if not ok]
    if failed:
        print(f"consumer FAILED: {len(failed)} of {len(results)} checks", file=sys.stderr)
        return 1
    print(f"consumer passed: {len(results)} checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())