"""Regression guard for the bare-`UTC` NameError defect.

A previous refactor replaced ``timezone.utc`` with the modern ``UTC`` alias in
some modules but forgot to import it, so those code paths raised ``NameError``
at runtime. This test statically scans the backend package and fails if any
module references ``UTC`` without importing/defining it.
"""

import ast
import pathlib

_SRC = pathlib.Path(__file__).resolve().parents[1] / "src"


def _defines_utc(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if (alias.asname or alias.name) == "UTC":
                    return True
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "UTC":
                    return True
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "UTC":
                    return True
        if isinstance(node, ast.AnnAssign):
            target = node.target
            if isinstance(target, ast.Name) and target.id == "UTC":
                return True
    return False


def _utc_load_lines(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "UTC" and isinstance(node.ctx, ast.Load):
            lines.append(node.lineno)
    return lines


def test_no_bare_utc_without_import():
    offenders: list[str] = []
    for path in sorted(_SRC.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        uses = _utc_load_lines(tree)
        if uses and not _defines_utc(tree):
            offenders.append(f"{path.relative_to(_SRC.parent)} (lines {uses})")
    assert not offenders, "Bare UTC used without import/definition:\n" + "\n".join(offenders)
