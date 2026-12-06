"""Small deterministic queries executed within the workspace boundary."""

import re


INSPECT = """
import ast, json, os, pathlib, sys, tokenize

query = sys.argv[1].casefold()
result = {"manifests": [], "paths": [], "symbols": [], "partial": False, "method": "Python AST"}
manifests = {"package.json", "package-lock.json", "requirements.lock", "pyproject.toml",
             "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "build.gradle.kts",
             "Makefile", "AGENTS.md", "CLAUDE.md", "Dockerfile"}
skip = {".git", ".venv", "node_modules", "dist", "build", "target", "__pycache__"}
seen, parsed = 0, 0
for folder, dirs, files in os.walk(".", followlinks=False):
    dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in skip)
    for name in sorted(files):
        seen += 1
        if seen > 10000:
            result["partial"] = True
            break
        if name.startswith(".") or any(word in name.casefold() for word in ("secret", "credential")):
            continue
        path = pathlib.Path(folder) / name
        if path.is_symlink() or not path.is_file():
            continue
        if name in manifests and len(result["manifests"]) < 40:
            result["manifests"].append(str(path))
        if not query and len(result["paths"]) < 60:
            result["paths"].append(str(path))
        if not query or path.suffix != ".py" or path.stat().st_size > 128 * 1024:
            continue
        parsed += 1
        if parsed > 300:
            result["partial"] = True
            break
        try:
            with tokenize.open(path) as stream:
                tree = ast.parse(stream.read())
        except (UnicodeError, SyntaxError, RecursionError, LookupError, OSError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and query in node.name.casefold():
                result["symbols"].append({"name": node.name, "path": str(path), "line": node.lineno,
                                          "end_line": node.end_lineno, "kind": type(node).__name__})
                if len(result["symbols"]) == 40:
                    result["partial"] = True
                    break
        if result["partial"]:
            break
    if result["partial"]:
        break
print(json.dumps(result, ensure_ascii=False))
"""


PIPELINE = """
import json, subprocess, sys
for index, argv in enumerate(json.loads(sys.argv[1]), start=1):
    print(f"AgentRelay step {index}", flush=True)
    try:
        status = subprocess.run(argv).returncode
    except FileNotFoundError:
        print(f"Step {index}: executable not found", file=sys.stderr, flush=True)
        raise SystemExit(127)
    if status:
        raise SystemExit(status if status > 0 else 128 - status)
"""


LOCATION = re.compile(r"^(?P<path>[^:\n]{1,250}):(?P<line>\d+)(?::(?P<column>\d+))?: "
                      r"(?P<message>(?:fatal error|error|warning|note)\b.{0,400})$", re.I)
TEST_COUNT = re.compile(r"^# (tests|pass|fail|skipped|cancelled|todo) (\d{1,9})$")


def diagnostics(output):
    issues, counts = [], {}
    for raw in output.splitlines():
        line = raw.strip()
        found = LOCATION.fullmatch(line)
        if found and len(issues) < 20:
            issues.append(found.groupdict())
        tap = TEST_COUNT.fullmatch(line)
        if tap:
            counts[tap[1]] = int(tap[2])
        if len(issues) < 20 and (line.startswith(("not ok ", "AssertionError", "Error ["))):
            issues.append({"message": line[:400]})
    return {"issues": issues, "tap_counts": counts}
