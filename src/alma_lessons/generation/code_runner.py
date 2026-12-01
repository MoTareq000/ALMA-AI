"""
Sandboxed Practice Code Evaluator
=================================
Executes student Python submissions in an isolated, timeout-bounded subprocess
with AST safety checks and compares normalized stdout against expected_output.
"""

import ast
import subprocess
import sys
import tempfile
from typing import Dict, Any, Optional

BLOCKED_MODULES = {
    "os", "sys", "subprocess", "shutil", "socket", "pathlib", "urllib",
    "requests", "http", "ctypes", "importlib", "multiprocessing", "threading",
    "signal", "pty", "fcntl", "resource", "webbrowser", "ftplib", "smtplib",
}

BLOCKED_CALLS = {
    "open", "eval", "exec", "__import__", "compile", "input", "breakpoint",
}


def _normalize_output(text: str) -> str:
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").strip().splitlines()]
    return "\n".join(lines)


def _check_python_safety(code: str) -> Optional[str]:
    """Parse Python AST and reject unsafe imports/builtins before execution."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"SyntaxError on line {e.lineno}: {e.msg}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod in BLOCKED_MODULES:
                    return f"Import of '{root_mod}' is not allowed in the practice sandbox."
        elif isinstance(node, ast.ImportFrom):
            root_mod = (node.module or "").split(".")[0]
            if root_mod in BLOCKED_MODULES:
                return f"Import from '{root_mod}' is not allowed in the practice sandbox."
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BLOCKED_CALLS:
                return f"Call to '{node.func.id}()' is not allowed in the practice sandbox."
    return None


def evaluate_practice_code(
    submitted_code: str,
    expected_output: str,
    language: str = "Python",
    starter_code: str = "",
    timeout_seconds: float = 3.0,
) -> Dict[str, Any]:
    """Evaluate student code against expected_output."""
    code = submitted_code.strip()
    if not code:
        return {
            "passed": False,
            "actual_output": "",
            "error": "No code submitted.",
            "execution_mode": "validation",
        }

    lang = (language or "python").strip().lower()
    if "python" in lang:
        safety_err = _check_python_safety(code)
        if safety_err:
            return {
                "passed": False,
                "actual_output": "",
                "error": safety_err,
                "execution_mode": "python_sandbox",
            }

        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                proc = subprocess.run(
                    [sys.executable, "-I", "-c", code],
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    cwd=tmpdir,
                )
        except subprocess.TimeoutExpired:
            return {
                "passed": False,
                "actual_output": "",
                "error": f"Execution timed out after {timeout_seconds:.0f}s (check for infinite loops).",
                "execution_mode": "python_sandbox",
            }
        except Exception as exc:
            return {
                "passed": False,
                "actual_output": "",
                "error": f"Sandbox execution error: {exc}",
                "execution_mode": "python_sandbox",
            }

        actual_norm = _normalize_output(proc.stdout or "")
        expected_norm = _normalize_output(expected_output or "")

        if proc.returncode != 0:
            err_msg = (proc.stderr or "").strip().splitlines()
            short_err = err_msg[-1] if err_msg else f"Exited with code {proc.returncode}"
            return {
                "passed": False,
                "actual_output": actual_norm,
                "error": short_err,
                "execution_mode": "python_sandbox",
            }

        passed = (actual_norm == expected_norm) if expected_norm else bool(actual_norm)
        return {
            "passed": passed,
            "actual_output": actual_norm,
            "error": None if passed else f"Expected output:\n{expected_norm}\n\nGot:\n{actual_norm or '(no output)'}",
            "execution_mode": "python_sandbox",
        }

    # Non-Python fallback when no local runtime is configured
    is_modified = (code != starter_code.strip() and len(code) > 15)
    has_substantive = len(code.splitlines()) >= 2
    passed = is_modified and has_substantive
    return {
        "passed": passed,
        "actual_output": "",
        "error": None if passed else "Submission appears incomplete. Implement the required logic.",
        "execution_mode": "static_fallback",
    }
