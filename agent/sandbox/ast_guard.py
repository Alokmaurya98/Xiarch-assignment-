"""AST static guard for LLM-generated Python scripts.

Note: Static AST inspection is a defense-in-depth guardrail against accidental
unsafe operations and is NOT a full security boundary.
"""

from __future__ import annotations

import ast

from agent.errors import CodeError, SandboxViolationError

ALLOWED_IMPORTS: frozenset[str] = frozenset(
    {
        "pandas",
        "numpy",
        "matplotlib",
        "scipy",
        "math",
        "statistics",
        "json",
        "re",
        "datetime",
        "collections",
        "itertools",
    }
)

BLOCKED_CALLS: frozenset[str] = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "breakpoint",
        "input",
    }
)

BLOCKED_DUNDER_ATTRS: frozenset[str] = frozenset(
    {
        "__subclasses__",
        "__bases__",
        "__mro__",
        "__globals__",
        "__builtins__",
        "__import__",
        "__code__",
        "__closure__",
        "__dict__",
    }
)


def _check_open_call(node: ast.Call) -> None:
    if not node.args:
        raise SandboxViolationError("open() must specify a relative path under data/ or charts/.")
    first_arg = node.args[0]
    if not (isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str)):
        raise SandboxViolationError("open() path must be a string literal under data/ or charts/.")

    raw_path = first_arg.value.replace("\\", "/")
    if raw_path.startswith("/") or (len(raw_path) >= 2 and raw_path[1] == ":"):
        raise SandboxViolationError(
            f"Absolute path {raw_path!r} is blocked in open(). Use relative 'data/clean.csv'."
        )
    parts = [p for p in raw_path.split("/") if p]
    if ".." in parts:
        raise SandboxViolationError(
            f"Parent directory traversal ('..') in {raw_path!r} is blocked in open()."
        )

    mode = "r"
    if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
        if isinstance(node.args[1].value, str):
            mode = node.args[1].value
    for kw in node.keywords:
        if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
            if isinstance(kw.value.value, str):
                mode = kw.value.value

    is_write = any(ch in mode for ch in ("w", "a", "x", "+"))
    if is_write and not (raw_path.startswith("data/") or raw_path.startswith("charts/")):
        raise SandboxViolationError(
            f"Writing to {raw_path!r} is blocked. Only write under 'data/' or 'charts/'."
        )


def check(code: str) -> None:
    """Validate code against AST allow-lists and path rules; raise on violation."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise CodeError(
            f"SyntaxError at line {exc.lineno}: {exc.msg}",
            details={"traceback": str(exc)},
        ) from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                if top not in ALLOWED_IMPORTS:
                    raise SandboxViolationError(
                        f"Import '{alias.name}' is not allowed in the sandbox. "
                        f"Allowed packages: {', '.join(sorted(ALLOWED_IMPORTS))}. "
                        "Use pandas/numpy/matplotlib on local data/ files instead."
                    )

        elif isinstance(node, ast.ImportFrom):
            if node.level > 0 or not node.module:
                raise SandboxViolationError("Relative imports are not allowed in the sandbox.")
            top = node.module.split(".", 1)[0]
            if top not in ALLOWED_IMPORTS:
                raise SandboxViolationError(
                    f"Import from '{node.module}' is not allowed in the sandbox. "
                    f"Allowed packages: {', '.join(sorted(ALLOWED_IMPORTS))}."
                )

        elif isinstance(node, ast.Attribute):
            if node.attr in BLOCKED_DUNDER_ATTRS:
                raise SandboxViolationError(
                    f"Access to attribute '{node.attr}' is blocked in the sandbox."
                )
            if node.attr == "system" and isinstance(node.value, ast.Name) and node.value.id == "os":
                raise SandboxViolationError(
                    "os.system() is blocked in the sandbox; shell commands are not permitted."
                )

        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                fname = node.func.id
                if fname in BLOCKED_CALLS:
                    raise SandboxViolationError(
                        f"Builtin '{fname}()' is blocked in the sandbox for safety."
                    )
                if fname == "open":
                    _check_open_call(node)
            elif isinstance(node.func, ast.Attribute):
                if node.func.attr in BLOCKED_CALLS:
                    raise SandboxViolationError(
                        f"Call to '{node.func.attr}()' is blocked in the sandbox."
                    )
