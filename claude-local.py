"""Local Claude Desktop stdio adapter. No network listener or external proxy."""
import http.client
import json
import pathlib
import sys

def main():
    config = pathlib.Path.home() / ".config/agentrelay-owner/config.json"
    token = json.loads(config.read_text())["auth"]["tokens"]["claude-local"]
    version = None
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        message = json.loads(line)
        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if version and message.get("method") != "initialize":
            headers["MCP-Protocol-Version"] = version
        connection = http.client.HTTPConnection("127.0.0.1", 18771, timeout=95)
        try:
            connection.request("POST", "/mcp", line, headers)
            response = connection.getresponse()
            body = response.read()
            if response.status not in (200, 202, 204):
                raise RuntimeError("local MCP response " + str(response.status))
            if body.strip():
                reply = json.loads(body)
                if message.get("method") == "initialize":
                    version = reply.get("result", {}).get("protocolVersion")
                print(json.dumps(reply, separators=(",", ":")), flush=True)
        except (OSError, ValueError, RuntimeError, http.client.HTTPException):
            if "id" in message:
                print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": {
                    "code": -32603, "message": "Local AgentRelay unavailable. Check job status before retrying."}}), flush=True)
        finally:
            connection.close()

if __name__ == "__main__":
    main()
