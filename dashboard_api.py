"""Loopback-only dashboard auth, snapshots, and event streaming."""

import asyncio
import hmac
import json
from pathlib import Path
from queue import Empty
import socket
import threading

from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
import uvicorn

from dashboard_auth import COOKIE, Sessions, TTL
from dashboard_commands import Chat, CommandError, Commands, ConversationStore
from dashboard_graph import Snapshots

PING = 15
HEADER_POLICY = "default-src 'self'; frame-ancestors 'none'"


def dashboard_port(config, mcp_port):
    options = config.get("dashboard", {})
    if not isinstance(options, dict) or "enabled" in options and type(options["enabled"]) is not bool:
        raise ValueError("Invalid dashboard configuration")
    if not options.get("enabled"):
        return None
    port = options.get("port", 8770)
    if options.get("bind", "127.0.0.1") != "127.0.0.1":
        raise ValueError("Dashboard bind must be 127.0.0.1")
    if type(port) is not int or not 1024 <= port <= 65535 or port == mcp_port:
        raise ValueError("Invalid dashboard port")
    return port


def error(status, message):
    return JSONResponse({"error": message}, status_code=status)


def build_app(harness, journal, state, static_dir, port):
    sessions = Sessions(state)
    snapshots = Snapshots(harness, journal)
    commands = Commands(harness, snapshots)
    chat = Chat(harness, snapshots, commands, history=ConversationStore(state))
    allowed_host = f"127.0.0.1:{port}"

    async def security(request, call_next):
        if request.headers.get("host") != allowed_host:
            response = error(400, "Invalid dashboard host")
        elif (request.url.path.startswith("/api/") and request.url.path not in ("/api/v1/login", "/api/v1/open")
              and not (session := await asyncio.to_thread(sessions.get, request.cookies.get(COOKIE)))):
            protected_write = request.method == "POST" and request.url.path.startswith("/api/v1/tasks")
            response = error(403 if protected_write else 401, "Session required")
        else:
            if request.url.path.startswith("/api/") and request.url.path not in ("/api/v1/login", "/api/v1/open"):
                request.state.session = session
            response = await call_next(request)
        response.headers["Content-Security-Policy"] = HEADER_POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    def valid_origin(request):
        origin = request.headers.get("origin")
        return origin is None or origin == f"{request.url.scheme}://{allowed_host}"

    async def login(request):
        opening = request.url.path == "/api/v1/open"
        if not valid_origin(request) or opening and request.headers.get("origin") != f"{request.url.scheme}://{allowed_host}":
            return error(403, "Invalid dashboard origin")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 2048:
                return error(413, "Invalid login body size")
            body.extend(chunk)
        try:
            data = json.loads(body)
            token = data.get("ticket" if opening else "token") if isinstance(data, dict) else None
            if not isinstance(token, str) or not 1 <= len(token) <= 256:
                raise ValueError("Invalid token")
            token.encode("utf-8")
        except (ValueError, UnicodeError):
            return error(400, "Invalid login body")
        status, key = await asyncio.to_thread(sessions.open_ticket if opening else sessions.login, token)
        if key is None:
            return error(status, ("다시 시작 바로가기를 열어 주세요." if opening else "Invalid token") if status == 401 else "Try again later")
        response = JSONResponse({"authenticated": True})
        response.set_cookie(COOKIE, key, max_age=TTL, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https", path="/")
        return response

    def session(request):
        return JSONResponse(request.state.session)

    def logout(request):
        if not valid_origin(request):
            return error(403, "Invalid dashboard origin")
        sessions.logout(request.cookies[COOKIE])
        response = JSONResponse({"authenticated": False})
        response.delete_cookie(COOKIE, httponly=True, samesite="strict", path="/",
                               secure=request.url.scheme == "https")
        return response

    def integer(value, minimum=0, maximum=2**63 - 1):
        try:
            n = int(value)
        except (TypeError, ValueError):
            raise ValueError("Invalid integer") from None
        if not minimum <= n <= maximum:
            raise ValueError("Invalid integer")
        return n

    def health(_request):
        jobs = harness.list_jobs(limit=1)
        usage = {field: jobs[field] for field in ("active_weight", "worker_slots")}
        return JSONResponse(harness.server_info() | {"worker_usage": usage})

    def projects(_request):
        return JSONResponse({"projects": harness.list_projects()})

    def agents(request):
        project = request.query_params.get("project")
        if project is not None:
            harness.project_root(project)
        return JSONResponse({"agents": snapshots.agents(project)})

    def providers(request):
        project = request.query_params.get("project")
        if not project:
            raise CommandError(422, "Project required")
        harness.project_root(project)
        return JSONResponse({"providers": chat.provider_status(project),
                             "primary_provider": chat.primary_provider})

    def tasks(request):
        q = request.query_params
        return JSONResponse(snapshots.tasks(q.get("project"), integer(q.get("limit", "20"), 1, 50), q.get("before")))

    def task(request):
        return JSONResponse(snapshots.build_snapshot(request.path_params["task_id"]))

    def logs(request):
        q = request.query_params
        return JSONResponse(snapshots.authorized_log(
            request.path_params["task_id"], q.get("job_id", ""), integer(q.get("offset", "0")),
            integer(q.get("limit", "16000"), 1, 65536),
        ))

    def candidate_file(request):
        return JSONResponse(snapshots.candidate_file(request.path_params["task_id"], request.query_params.get("path", "")))

    def baseline(request):
        return JSONResponse(commands.baseline(request.path_params["project"]))

    async def mutation_body(request):
        expected_origin = f"{request.url.scheme}://{allowed_host}"
        csrf = request.headers.get("x-csrf-token", "")
        if (request.headers.get("origin") != expected_origin
                or not hmac.compare_digest(csrf.encode(), request.state.session["csrf_token"].encode())):
            raise CommandError(403, "Valid Origin and CSRF token required")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > 65_536:
                raise CommandError(413, "Request too large")
            data.extend(chunk)
        try:
            payload = json.loads(data)
        except (ValueError, UnicodeError) as exc:
            raise CommandError(400, "Invalid JSON body") from exc
        if not isinstance(payload, dict):
            raise CommandError(400, "Expected a JSON object")
        return payload

    def conversation(request):
        return JSONResponse(chat.conversation(request.query_params.get("project"), request.path_params["conversation_id"]))

    async def chat_message(request):
        payload = await mutation_body(request)
        return JSONResponse(await asyncio.to_thread(chat.respond, payload))

    async def create_task(request):
        payload = await mutation_body(request)
        key = request.headers.get("idempotency-key")
        if not key:
            raise CommandError(400, "Idempotency-Key required")
        return JSONResponse(await asyncio.to_thread(commands.create, payload, key), status_code=202)

    async def task_command(request):
        payload = await mutation_body(request)
        return JSONResponse(await asyncio.to_thread(commands.run, request.path_params["task_id"], payload))

    async def events(request):
        task_id = request.query_params.get("task_id")
        if not task_id:
            return error(400, "Task filter required")
        await asyncio.to_thread(snapshots.related, task_id)
        raw_cursor = request.headers.get("last-event-id") or request.query_params.get("after")
        after = integer(raw_cursor) if raw_cursor is not None else await asyncio.to_thread(journal.last_seq)
        queue = journal.subscribe(task_id)
        cookie = request.cookies[COOKIE]

        async def stream():
            cursor = after
            try:
                while await asyncio.to_thread(sessions.get, cookie):
                    oldest = await asyncio.to_thread(journal.min_seq)
                    high = await asyncio.to_thread(journal.last_seq)
                    if raw_cursor is not None and (oldest and cursor < oldest - 1 or cursor > high):
                        cursor = high
                        yield f"id: {cursor}\nevent: resync\ndata: {{}}\n\n"
                    rows = await asyncio.to_thread(journal.read_after, cursor, task_id)
                    if rows:
                        for entry in rows:
                            cursor = entry["seq"]
                            yield f"id: {cursor}\nevent: {entry['type']}\ndata: {json.dumps(entry, ensure_ascii=False)}\n\n"
                        continue
                    try:
                        value = await asyncio.to_thread(queue.get, True, PING)
                    except Empty:
                        yield ": ping\n\n"
                    else:
                        if value is None:
                            return
            finally:
                journal.unsubscribe(queue)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    def command_error(_request, exc):
        detail = {"error": str(exc)}
        if exc.snapshot is not None:
            detail["snapshot"] = exc.snapshot
        return JSONResponse(detail, status_code=exc.status)

    def invalid(_request, _error):
        return error(400, "Invalid or unavailable dashboard resource")

    def invalid_state(_request, _error):
        return error(500, "Unrecognized persisted dashboard state")

    routes = [
        Route("/api/v1/login", login, methods=["POST"]), Route("/api/v1/open", login, methods=["POST"]),
        Route("/api/v1/session", session),
        Route("/api/v1/logout", logout, methods=["POST"]), Route("/api/v1/health", health),
        Route("/api/v1/projects", projects), Route("/api/v1/agents", agents),
        Route("/api/v1/providers", providers),
        Route("/api/v1/projects/{project}/baseline", baseline),
        Route("/api/v1/chat", chat_message, methods=["POST"]),
        Route("/api/v1/conversations/{conversation_id}", conversation),
        Route("/api/v1/tasks", tasks), Route("/api/v1/tasks", create_task, methods=["POST"]),
        Route("/api/v1/tasks/{task_id}", task),
        Route("/api/v1/tasks/{task_id}/commands", task_command, methods=["POST"]),
        Route("/api/v1/tasks/{task_id}/logs", logs),
        Route("/api/v1/tasks/{task_id}/candidate/file", candidate_file),
        Route("/api/v1/events", events),
    ]
    static_dir = Path(static_dir)
    if static_dir.is_dir():
        files = StaticFiles(directory=static_dir, html=True)
        routes += [Mount("/static", app=files), Mount("/", app=files)]
    app = Starlette(routes=routes, exception_handlers={CommandError: command_error, ValueError: invalid, KeyError: invalid_state})
    app.add_middleware(BaseHTTPMiddleware, dispatch=security)
    return app


class Listener:
    def __init__(self, app, port):
        self.socket = socket.socket()
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.socket.bind(("127.0.0.1", port))
            self.socket.listen()
            self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, timeout_graceful_shutdown=2))
            self.worker = threading.Thread(target=self.server.run, kwargs={"sockets": [self.socket]},
                                           daemon=True, name="dashboard-http")
            self.worker.start()
        except BaseException:
            self.socket.close()
            raise

    def close(self):
        self.server.should_exit = True
        self.worker.join(timeout=4)
        self.socket.close()
