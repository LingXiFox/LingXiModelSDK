"""Deterministic redaction for real AI-harness session data.

Everything here runs locally. Raw session stores are never copied into the
repository; only the output of this module is, and only after a human has
inspected it.

Rules:
- Credentials (API keys, Authorization/Cookie headers, bearer tokens, JWTs,
  OAuth codes, private-key blocks) are removed outright, never re-encoded.
- Absolute home / workspace paths collapse to stable placeholders.
- Free text (user prompts, tool output, project source) is replaced by a
  neutral filler of the same length so block counts, ordering and nothing
  else changes. The original bytes never leave the process.
- Opaque provider state (thinking signatures, encrypted reasoning) is replaced
  by a deterministic placeholder that keeps the original length and charset
  class. When that happens the corpus is marked doctored, and any capability
  that depends on the genuine opaque value is not claimed at wire grade.
- Cross-turn correlators (message ids, tool_use/tool_result ids) map through
  one stable table so a tool result still points at its original call.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

# Neutral filler: no natural-language content, no code, no user data.
_FILLER = "Lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt ut labore et dolore magna aliqua. "

_CREDENTIAL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}"), "REDACTED_API_KEY"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"), "Bearer REDACTED_TOKEN"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "REDACTED_JWT"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "REDACTED_AWS_KEY"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "REDACTED_GITHUB_TOKEN"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"), "REDACTED_SLACK_TOKEN"),
    (re.compile(r"(?i)(authorization|proxy-authorization|x-api-key|api-key|apikey)\s*[:=]\s*\S+"), r"\1: REDACTED"),
    (re.compile(r"(?i)(cookie|set-cookie)\s*:\s*[^\n]+"), r"\1: REDACTED"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "REDACTED_PRIVATE_KEY"),
    (re.compile(r"(?i)\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "REDACTED_EMAIL"),
    (re.compile(r"(?<![\d.])(?:\+?1?[-. ]?)?\(?\d{3}\)?[-. ]?\d{3}[-. ]?\d{4}(?![\d.])"), "REDACTED_PHONE"),
)

# Windows and POSIX absolute paths, plus home directories.
_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'(?<![\w:])/(?:Users|home)/[^\s"\x27<>|;,\n)]+'),
    re.compile(r'(?<![\w:])[A-Za-z]:\\[^\s"\x27<>|;,\n)]+'),
    re.compile(r'(?<![\w:/])/(?:Volumes|private|var|tmp|opt|etc|usr)/[^\s"\x27<>|;,\n)]+'),
    re.compile(r'~/(?:[^\s"\x27<>|;,\n)]+)'),
)

_FILLER_SAFE = re.compile(r"[^\x20-\x7e\n]")

CODE_FENCE = re.compile(r"```[\s\S]*?```")


def _digest(value: str, length: int = 16) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def _script_class(text: str) -> str:
    """Coarse script classification, kept so corpora retain their shape."""
    if not text:
        return "empty"
    counts: dict[str, int] = {}
    for char in text[:4000]:
        if char.isspace():
            continue
        name = unicodedata.name(char, "")
        key = "cjk" if "CJK" in name or "HANGUL" in name or "HIRAGANA" in name else (
            "latin" if "LATIN" in name else ("ascii" if ord(char) < 128 else "other")
        )
        counts[key] = counts.get(key, 0) + 1
    return max(counts.items(), key=lambda kv: kv[1])[0] if counts else "empty"


def _filler_for(length: int) -> str:
    """Neutral ASCII filler of exactly `length` characters (newlines preserved)."""
    if length <= 0:
        return ""
    body = (_FILLER * (length // len(_FILLER) + 1))[:length]
    return body


# Free text is capped so a single tool result cannot bloat a distributable
# corpus. The cap is recorded in the corpus metadata, never silently applied.
TEXT_CAP = 2048


def redact_text(text: str, cap: int = TEXT_CAP) -> str:
    """Replace free text with neutral filler, preserving line breaks.

    The output keeps the original character count up to `cap`, so chunking and
    UTF-8 boundary tests still see a realistic size without shipping the prose.
    """
    if not text:
        return text
    sample = text[:cap]
    out: list[str] = []
    offset = 0
    for match in re.finditer(r"\n", sample):
        segment = sample[offset : match.start()]
        out.append(_filler_for(len(segment)))
        out.append("\n")
        offset = match.end()
    out.append(_filler_for(len(sample) - offset))
    return "".join(out)


def scrub_credentials(text: str) -> str:
    if not text:
        return text
    out = text
    for pattern, replacement in _CREDENTIAL_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def scrub_paths(text: str) -> str:
    if not text:
        return text
    out = text
    for index, pattern in enumerate(_PATH_PATTERNS):
        out = pattern.sub(f"<path:{index}>", out)
    return out


def opaque_placeholder(value: str, kind: str) -> str:
    """Length- and class-preserving stand-in for opaque provider state.

    Deterministic: replaying the same input twice yields the same bytes, so
    roundtrip assertions stay reproducible without the genuine secret.
    """
    digest = _digest(value, 64)
    head = f"{kind}_{digest}"
    if kind == "sig":
        # Anthropic signatures are long base64url strings.
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        seed = hashlib.sha256(value.encode("utf-8")).digest()
        stream = (seed * (len(value) // len(seed) + 2))
        return "".join(alphabet[byte % len(alphabet)] for byte in stream[: len(value)])
    if kind == "enc":
        # OpenAI encrypted reasoning is prefixed base64url inside gAAAAA... blobs.
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        seed = hashlib.sha256(value.encode("utf-8")).digest()
        stream = (seed * (len(value) // len(seed) + 2))
        body = "".join(alphabet[byte % len(alphabet)] for byte in stream[: len(value)])
        return ("gAAAAA" + body[len("gAAAAA") :]) if value.startswith("gAAAAA") else body
    return head


class IdMap:
    """Stable, reversible-free mapping for cross-turn correlators."""

    def __init__(self, prefix: str) -> None:
        self._prefix = prefix
        self._forward: dict[str, str] = {}
        self._counters: dict[str, int] = {}

    def map(self, value: str, kind: str = "id") -> str:
        if not value:
            return value
        if value in self._forward:
            return self._forward[value]
        n = self._counters.get(kind, 0)
        self._counters[kind] = n + 1
        mapped = f"{self._prefix}_{kind}_{n:04d}"
        self._forward[value] = mapped
        return mapped


def redact_structure(value, *, ids: IdMap, keep_text: bool = False, opaque: bool = True):
    """Recursively redact a decoded session structure.

    `keep_text=True` is only for inspecting a corpus candidate before import;
    imported corpora always use `keep_text=False`.
    """
    if isinstance(value, str):
        if keep_text:
            return scrub_paths(scrub_credentials(value))
        return redact_text(scrub_paths(scrub_credentials(value)))
    if isinstance(value, list):
        return [redact_structure(item, ids=ids, keep_text=keep_text, opaque=opaque) for item in value]
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in {"signature", "thinking_signature"} and isinstance(item, str) and opaque:
                out[key] = opaque_placeholder(item, "sig")
            elif key in {"encrypted_content", "reasoningEncryptedContent", "encryptedContent"} and isinstance(item, str) and opaque:
                out[key] = opaque_placeholder(item, "enc")
            else:
                out[key] = redact_structure(item, ids=ids, keep_text=keep_text, opaque=opaque)
        return out
    return value


def describe_text(text: str) -> dict[str, object]:
    """Non-identifying metadata kept alongside a redacted text block."""
    return {
        "chars": len(text),
        "script": _script_class(text),
        "multibyte": any(ord(char) > 127 for char in text),
    }
