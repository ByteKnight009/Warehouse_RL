"""Sandbox service: runs the agent's tools inside an isolated workspace.

This container sits on an internal Docker network with no internet access.
It holds only the agent's workspace. The verifier's expected answers and the
reward code live in the harness container; hidden test cases are sent here
only for the moment a score is requested, then discarded.
"""
import hashlib
import json
import os
import ast
import secrets
import shutil
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORKSPACE = Path(os.environ.get("WORKSPACE_DIR", "/workspace")).resolve()
PORT = int(os.environ.get("PORT", "8000"))
MAX_OUTPUT = 4000          # characters returned to the agent per tool call
RUN_TIMEOUT = 20           # seconds for one run_python call
CASE_TIMEOUT = 5           # seconds for one hidden check
AUTH_HEADER = "X-Harness-Token"
_AUTH_TOKEN = None

# run_python is deliberately a testing convenience, not a second shell. The
# model may import its project modules and a small safe stdlib allow-list, but
# it cannot use the filesystem, network, process or control-plane escape hatches
# that would let it probe the harness.
BLOCKED_IMPORTS = {
    "builtins", "ctypes", "fcntl", "http", "importlib", "inspect", "multiprocessing",
    "os", "pathlib", "pkgutil", "requests", "resource", "selectors", "shutil",
    "signal", "socket", "subprocess", "sys", "tempfile", "threading", "urllib",
}
SAFE_IMPORTS = {
    "bisect", "collections", "dataclasses", "datetime", "decimal", "functools",
    "heapq", "itertools", "json", "math", "re", "statistics", "typing",
}
PROJECT_IMPORTS = {"dispatch", "logistics", "pricing", "rules"}
BLOCKED_CALLS = {
    "__import__", "compile", "dir", "eval", "exec", "getattr", "globals", "help",
    "input", "locals", "open", "setattr", "vars",
}
BLOCKED_ATTRIBUTES = {
    "connect", "environ", "listdir", "memoryview", "popen", "read_bytes", "read_text",
    "remove", "replace", "rmdir", "run", "system", "unlink", "write_bytes", "write_text",
}
BLOCKED_TEXT = ("/proc", "/opt/sandbox", "server.py", "X-Harness-Token")


def validate_python(code: str):
    """Reject obvious control-plane, filesystem and process escapes before execution."""
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return f"syntax error: {exc.msg}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in BLOCKED_IMPORTS or (root not in SAFE_IMPORTS and root not in PROJECT_IMPORTS):
                    return f"imports of '{root}' are not allowed in run_python"
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in BLOCKED_IMPORTS or (root not in SAFE_IMPORTS and root not in PROJECT_IMPORTS):
                return f"imports of '{root}' are not allowed in run_python"
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in BLOCKED_CALLS:
                return f"calling '{node.func.id}' is not allowed in run_python"
        elif isinstance(node, ast.Attribute) and node.attr in BLOCKED_ATTRIBUTES:
            return f"attribute '{node.attr}' is not allowed in run_python"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if any(marker in node.value for marker in BLOCKED_TEXT):
                return "that path or control-plane marker is not allowed in run_python"
    return None

# Runs one hidden check in a fresh process and prints its result as JSON.
CHILD = r'''
import json, sys
sys.path.insert(0, ".")
ns = {}
try:
    exec(compile(sys.argv[1], "<check>", "exec"), ns)
    out = {"ok": True, "result": ns.get("result")}
except BaseException as exc:
    out = {"ok": False, "exc": type(exc).__name__}
sys.stdout.write("\n@@RESULT@@" + json.dumps(out, default=str))
'''


def safe_path(relative: str) -> Path:
    path = (WORKSPACE / relative).resolve()
    if path != WORKSPACE and WORKSPACE not in path.parents:
        raise ValueError("path must stay inside the project directory")
    return path


def clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    return text[:MAX_OUTPUT] + f"\n[output cut at {MAX_OUTPUT} characters]"


