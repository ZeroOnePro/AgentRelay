const root = "/api/v1";
let csrf;
let source;

export class ApiError extends Error {
  constructor(status, body) {
    super(body.error || "요청을 처리하지 못했습니다.");
    this.status = status;
    this.body = body;
  }
}

export async function request(path, { body, method, headers } = {}) {
  const response = await fetch(root + path, {
    method: method || (body ? "POST" : "GET"),
    headers: {
      ...(body && { "Content-Type": "application/json" }),
      ...(csrf && (body || method === "POST") && { "X-CSRF-Token": csrf }),
      ...headers,
    },
    body: body && JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && path !== "/login") {
      window.dispatchEvent(new Event("dashboard-session-ended"));
    }
    throw new ApiError(response.status, data);
  }
  return data;
}

export async function session() {
  csrf = (await request("/session")).csrf_token;
}

export function closeEvents() {
  source?.close();
  source = undefined;
}

const eventTypes = [
  "resync", "task.created", "task.state_changed", "node.state_changed",
  "log.appended", "acceptance.result", "candidate.ready", "approval.invalidated",
  "approval.granted", "command.accepted", "command.rejected",
];

export function subscribe(task, after, { connection, receive }) {
  closeEvents();
  source = new EventSource(root + "/events?" + new URLSearchParams({ task_id: task, after }));
  const active = source;
  active.onopen = () => connection("online");
  active.onerror = () => {
    connection(active.readyState === EventSource.CLOSED ? "offline" : "connecting");
    request("/session").catch(() => {});
  };
  for (const type of eventTypes) {
    active.addEventListener(type, event => receive(type, JSON.parse(event.data)));
  }
}

export const taskPath = id => "/tasks/" + encodeURIComponent(id);

export async function copyText(value) {
  if (navigator.clipboard) {
    try {
      await navigator.clipboard.writeText(value);
      return;
    } catch {
      // The loopback page may still be opened without clipboard permissions.
    }
  }
  const field = document.createElement("textarea");
  field.value = value;
  const previous = document.activeElement;
  document.body.append(field);
  field.select();
  const copied = document.execCommand("copy");
  field.remove();
  previous?.focus();
  if (!copied) throw new Error("클립보드 접근 권한이 필요합니다.");
}

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}
