"""Fail CI when a dog or domain module gains provider transport knowledge."""

from __future__ import annotations

import argparse
import ast
from pathlib import Path


# Only entry selection, existing provider-specific delivery preflight, history
# matching and environment diagnosis may compare a backend name. Each entry is
# an exact comparison in a narrow function boundary, with the reason reviewed here.
ALLOWED_BRANCHES = {
    (
        "commands/husky/preflight.py",
        "deck_preflight",
        "backend_name == 'claude'",
    ): "provider-specific slide plugin preflight (#1540)",
    (
        "commands/husky/preflight.py",
        "deck_preflight",
        "backend_name != 'claude'",
    ): "provider-specific slide plugin preflight (#1540)",
    (
        "commands/husky/preflight.py",
        "bind_preflight",
        "backend_name == 'codex'",
    ): "approved bind support differs by provider",
    (
        "commands/doberman/chat.py",
        "run",
        "backend_name != record['backend']",
    ): "saved conversation must keep its original provider",
    (
        "commands/husky/chat.py",
        "_chat",
        "record['backend'] != backend_name",
    ): "saved conversation must keep its original provider (#2743)",
    (
        "commands/doctor_env.py",
        "_probe_llm",
        "backend == 'codex'",
    ): "doctor reports the selected provider's auth status",
}

FORBIDDEN_IMPORTS = ("doggies.services.llm.backend", "doggies.services.claude", "claude_agent_sdk")


def _provider_name(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id in {"backend_name", "_backend_name"}
    return (
        isinstance(node, ast.Attribute)
        and node.attr in {"backend_name", "_backend_name"}
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    )


def scan_source(source: str, path: str) -> list[str]:
    """Return line-addressed violations from one commands/domain module."""
    tree = ast.parse(source, filename=path)
    violations: list[str] = []

    class Visitor(ast.NodeVisitor):
        function = "<module>"

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            previous, self.function = self.function, node.name
            self.generic_visit(node)
            self.function = previous

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Import(self, node: ast.Import) -> None:
            for alias in node.names:
                if any(alias.name == root or alias.name.startswith(root + ".") for root in FORBIDDEN_IMPORTS):
                    violations.append(f"{path}:{node.lineno}: forbidden import {alias.name}")

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            module = node.module or ""
            if any(module == root or module.startswith(root + ".") for root in FORBIDDEN_IMPORTS):
                violations.append(f"{path}:{node.lineno}: forbidden import {module}")

        def visit_Compare(self, node: ast.Compare) -> None:
            values = (node.left, *node.comparators)
            named_backend = any(isinstance(value, ast.Name) and value.id == "backend" for value in values)
            literal_provider = any(
                isinstance(value, ast.Constant) and value.value in {"claude", "codex"} for value in values
            )
            if any(_provider_name(value) for value in values) or (named_backend and literal_provider):
                if (path, self.function, ast.unparse(node)) not in ALLOWED_BRANCHES:
                    violations.append(f"{path}:{node.lineno}: backend-name branch outside an approved boundary")
            self.generic_visit(node)

    Visitor().visit(tree)
    return violations


def scan_tree(root: Path) -> list[str]:
    src = root / "src" / "doggies"
    violations: list[str] = []
    for area in ("commands", "domain"):
        for file in sorted((src / area).rglob("*.py")):
            rel = file.relative_to(src).as_posix()
            violations.extend(scan_source(file.read_text(encoding="utf-8"), rel))
    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    violations = scan_tree(args.root)
    for violation in violations:
        print(violation)
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
