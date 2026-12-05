"""Execute replay jobs through the Python binding's ctypes bridge."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "sdk" / "python" / "src"))

from lingxi_model_sdk.ffi_bridge import RustCoreBridge  # noqa: E402


def main() -> None:
    jobs = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["jobs"]
    bridge = RustCoreBridge()
    results = []
    for job in jobs:
        try:
            if job["kind"] == "normalize":
                value = bridge.normalize_response(job["protocol"], job["payload"])
            elif job["kind"] == "translate":
                value = bridge.translate_request(job["protocol"], job["payload"])
            elif job["kind"] == "stream":
                value = bridge.normalize_stream_events(job["protocol"], job["payload"])
            else:
                raise ValueError("unknown job kind " + job["kind"])
            results.append({"id": job["id"], "ok": True, "value": value})
        except Exception as error:  # surfaced by the driver, never swallowed
            results.append({"id": job["id"], "ok": False, "error": f"{type(error).__name__}: {error}"})
    sys.stdout.write(json.dumps({"results": results}))


if __name__ == "__main__":
    main()