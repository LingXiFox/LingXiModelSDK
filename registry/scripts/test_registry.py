import json
import unittest
from pathlib import Path

from classify_catalog import build_registry

ROOT = Path(__file__).resolve().parents[1]


class RegistryTests(unittest.TestCase):
    def test_committed_registry_invariants(self) -> None:
        reg_path = ROOT / "registry.json"
        self.assertTrue(reg_path.exists(), "registry/registry.json missing")
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
        self.assertEqual(reg["schemaVersion"], "1.0")
        providers = reg["providers"]
        self.assertGreaterEqual(len(providers), 300)

        summary = reg["summary"]
        self.assertEqual(summary["totalProviders"], len(providers))
        self.assertEqual(summary["live_verified"], 0)
        self.assertEqual(summary["full_support"], 0)

        # Replay tiers must exist and must be backed by a corpus in the index.
        index_path = ROOT.parent / "conformance" / "replay" / "index.json"
        corpora = {}
        if index_path.exists():
            corpora = {
                entry["id"]: entry
                for entry in json.loads(index_path.read_text(encoding="utf-8"))["entries"]
            }
        replay_providers = [
            pid
            for pid, entry in providers.items()
            if entry["verificationStatus"] in {"session_replay_verified", "replay_verified"}
        ]
        self.assertTrue(replay_providers, "no provider carries a replay tier")

        for pid, entry in providers.items():
            self.assertEqual(entry["id"], pid)
            status = entry["verificationStatus"]
            if status == "discovered":
                self.assertEqual(entry["protocols"], [], f"discovered provider {pid} must not infer protocols")
                continue
            if status == "compatible":
                continue  # declarative only: no test evidence exists yet
            self.assertTrue(entry["verificationEvidence"], f"{status} provider {pid} missing evidence")
            if status not in {"session_replay_verified", "replay_verified"}:
                self.assertFalse(
                    entry.get("replayEvidence"),
                    f"{pid} carries replay evidence without a replay tier",
                )
                continue

            # A replay tier is per protocol and must never be inherited by a
            # sibling protocol or by another OpenAI-compatible provider.
            replay = entry.get("replayEvidence") or []
            self.assertTrue(replay, f"{pid} has a replay tier but no replayEvidence")
            levels = {item["protocol"]: item["level"] for item in replay}
            for item in replay:
                self.assertEqual(levels[item["protocol"]], item["level"])
                self.assertIn(item["protocol"], entry["protocols"])
                self.assertIn(item["corpus"], corpora, f"{pid} cites an unknown corpus")
                self.assertEqual(
                    corpora[item["corpus"]]["sha256"],
                    item["corpusSha256"],
                    f"{pid} corpus hash is stale; re-import or update the evidence",
                )
                self.assertEqual(corpora[item["corpus"]]["evidenceClass"], item["evidenceClass"])
                if item["level"] == "replay_verified":
                    self.assertEqual(item["evidenceClass"], "wire_replay")
                    self.assertEqual(item["completeness"]["response"], "exact")
                else:
                    self.assertEqual(item["evidenceClass"], "session_replay")
            # Every protocol that is not replay-verified keeps a lower tier.
            for protocol in entry["protocols"]:
                if protocol not in levels:
                    self.assertIn(
                        protocol,
                        {item["protocol"] for item in entry["verificationEvidence"]},
                        f"{pid} protocol {protocol} has no evidence at all",
                    )

    def test_classifier_never_infers_protocols_from_npm(self) -> None:
        tmp_catalog = ROOT / "scripts" / "_tmp_test_catalog.json"
        try:
            tmp_catalog.write_text(
                json.dumps(
                    {
                        "mystery-vendor": {
                            "name": "Mystery",
                            "npm": "@ai-sdk/openai-compatible",
                            "api": "https://mystery.example/v1",
                            "env": ["MYSTERY_KEY"],
                            "models": {"m1": {"name": "M1"}},
                        }
                    }
                ),
                encoding="utf-8",
            )
            reg = build_registry(ROOT / "curated", tmp_catalog, generated_at="2026-11-24T00:00:00Z")
            entry = reg["providers"]["mystery-vendor"]
            self.assertEqual(entry["verificationStatus"], "discovered")
            self.assertEqual(entry["protocols"], [])
            self.assertEqual(entry["discoveryHints"]["upstreamNpm"], "@ai-sdk/openai-compatible")
        finally:
            if tmp_catalog.exists():
                tmp_catalog.unlink()


if __name__ == "__main__":
    unittest.main()
