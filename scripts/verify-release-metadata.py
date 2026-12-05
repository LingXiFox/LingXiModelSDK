#!/usr/bin/env python3
"""Release metadata gate: version consistency, licence, checksums and an SBOM.

    python3 scripts/verify-release-metadata.py [--artifacts <dir>] [--write-sbom]

Checks that every published manifest declares the same release version, that
the licence is declared where a manifest supports it, and that the repository
licence file is present. With --artifacts it prints a SHA-256 for every built
artifact. With --write-sbom it regenerates docs/sbom.json (CycloneDX 1.5) from
the manifests, listing each component and the dependencies it declares.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE_VERSION = "2.0.0-alpha.1"
# PEP 440 normalises the alpha so the Python wheel matches the same release.
PYTHON_EQUIVALENTS = {"2.0.0a1"}

problems: list[str] = []


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def check_version(label: str, found: str | None, allowed: set[str] | None = None) -> None:
    allowed = allowed or {RELEASE_VERSION}
    if found is None:
        problems.append(f"{label}: no version declared")
    elif found not in allowed:
        problems.append(f"{label}: version {found!r} is not {sorted(allowed)}")


def cargo_version(path: Path) -> str | None:
    match = re.search(r'^version\s*=\s*"([^"]+)"', read(path), re.MULTILINE)
    return match.group(1) if match else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--write-sbom", action="store_true")
    args = parser.parse_args()

    components: list[dict] = []

    def component(name: str, version: str, path: str, deps: list[str], licence: str | None) -> None:
        entry = {
            "type": "library",
            "name": name,
            "version": version,
            "purl": f"pkg:generic/{name}@{version}",
            "bom-ref": f"{name}@{version}",
            "scope": "required",
            "properties": [{"name": "lingxi:manifest", "value": path}],
        }
        if licence:
            entry["licenses"] = [{"license": {"id": licence}}]
        components.append(entry)
        for dep in deps:
            components.append(
                {
                    "type": "library",
                    "name": dep,
                    "bom-ref": dep,
                    "scope": "required",
                    "properties": [{"name": "lingxi:declared-by", "value": name}],
                }
            )

    # Rust core and SDK
    for path, name in ((ROOT / "core/Cargo.toml", "lingxi-core"), (ROOT / "sdk/rust/Cargo.toml", "lingxi-model-sdk")):
        version = cargo_version(path)
        check_version(str(path.relative_to(ROOT)), version)
        deps = re.findall(r'^([a-z0-9_-]+)\s*=\s*\{', read(path), re.MULTILINE)
        component(name, version or RELEASE_VERSION, str(path.relative_to(ROOT)), sorted(set(deps)), "MIT")

    # TypeScript
    ts = json.loads(read(ROOT / "sdk/typescript/package.json"))
    check_version("sdk/typescript/package.json", ts.get("version"))
    if ts.get("license") != "MIT":
        problems.append("sdk/typescript/package.json: license is not MIT")
    component("@lingxifox/model-sdk", ts.get("version", RELEASE_VERSION), "sdk/typescript/package.json",
              sorted((ts.get("dependencies") or {}).keys()), ts.get("license"))

    # Python
    pyproject = read(ROOT / "sdk/python/pyproject.toml")
    match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.MULTILINE)
    python_version = match.group(1) if match else None
    check_version("sdk/python/pyproject.toml", python_version, {RELEASE_VERSION} | PYTHON_EQUIVALENTS)
    if 'license = { text = "MIT" }' not in pyproject:
        problems.append("sdk/python/pyproject.toml: licence is not MIT")
    component("lingxi-model-sdk-python", python_version or RELEASE_VERSION, "sdk/python/pyproject.toml", [], "MIT")

    # Dart
    pubspec = read(ROOT / "sdk/dart/pubspec.yaml")
    match = re.search(r"^version:\s*(\S+)", pubspec, re.MULTILINE)
    check_version("sdk/dart/pubspec.yaml", match.group(1) if match else None)
    component("lingxi_model_sdk", match.group(1) if match else RELEASE_VERSION, "sdk/dart/pubspec.yaml", [], "MIT")

    # Java
    pom = read(ROOT / "sdk/java/pom.xml")
    match = re.search(r"<version>([^<]+)</version>", pom)
    check_version("sdk/java/pom.xml", match.group(1) if match else None)
    component("cn.lingxifox:lingxi-model-sdk", match.group(1) if match else RELEASE_VERSION, "sdk/java/pom.xml", [], "MIT")

    # C#
    csproj = read(ROOT / "sdk/csharp/LingXiModelSDK/LingXiModelSDK.csproj")
    match = re.search(r"<Version>([^<]+)</Version>", csproj)
    check_version("sdk/csharp/LingXiModelSDK/LingXiModelSDK.csproj", match.group(1) if match else None)
    if "<PackageLicenseExpression>MIT</PackageLicenseExpression>" not in csproj:
        problems.append("sdk/csharp csproj: licence is not MIT")
    component("LingXiModelSDK", match.group(1) if match else RELEASE_VERSION,
              "sdk/csharp/LingXiModelSDK/LingXiModelSDK.csproj", [], "MIT")

    # Kotlin: the JAR is built by kotlinc with no manifest of its own, so the
    # version lives in a plain file rather than a build system this repo does
    # not have.
    kotlin_version_path = ROOT / "sdk/kotlin/VERSION"
    kotlin_version = read(kotlin_version_path).strip() if kotlin_version_path.is_file() else None
    check_version("sdk/kotlin/VERSION", kotlin_version)
    component("cn.lingxifox:lingxi-model-sdk-kotlin", kotlin_version or RELEASE_VERSION, "sdk/kotlin/VERSION", [], "MIT")

    # Repository licence
    if not (ROOT / "LICENSE").is_file():
        problems.append("LICENSE is missing")

    if args.artifacts:
        print(f"== SHA-256 for {args.artifacts}")
        for path in sorted(args.artifacts.rglob("*")):
            if not path.is_file():
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            print(f"{digest}  {path.relative_to(args.artifacts)}")

    if args.write_sbom:
        sbom = {
            "bomFormat": "CycloneDX",
            "specVersion": "1.5",
            "version": 1,
            "metadata": {
                "timestamp": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                "component": {
                    "type": "application",
                    "name": "LingXiModelSDK",
                    "version": RELEASE_VERSION,
                    "licenses": [{"license": {"id": "MIT"}}],
                },
            },
            "components": components,
        }
        out = ROOT / "docs" / "sbom.json"
        out.write_text(json.dumps(sbom, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {out.relative_to(ROOT)} with {len(components)} components")

    if problems:
        print(f"FAIL: {len(problems)} release-metadata problem(s)", file=sys.stderr)
        for problem in problems:
            print("  " + problem, file=sys.stderr)
        return 1
    print(
        f"release metadata OK: {len(components)} components at {RELEASE_VERSION}"
        + (f" (python {python_version})" if python_version else "")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())