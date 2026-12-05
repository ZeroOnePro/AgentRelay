"""Local, read-only operations dashboard for AgentRelay."""

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from agentrelay import NAME


HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>AgentRelay</title><link rel="stylesheet" href="/dashboard.css">
<script src="/dashboard.js" defer></script></head><body><main>
<h1>AgentRelay</h1>
<form id="connect"><label for="token">Access token</label>
<div class="controls"><input id="token" type="password" required autocomplete="off">
<button type="submit">Connect</button></div></form>
<p id="state" role="status" aria-live="polite"></p>
<section id="workspace" hidden><div class="controls">
<label for="project">Project</label><select id="project"></select><button id="refresh">Refresh</button>
</div><p id="policy"></p><h2>Recent jobs</h2><ul id="jobs"></ul>
<h2>Checkpoint</h2><pre id="checkpoint"></pre></section></main></body></html>
"""

CSS = """
* { box-sizing: border-box; }
body { margin: 0; font: 16px/1.55 system-ui,sans-serif; color: #e8edef; background: #111a1d; }
main { width: min(100% - 2rem, 50rem); margin: 4rem auto; }
h1 { font-size: clamp(2.25rem, 8vw, 4rem); letter-spacing: -.055em; margin: 0 0 2rem; }
h2 { font-size: 1.2rem; }
.controls { display: flex; gap: .6rem; align-items: center; flex-wrap: wrap; }
input, button, select { font: inherit; padding: .55rem .75rem; border: 1px solid #566970;
  border-radius: .35rem; color: inherit; background: #202d33; }
button { cursor: pointer; }
button:hover { background: #31444e; }
section { border-top: 1px solid #566970; padding-top: 1.25rem; }
li { padding-block: .35rem; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; padding: 1rem; background: #202d33; }
"""

JS = """
const $ = id => document.getElementById(id);
let token = '';
const form = $('connect');
const project = $('project');
async function api(name) {
  const query = name ? '?project=' + encodeURIComponent(name) : '';
  const response = await fetch('/dashboard/state' + query, {
    headers: {Authorization: 'Bearer ' + token}, cache: 'no-store'
  });
  if (!response.ok) throw new Error(response.status === 401 ? 'Access denied.' : 'Project unavailable.');
  return response.json();
}
async function refresh() {
  if (!project.value) return;
  try {
    const data = await api(project.value);
    $('policy').textContent = data.profile + ' · ' + data.execution;
    $('checkpoint').textContent = data.context.text || 'No checkpoint saved';
    $('jobs').replaceChildren(...data.recent_jobs.map(job => {
      const row = document.createElement('li');
      row.textContent = job.request_id + ' · ' + job.status +
        (job.exit_code == null ? '' : ' · exit ' + job.exit_code);
      return row;
    }));
    $('state').textContent = '';
  } catch (error) {
    $('state').textContent = error.message;
  }
}
form.addEventListener('submit', async event => {
  event.preventDefault();
  token = $('token').value.trim();
  $('token').value = '';
  $('workspace').hidden = true;
  try {
    const listing = await api();
    project.replaceChildren(...listing.projects.map(name => new Option(name, name)));
    $('workspace').hidden = !listing.projects.length;
    if (listing.projects.length) await refresh();
    else $('state').textContent = 'No projects yet.';
  } catch (error) {
    token = '';
    $('state').textContent = error.message;
  }
});
project.addEventListener('change', refresh);
$('refresh').addEventListener('click', refresh);
"""


HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                               "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def register_dashboard(mcp, runtime, verifier, port):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    def local(request):
        return request.headers.get("host", "").lower() in hosts

    def static(content, media_type):
        async def route(request):
            if not local(request):
                return Response(status_code=404)
            return Response(content, media_type=media_type, headers=HEADERS)
        return route

    mcp.custom_route("/dashboard", methods=["GET"])(static(HTML, "text/html"))
    mcp.custom_route("/dashboard.css", methods=["GET"])(static(CSS, "text/css"))
    mcp.custom_route("/dashboard.js", methods=["GET"])(static(JS, "text/javascript"))

    @mcp.custom_route("/dashboard/state", methods=["GET"])
    async def state(request: Request):
        if not local(request):
            return Response(status_code=404)
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or await verifier.verify_token(token) is None:
            return Response(status_code=401, headers=HEADERS)
        project = request.query_params.get("project")
        if project is None:
            return JSONResponse({"projects": runtime.projects()}, headers=HEADERS)
        if not NAME.fullmatch(project):
            return Response(status_code=404, headers=HEADERS)
        try:
            return JSONResponse(runtime.status(project), headers=HEADERS)
        except (ValueError, FileNotFoundError):
            return Response(status_code=404, headers=HEADERS)
