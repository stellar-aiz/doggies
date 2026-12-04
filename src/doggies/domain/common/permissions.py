"""Shared Bash classification + ``PermissionPolicy`` implementations.

``domain/common/`` owns the evaluation logic (pure data + regex, no SDK
coupling) while the ``services/llm/backend/`` layer translates a chosen
policy into the provider's own gate mechanism — e.g. ``ClaudeBackend``
adapts ``PermissionPolicy.evaluate_bash`` into a ``HookMatcher`` callback
for ``PreToolUse``.

Why three policy *classes* rather than three boolean flags:

- A class in ``supports_policies = (...)`` is self-describing — adding a
  new policy is one class on the domain side + one entry in each backend's
  tuple. Adding a fourth boolean to ``StageSpec`` requires touching every
  call site.
- The factory's capability check becomes ``type(spec.permission_policy) in
  backend.supports_policies`` — symmetric for every dog, no special-cases.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Literal


PermissionDecision = Literal["allow", "deny"]


_READ_ONLY_COMMANDS = frozenset(
    {
        "awk",
        "basename",
        "cat",
        "command",
        "cut",
        "dirname",
        "du",
        "echo",
        "file",
        "find",
        "grep",
        "head",
        "ls",
        "pwd",
        "readlink",
        "realpath",
        "rg",
        "sed",
        "sort",
        "stat",
        "tail",
        "test",
        "tr",
        "tree",
        "type",
        "uniq",
        "wc",
        "which",
    }
)

_READ_ONLY_GIT_SUBCOMMANDS = frozenset(
    {
        "branch",
        "diff",
        "grep",
        "log",
        "ls-files",
        "rev-parse",
        "show",
        "status",
    }
)

_CONTROL_TOKENS = frozenset({"&&", "||", ";", "|"})
_REDIRECT_TOKENS = frozenset({">", ">>", ">|"})

_DANGEROUS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sudo", re.compile(r"(^|[;&|]\s*)sudo\b", re.IGNORECASE)),
    (
        "rm_recursive_root_or_home",
        re.compile(
            r"\brm\s+.*-(?:[^\s]*r[^\s]*f|[^\s]*f[^\s]*r).*(\s/(?:\s|$)|\s~(?:/|\s|$)|\$HOME\b|\$\{HOME\}\b)",
            re.IGNORECASE,
        ),
    ),
    ("dd_to_device", re.compile(r"\bdd\b.*\bof=/dev/", re.IGNORECASE)),
    ("format_disk", re.compile(r"\b(mkfs(?:\.\w+)?|diskutil\s+(erase|partition))\b", re.IGNORECASE)),
    ("pipe_remote_script", re.compile(r"\b(curl|wget)\b.*\|\s*(sh|bash)\b", re.IGNORECASE)),
    (
        "chmod_777_root_or_home",
        re.compile(
            r"\bchmod\s+(?:-[^\s]+\s+)*777\b.*(\s/(?:\s|$)|\s~(?:/|\s|$)|\$HOME\b|\$\{HOME\}\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "chown_root_or_home",
        re.compile(
            r"\bchown\s+(?:-[^\s]+\s+)*.*(\s/(?:\s|$)|\s~(?:/|\s|$)|\$HOME\b|\$\{HOME\}\b)",
            re.IGNORECASE,
        ),
    ),
)


def _tokenize(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return []


def _segments(tokens: list[str]) -> list[list[str]]:
    segments: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token in _CONTROL_TOKENS:
            if current:
                segments.append(current)
                current = []
            continue
        current.append(token)
    if current:
        segments.append(current)
    return segments


def _has_mutating_redirect(segment: list[str]) -> bool:
    for idx, token in enumerate(segment):
        if token not in _REDIRECT_TOKENS:
            continue
        target = segment[idx + 1] if idx + 1 < len(segment) else ""
        if target != "/dev/null":
            return True
    return False


def _drop_dev_null_redirects(segment: list[str]) -> list[str]:
    cleaned: list[str] = []
    idx = 0
    while idx < len(segment):
        if idx + 1 < len(segment) and segment[idx] in _REDIRECT_TOKENS and segment[idx + 1] == "/dev/null":
            idx += 2
            continue
        if idx + 2 < len(segment) and segment[idx + 1] in _REDIRECT_TOKENS and segment[idx + 2] == "/dev/null":
            idx += 3
            continue
        cleaned.append(segment[idx])
        idx += 1
    return cleaned


def _strip_env_prefix(segment: list[str]) -> list[str]:
    tokens = segment[:]
    if tokens and tokens[0] == "env":
        tokens = tokens[1:]
    while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
        tokens = tokens[1:]
    return tokens


def _git_subcommand(tokens: list[str]) -> str | None:
    idx = 1
    while idx < len(tokens):
        token = tokens[idx]
        if token == "-C":
            idx += 2
            continue
        if token.startswith("-"):
            idx += 1
            continue
        return token
    return None


def _segment_is_read_only(segment: list[str]) -> bool:
    if _has_mutating_redirect(segment):
        return False
    tokens = _strip_env_prefix(_drop_dev_null_redirects(segment))
    if not tokens:
        return True
    command = Path(tokens[0]).name
    if command == "git":
        return _git_subcommand(tokens) in _READ_ONLY_GIT_SUBCOMMANDS
    return command in _READ_ONLY_COMMANDS


def _is_read_only_bash(command: str) -> bool:
    tokens = _tokenize(command)
    if not tokens:
        return False
    parts = _segments(tokens)
    return bool(parts) and all(_segment_is_read_only(segment) for segment in parts)


def _dangerous_reason(command: str) -> str | None:
    for name, pattern in _DANGEROUS_PATTERNS:
        if pattern.search(command):
            return name
    return None


# ---------------------------------------------------------------------------
# Policy implementations.
# ---------------------------------------------------------------------------


class NoBashPolicy:
    """Stage uses no Bash tool at all.

    Picked by stages whose ``allowed_tools`` deliberately exclude Bash
    (husky write-only phases, shepherd.listen). The backend can still call
    ``evaluate_bash`` defensively — every command is denied.
    """

    def is_tool_allowed(self, tool: str) -> bool:
        return tool != "Bash"

    def evaluate_bash(self, command: str) -> PermissionDecision:
        return "deny"


class DefaultBashDenyPolicy:
    """Allow Bash by default but reject the ``_DANGEROUS_PATTERNS`` 7-set.

    Equivalent to the old ``apply_default_permission_hooks(..., mutating_bash_allowed=True)``.
    Picked by stages that perform write/network shell work (husky.worker,
    husky.researcher, shepherd.post_meeting).
    """

    def is_tool_allowed(self, tool: str) -> bool:
        return True

    def evaluate_bash(self, command: str) -> PermissionDecision:
        if not command.strip():
            return "deny"
        return "deny" if _dangerous_reason(command) is not None else "allow"


class ReadOnlyBashPolicy:
    """Allow only the ``_READ_ONLY_COMMANDS`` allowlist plus read-only git.

    Equivalent to ``apply_default_permission_hooks(..., mutating_bash_allowed=False)``.
    Picked by reviewer / planner stages that read the workspace but must not
    mutate it (husky.reviewer, husky.review_planner, husky.chapter_reviewer).
    """

    def is_tool_allowed(self, tool: str) -> bool:
        return True

    def evaluate_bash(self, command: str) -> PermissionDecision:
        if not command.strip():
            return "deny"
        if _dangerous_reason(command) is not None:
            return "deny"
        return "allow" if _is_read_only_bash(command) else "deny"
