"""Secret redaction applied to every exported text before it touches git.

Hard-coded credentials in server actions are common (API keys for carriers,
OpenAI, webhooks). They must never reach a remote, public or not.
"""
from __future__ import annotations

import re

MASK = "***REDACTED***"

# Token shapes that are secrets on their own.
_TOKEN_PATTERNS = [
    re.compile(r"sk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}"),        # OpenAI / Anthropic
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),                    # GitHub
    re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),                              # AWS access key id
    re.compile(r"xox[abprs]-[A-Za-z0-9\-]{10,}"),                 # Slack
    re.compile(r"AIza[0-9A-Za-z_\-]{35}"),                        # Google API key
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----"),
]

# name = "value" style assignments / dict entries / XML attributes.
_ASSIGN = re.compile(
    r"""(?ix)
    (?P<name>[\w\-]*(?:api[_\-]?key|apikey|secret|token|password|passwd|pwd|auth[_\-]?key|client[_\-]?secret)[\w\-]*)
    (?P<sep>['"]?\s*[:=]\s*)
    (?P<q>['"])(?P<val>[^'"\n]{8,})(?P=q)
    """)

_BEARER = re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._\-]{16,})")
_URL_CRED = re.compile(r"(?i)(https?://[^/\s:@'\"]+:)([^@\s'\"]{4,})(@)")


def redact(text: str) -> tuple[str, int]:
    """Return (redacted_text, number_of_redactions)."""
    if not text:
        return text, 0
    count = 0

    def _sub(pattern, repl, s):
        nonlocal count
        s, n = pattern.subn(repl, s)
        count += n
        return s

    for p in _TOKEN_PATTERNS:
        text = _sub(p, MASK, text)

    def _assign(m):
        val = m.group("val")
        if val == MASK or val.startswith(("env[", "self.", "record.")):
            return m.group(0)
        return f"{m.group('name')}{m.group('sep')}{m.group('q')}{MASK}{m.group('q')}"

    new, n = _ASSIGN.subn(_assign, text)
    # subn counts unchanged matches too; recount real changes
    count += sum(1 for a, b in zip(_ASSIGN.findall(text), _ASSIGN.findall(new)) if a != b)
    text = new
    text = _sub(_BEARER, lambda m: m.group(1) + MASK, text)
    text = _sub(_URL_CRED, lambda m: m.group(1) + MASK + m.group(3), text)
    return text, count