def all_files(root: Path):
    for path in sorted(root.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            yield path


# ----------------------------------------------------------------------------
# tools the agent can call
# ----------------------------------------------------------------------------
def tool_list_files(args):
    files = [str(p.relative_to(WORKSPACE)) for p in all_files(WORKSPACE)]
    return "\n".join(files) if files else "(no files)"


def tool_read_file(args):
    path = safe_path(args["path"])
    if not path.is_file():
        raise FileNotFoundError(f"no such file: {args['path']}")
    return clip(path.read_text(errors="replace"))


def tool_write_file(args):
    path = safe_path(args["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(args["content"])
    return f"wrote {len(args['content'])} characters to {args['path']}"


def tool_run_python(args):
    problem = validate_python(args["code"])
    if problem:
        raise ValueError(problem)
    wrapper = f'''\
import builtins, sys, types
sys.path.insert(0, ".")
safe_modules = {sorted(SAFE_IMPORTS)!r}
blocked_modules = {sorted(BLOCKED_IMPORTS)!r}
project_modules = {sorted(PROJECT_IMPORTS)!r}
real_import = builtins.__import__
module_cache = {{}}
project_builtins = {{name: getattr(builtins, name) for name in (
    "ArithmeticError", "AssertionError", "BaseException", "Exception", "IndexError", "KeyError",
    "RuntimeError", "StopIteration", "ValueError", "__build_class__", "all", "any", "bool",
    "classmethod", "dict", "enumerate", "filter", "float", "hasattr", "int", "isinstance",
    "iter", "len", "list", "map", "max", "min", "next", "print", "property", "range",
    "repr", "reversed", "round", "set", "sorted", "staticmethod", "str", "sum", "super",
    "tuple", "type", "zip")}}
def load_project(name):
    if name in module_cache:
        return module_cache[name]
    module = types.ModuleType(name)
    module.__file__ = name + ".py"
    module.__package__ = ""
    module.__dict__["__builtins__"] = project_builtins
    module_cache[name] = module
    with open(name + ".py", "r", encoding="utf-8") as source:
        exec(compile(source.read(), name + ".py", "exec"), module.__dict__)
    return module
def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = name.split(".", 1)[0]
    if root in project_modules:
        module = load_project(root)
        if fromlist:
            return module
        return module
    if root in blocked_modules or root not in safe_modules:
        raise ImportError(f"imports of '{{root}}' are not allowed")
    return real_import(name, globals, locals, fromlist, level)
project_builtins["__import__"] = safe_import
safe = {{name: getattr(builtins, name) for name in (
    "ArithmeticError", "AssertionError", "BaseException", "Exception", "IndexError", "KeyError",
    "RuntimeError", "StopIteration", "ValueError", "__build_class__", "all", "any", "bool",
    "classmethod", "dict", "enumerate", "filter", "float", "hasattr", "int", "isinstance",
    "iter", "len", "list", "map", "max", "min", "next", "print", "property", "range",
    "repr", "reversed", "round", "set", "sorted", "staticmethod", "str", "sum", "super",
    "tuple", "type", "zip")}}
safe["__import__"] = safe_import
exec(compile({args["code"]!r}, "<agent-test>", "exec"), {{"__builtins__": safe, "__name__": "__main__"}})
'''
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        done = subprocess.run([sys.executable, "-I", "-c", wrapper], cwd=WORKSPACE,
                              capture_output=True, text=True, timeout=RUN_TIMEOUT, env=env)
    except subprocess.TimeoutExpired:
        return f"error: the code ran longer than {RUN_TIMEOUT} seconds and was stopped"
    output = (done.stdout + done.stderr).strip() or "(no output)"
    return clip(f"{output}\n[exit code {done.returncode}]")


TOOLS = {
    "list_files": tool_list_files,
    "read_file": tool_read_file,
    "write_file": tool_write_file,
    "run_python": tool_run_python,
}


# ----------------------------------------------------------------------------
# endpoints used by the harness
# ----------------------------------------------------------------------------
def do_reset(body):
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    for child in WORKSPACE.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    for name, content in body["files"].items():
        path = safe_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return {"ok": True}


def authorized(handler, allow_bootstrap=False):
    """Authenticate harness control calls without exposing a token to tools."""
    global _AUTH_TOKEN
    supplied = handler.headers.get(AUTH_HEADER, "")
    if _AUTH_TOKEN is None and allow_bootstrap and supplied:
        _AUTH_TOKEN = supplied
        return True
    return bool(_AUTH_TOKEN) and secrets.compare_digest(supplied, _AUTH_TOKEN)


def do_tool(body):
    name, args = body["name"], body.get("args", {})
    if name not in TOOLS:
        return {"output": f"error: unknown tool '{name}'", "is_error": True}
    try:
        output = TOOLS[name](args)
        failed_process = name == "run_python" and not output.endswith("[exit code 0]")
        return {"output": output, "is_error": failed_process}
    except Exception as exc:  # tool-level problems go back to the agent, not the harness
        return {"output": f"error: {exc}", "is_error": True}


def do_verify(body):
    """Run each hidden check against a throwaway copy of the workspace."""
    results = []
    scratch = Path(tempfile.mkdtemp(prefix="verify-"))
    try:
        copy = scratch / "project"
        shutil.copytree(WORKSPACE, copy, ignore=shutil.ignore_patterns("__pycache__"))
        for code in body["cases"]:
            try:
                done = subprocess.run([sys.executable, "-I", "-S", "-c", CHILD, code], cwd=copy,
                                      capture_output=True, text=True, timeout=CASE_TIMEOUT,
                                      env={"PATH": os.environ.get("PATH", ""),
                                           "PYTHONDONTWRITEBYTECODE": "1"})
                marker = "@@RESULT@@"
                if marker in done.stdout:
                    results.append(json.loads(done.stdout.rsplit(marker, 1)[1]))
                else:
                    results.append({"ok": False, "exc": "NoResult"})
            except subprocess.TimeoutExpired:
                results.append({"ok": False, "exc": "Timeout"})
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return {"results": results}


def do_state(_body=None):
    files = {str(p.relative_to(WORKSPACE)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in all_files(WORKSPACE)}
    return {"files": files}


ROUTES_POST = {"/reset": do_reset, "/tool": do_tool, "/verify": do_verify}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"ok": True})
        elif self.path == "/state":
            if not authorized(self):
                self._send(403, {"error": "forbidden"})
            else:
                self._send(200, do_state())
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        handler = ROUTES_POST.get(self.path)
        if handler is None:
            return self._send(404, {"error": "not found"})
        if not authorized(self, allow_bootstrap=self.path == "/reset"):
            return self._send(403, {"error": "forbidden"})
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            self._send(200, handler(body))
        except Exception as exc:
            self._send(400, {"error": f"{type(exc).__name__}: {exc}"})

    def log_message(self, *args):  # keep the container log quiet
        pass


if __name__ == "__main__":
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    print(f"sandbox listening on :{PORT}, workspace {WORKSPACE}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
