#!/usr/bin/env python3
"""Local-only Ollama diagnostics; never changes configuration or installs models.

Run --benchmark only when model maintenance and all agents are idle.
The default report does not load a model.
"""
import argparse
import json
import subprocess
import time
import urllib.request
from pathlib import Path

URL = "http://127.0.0.1:11434"
STATE = Path.home() / ".local/state/wsl-dev-harness"
CONFIG = Path.home() / ".config/wsl-dev-harness/config.json"


def api(path, payload=None):
    if path not in ("/api/version", "/api/tags", "/api/ps", "/api/chat", "/api/generate"):
        raise ValueError("Unexpected API path")
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(URL + path, data=data,
                                 headers={"Content-Type": "application/json"})
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            raise ValueError("Redirect denied")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=300) as response:
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("Oversized API response")
    return json.loads(raw)


def command(argv):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=20)
        return {"exit_code": p.returncode, "stdout": p.stdout[-12000:], "stderr": p.stderr[-2000:]}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": type(exc).__name__}


def assert_idle():
    for path in (STATE / "agents").glob("*.json"):
        if json.loads(path.read_text()).get("status") == "running":
            raise RuntimeError("Agent running; do not benchmark concurrently")
    for path in (STATE / "job-index").glob("*.json"):
        if json.loads(path.read_text()).get("status") in ("queued", "running"):
            raise RuntimeError("Build running; do not benchmark concurrently")
    if (STATE / "deployment-drain.json").exists():
        raise RuntimeError("Deployment draining")
    registry = STATE / "model-registry.json"
    if registry.exists() and json.loads(registry.read_text()).get("status") == "checking":
        raise RuntimeError("Model maintenance checking; inspect model.status first")


def rate(count, duration):
    return round(count * 1e9 / duration, 2) if count and duration else None


def measure(model, ctx, repeat):
    # A bounded synthetic generation; no actual project source or secrets.
    prompt = ("Return only a JSON object with a field named code containing a Python "
              "implementation of merge_intervals(intervals) with type hints and docstring. "
              "Handle empty inputs, unsorted intervals, touching intervals, and avoid "
              "mutating the input. Include at least six unit test cases.")
    start = time.monotonic()
    out = api("/api/chat", {"model": model, "messages": [{"role": "user", "content": prompt}],
              "format": "json", "stream": False, "think": False, "keep_alive": "5m",
              "options": {"num_ctx": ctx, "num_predict": 256, "temperature": 0}})
    elapsed = time.monotonic() - start
    content = out.get("message", {}).get("content", "")
    try:
        json_valid = isinstance(json.loads(content), dict)
    except (ValueError, TypeError):
        json_valid = False
    return {"model": model, "context": ctx, "repeat": repeat,
            "elapsed_s": round(elapsed, 2), "load_s": round(out.get("load_duration", 0)/1e9, 3),
            "prefill_tps": rate(out.get("prompt_eval_count"), out.get("prompt_eval_duration")),
            "decode_tps": rate(out.get("eval_count"), out.get("eval_duration")),
            "input_tokens": out.get("prompt_eval_count"), "output_tokens": out.get("eval_count"),
            "done_reason": out.get("done_reason"), "json_valid": json_valid}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", action="store_true")
    parser.add_argument("--model", action="append", help="Installed model only; can repeat")
    args = parser.parse_args()
    cfg = json.loads(CONFIG.read_text()).get("model_agent", {})
    registry_path = STATE / "model-registry.json"
    registry = json.loads(registry_path.read_text()) if registry_path.is_file() else {}
    active = (registry.get("active") or {}).get("name") if cfg.get("auto_update", {}).get("enabled") else None
    tags = api("/api/tags").get("models", [])
    local = {m.get("name"): m for m in tags if not m.get("remote_model") and not m.get("remote_host")}
    models = args.model or [active or cfg.get("model")]
    print(json.dumps({"ollama": api("/api/version"), "installed": [
        {"name": m.get("name"), "size": m.get("size"), "digest": m.get("digest")} for m in tags],
        "running": api("/api/ps"), "active_model": active or cfg.get("model"),
        "registry_status": registry.get("status", "never_checked"),
        "memory": command(["free", "-h"]),
        "gpu": command(["/usr/lib/wsl/lib/nvidia-smi", "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu", "--format=csv"]),
        "ollama_service": command(["systemctl", "is-active", "ollama"]),
        "disk": command(["df", "-h", "/"])}, ensure_ascii=False, indent=2), flush=True)
    if not args.benchmark:
        return
    for model in models:
        if model not in local or "cloud" in model.lower() or "remote" in model.lower():
            raise ValueError("Only installed local models can be benchmarked")
        for ctx in (4096, 8192):
            assert_idle()
            api("/api/generate", {"model": model, "stream": False, "keep_alive": 0})
            try:
                for repeat in (1, 2):
                    assert_idle()
                    print(json.dumps(measure(model, ctx, repeat), ensure_ascii=False), flush=True)
                print(json.dumps({"running": api("/api/ps"),
                                  "gpu": command(["/usr/lib/wsl/lib/nvidia-smi"])}, ensure_ascii=False), flush=True)
            finally:
                api("/api/generate", {"model": model, "stream": False, "keep_alive": 0})


if __name__ == "__main__":
    main()
