import { closeEvents, el, request, session, subscribe, taskPath } from "./api.js";
import { drawFlow, elapsed, mobile, stateLabel } from "./flow.js";
import { createInspector } from "./inspector.js";

const $ = id => document.getElementById(id);
const form = $("order");
const fields = form.elements;
const activeStates = new Set(["created", "planning", "pending", "queued", "running", "verifying", "review_pending", "correction_pending"]);
const state = { projects: [], project: null, tasks: [], id: null, snapshot: null, node: null, next: null, messages: [] };
let baseline, baselineRequest = 0, listEpoch = 0, taskEpoch = 0, authEpoch = 0, notice, refreshAfter, renderedFlow, renderedMessages;
let draftKey, draftBody, snapshotRequest = 0;
let chatEpoch = 0, chatBusy = false, conversation = [];
const inspector = createInspector($("inspector"), command);
const instructionFields = [
  ["steps", "수행 단계"], ["interfaces", "인터페이스"], ["prohibited", "금지 사항"],
  ["edge_cases", "예외 상황"], ["required_outputs", "필수 산출물"],
  ["escalation", "중단·상신 조건"], ["evidence", "제출 증거"],
];

function button(text, action, className) {
  const control = el("button", className, text);
  control.type = "button";
  control.addEventListener("click", action);
  return control;
}

function field(label, input) {
  const wrapper = el("label", "", label);
  wrapper.append(input);
  return wrapper;
}

function savePreference(key, value) {
  if (value) sessionStorage.setItem(key, value);
  else sessionStorage.removeItem(key);
}

function connection(value) {
  const node = $("connection");
  node.dataset.state = value;
  node.textContent = { online: "연결됨", connecting: "재연결 중", offline: "끊김" }[value];
}

function tell(message) {
  $("workspace-error").textContent = message || "";
  $("workspace-error").hidden = !message;
}

function view(name) {
  $("workspace").dataset.view = name;
  for (const item of $("mobile-nav").children) {
    if (item.dataset.view === name) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  }
  if (name === "flow" && mobile.matches) $("flow").hidden = false;
}

function drawer(open) {
  $("sidebar").classList.toggle("open", open);
  $("menu-toggle").setAttribute("aria-expanded", String(open));
  $("backdrop").hidden = !open;
}

function heading(title) {
  const section = el("section");
  section.append(el("h2", "", title));
  return section;
}

function sidebar() {
  $("top-project").textContent = state.project || "프로젝트 없음";
  $("composer-project").textContent = state.project || "";
  $("new-task").disabled = !state.project;
  const projects = heading("프로젝트");
  projects.classList.add("project-list");
  for (const project of state.projects) {
    const item = button(project, () => chooseProject(project), "project-row");
    item.prepend(el("span", "project-mark", project.slice(0, 1).toUpperCase()));
    item.setAttribute("aria-label", project);
    item.firstChild.setAttribute("aria-hidden", "true");
    if (state.project === project) item.setAttribute("aria-current", "true");
    projects.append(item);
  }
  if (!state.projects.length) projects.append(el("p", "muted", "등록된 프로젝트가 없습니다."));
  const ongoing = heading("열린 작업"), history = heading("작업 이력");
  ongoing.classList.add("task-list");
  history.classList.add("task-list");
  for (const task of state.tasks) {
    const item = button(task.goal, () => selectTask(task.id), "entry");
    item.append(stateLabel(task.state));
    if (state.id === task.id) item.setAttribute("aria-current", "true");
    const finished = ["succeeded", "passed", "cancelled"].includes(task.state.toLowerCase());
    (finished ? history : ongoing).append(item);
  }
  if (state.next) history.append(button("이전 작업 더 보기", () => loadTasks(state.next)));
  $("task-list").replaceChildren(projects, ...[ongoing, history].filter(section => section.children.length > 1));
}

async function loadTasks(before) {
  if (!state.project) return;
  const epoch = ++listEpoch;
  const query = new URLSearchParams({ project: state.project });
  if (before) query.set("before", before);
  try {
    const data = await request("/tasks?" + query);
    if (epoch !== listEpoch) return;
    const all = before ? [...state.tasks, ...data.tasks] : data.tasks;
    state.tasks = [...new Map(all.map(task => [task.id, task])).values()];
    state.next = data.before;
    sidebar();
  } catch (error) { if (epoch === listEpoch) tell(error.message); }
}

async function health() {
  try {
    const data = await request("/health");
    if ($("workspace").hidden) return;
    $("workers").textContent = data.worker_usage
      ? `전체 워커 ${data.worker_usage.active_weight}/${data.worker_usage.worker_slots}`
      : `전체 워커 최대 ${data.max_parallel_jobs}`;
    if (!state.id) connection("online");
  } catch { if (!state.id) connection("offline"); }
}

function chooseProject(project) {
  if (state.project === project) { drawer(false); return; }
  state.project = project;
  savePreference("dashboard-project", project);
  state.tasks = [];
  state.next = null;
  newTask();
  loadTasks();
}

function resetTask() {
  taskEpoch++;
  clearTimeout(refreshAfter);
  closeEvents();
  if (notice) clearInterval(notice);
  notice = undefined;
  state.id = state.snapshot = state.node = null;
  state.messages = [];
  savePreference("dashboard-task", null);
  tell("");
}

function newTask() {
  resetTask();
  chatEpoch++;
  chatBusy = false;
  conversation = [];
  $("chat-input").value = "";
  $("chat-send").disabled = false;
  form.reset();
  $("order-details").open = false;
  $("write-paths").replaceChildren();
  $("acceptance").replaceChildren();
  addCheck();
  baseline = draftKey = draftBody = null;
  clearErrors();
  form.hidden = true;
  $("chat-form").hidden = !state.project;
  view("chat");
  drawer(false);
  render();
  health();
}

function render() {
  const snap = state.snapshot;
  $("top-task").replaceChildren(...(snap ? [stateLabel(snap.task.state)] : []));
  $("checks").textContent = snap ? `검증 ${snap.acceptance.passed}/${snap.acceptance.total} 통과` : "";
  $("checks").hidden = !snap;
  const flowKey = JSON.stringify([snap?.task.id, snap?.nodes, snap?.edges, snap?.acceptance.passed, snap?.acceptance.total, state.node, mobile.matches]);
  if (flowKey !== renderedFlow) {
    renderedFlow = flowKey;
    drawFlow($("flow"), snap, state.node, id => {
      state.node = id;
      render();
      inspector.open("overview");
      if (mobile.matches) view("inspector");
      else if ($("view-detail").getAttribute("aria-pressed") !== "true") $("view-detail").click();
    });
  }
  inspector.update(snap, state.node);
  const messages = [
    ...(snap ? [{ text: snap.task.goal, time: snap.task.created_at }] : []), ...state.messages, ...conversation,
  ];
  const isEmpty = !messages.length;
  $("chat-panel").dataset.empty = String(isEmpty && !state.id);
  $("starter-prompts").hidden = !isEmpty || !state.project || Boolean(state.id);
  if (isEmpty) {
    messages.push({ welcome: true, project: state.id ? null : state.project, text: state.id
      ? "작업 기록을 읽는 중…" : state.project ? "무엇을 할까요?" : "프로젝트를 선택하세요." });
  }
  const messageKey = JSON.stringify(messages);
  if (messageKey !== renderedMessages) {
    renderedMessages = messageKey;
    const area = $("messages");
    const follow = area.scrollHeight - area.scrollTop - area.clientHeight < 30;
    area.replaceChildren(...messages.map(messageView));
    if (follow) area.scrollTop = area.scrollHeight;
  }
  const actions = [];
  if (snap?.task.runner) {
    const status = snap.task.state.toLowerCase();
    if (activeStates.has(status)) actions.push(button("작업 취소", () => command("cancel")));
    if (snap.task.runner === "workflow" && ["failed", "interrupted", "blocked"].includes(status)) {
      actions.push(button("다시 실행", () => command("retry")));
    }
  }
  const controls = $("task-actions");
  if (JSON.stringify(actions.map(item => item.textContent)) !== JSON.stringify([...controls.children].map(item => item.textContent))) {
    controls.replaceChildren(...actions);
  }
  sidebar();
}

function messageView(entry) {
  if (entry.welcome) {
    const welcome = el("header", "welcome");
    if (entry.project) welcome.append(el("span", "welcome-project", entry.project));
    welcome.append(el("h1", "", entry.text));
    return welcome;
  }
  const block = el("article", "message " + (entry.answer ? "answer" : entry.system ? "system" : "user"), entry.text);
  if (entry.activity) {
    block.append(el("p", "answer-activity", `이 프로젝트 실행 중 ${entry.activity.running} · 대기 ${entry.activity.queued}`));
  }
  if (entry.tasks?.length) {
    const list = el("ul", "answer-tasks");
    for (const task of entry.tasks) {
      const item = el("li");
      const heading = el("div", "answer-task-heading");
      heading.append(button(task.goal, () => selectTask(task.id)), stateLabel(task.state));
      item.append(heading);
      if (task.acceptance) item.append(el("p", "muted", `검증 ${task.acceptance.passed}/${task.acceptance.total}`));
      if (task.remaining_steps?.length && !["passed", "succeeded", "cancelled"].includes(task.state.toLowerCase())) {
        const details = el("ul", "answer-steps");
        for (const step of task.remaining_steps) {
          const row = el("li");
          row.append(stateLabel(step.state), el("span", "", step.text));
          details.append(row);
        }
        item.append(details);
      }
      list.append(item);
    }
    block.append(list);
  }
  return block;
}

function showExecution(route) {
  form.reset();
  baseline = draftBody = draftKey = null;
  $("write-paths").replaceChildren();
  $("acceptance").replaceChildren();
  addCheck();
  clearErrors();
  $("order-details").open = true;
  fields.goal.value = route.instruction;
  fields.harness.value = route.harness;
  fields.route_reason.value = route.reason;
  fields.steps.value = "현재 프로젝트 상태와 요청 범위를 확인한다.\n승인된 경로 안에서 요청한 작업을 수행한다.\n검증 결과와 변경 내용을 보고한다.";
  fields.interfaces.value = "요청에서 변경을 요구한 동작 외에는 기존 인터페이스를 유지한다.";
  fields.prohibited.value = "승인되지 않은 파일, 자격 증명, 배포 설정과 외부 서비스는 변경하지 않는다.";
  fields.edge_cases.value = "기준 소스가 바뀌거나 검증이 실패하면 근거를 남긴다.";
  fields.escalation.value = "권한이나 작업 범위가 더 필요하면 멈추고 확인을 요청한다.";
  fields.evidence.value = "변경 파일과 독립 검증의 결과를 남긴다.";
  const size = { small: "작은 작업", medium: "중간 작업", large: "큰 작업" }[route.difficulty];
  const label = [route.name, route.worker_model, size].filter(Boolean).join(" · ");
  $("route-choice").replaceChildren(el("strong", "", label), el("p", "muted", route.reason));
  $("send").disabled = false;
  form.hidden = false;
  loadBaseline();
}

async function sendChat(event) {
  event.preventDefault();
  const input = $("chat-input");
  const message = input.value.trim();
  if (!message || !state.project || chatBusy) return;
  const context = conversation.filter(entry => entry.user).slice(-4).map(entry => entry.text.slice(0, 1000));
  const epoch = chatEpoch;
  const project = state.project;
  chatBusy = true;
  $("chat-send").disabled = true;
  input.value = "";
  tell("");
  conversation.push({ user: true, text: message });
  const waiting = { system: true, text: "로컬 모델이 지시를 확인하고 있습니다…" };
  conversation.push(waiting);
  render();
  try {
    const result = await request("/chat", { body: { project, message, context, ...(state.id && { task_id: state.id }) } });
    if (epoch !== chatEpoch) return;
    if (result.kind === "answer") {
      conversation.push({ answer: true, text: result.text, tasks: result.tasks, activity: result.activity });
    } else if (result.ready) {
      conversation.push({ answer: true, text: result.name + "에 실행할 지시를 준비했습니다. 검증 조건을 확인하면 시작할 수 있습니다." });
      showExecution(result);
    } else {
      conversation.push({ answer: true, text: "실행 요청으로 판단했지만 이 프로젝트에서 Codex를 실행할 수 없습니다. " + (result.blocked_reason || "") });
    }
  } catch (error) {
    if (epoch === chatEpoch) {
      conversation.push({ answer: true, text: error.message });
      if (!input.value) input.value = message;
    }
  } finally {
    if (epoch === chatEpoch) {
      conversation = conversation.filter(entry => entry !== waiting).slice(-60);
      chatBusy = false;
      $("chat-send").disabled = false;
      render();
    }
  }
}

function applySnapshot(next) {
  if (next.task.id !== state.id) return;
  const previous = state.snapshot;
  if (previous && next.last_seq < previous.last_seq) return;
  state.snapshot = next;
  if (!state.node || !next.nodes.some(node => node.id === state.node)) state.node = next.nodes.at(-1)?.id;
  const index = state.tasks.findIndex(task => task.id === next.task.id);
  if (index === -1) state.tasks.unshift(next.task);
  else state.tasks[index] = next.task;
  render();
}

async function refresh(id, epoch, force = false) {
  const generation = ++snapshotRequest;
  try {
    const next = await request(taskPath(id));
    if (epoch !== taskEpoch || generation !== snapshotRequest) return;
    if (force && state.snapshot?.last_seq > next.last_seq) state.snapshot = null;
    applySnapshot(next);
  } catch (error) { if (taskEpoch === epoch && generation === snapshotRequest) tell(error.message); }
}

function activity(type, event) {
  const item = event.payload || {};
  if (type === "candidate.ready") return "승인 필요";
  if (type === "approval.granted") return "후보 승인됨";
  if (type === "approval.invalidated") return "후보 승인 검토가 무효화되었습니다.";
  if (type === "task.state_changed") return stateLabel(item.to).textContent;
  if (type === "acceptance.result") return `검증 ${item.index}/${item.total} · ${item.passed ? "통과" : "실패"}`;
  return "";
}

function connectTask(id, epoch, seq) {
  connection("connecting");
  let connected = false;
  subscribe(id, seq, {
    connection(value) {
      if (epoch !== taskEpoch) return;
      connection(value);
      if (value !== "online") { connected = false; return; }
      if (!connected) {
        connected = true;
        refresh(id, epoch);
        inspector.recoverLogs();
      }
    },
    receive(type, event) {
      if (epoch !== taskEpoch) return;
      if (type === "log.appended") { inspector.logEvent(event); return; }
      const message = activity(type, event);
      if (message) {
        state.messages = [...state.messages.slice(-99), { system: true, text: message }];
        render();
      }
      // Journal sequences are global and the persisted task version is opaque.
      // Read the authoritative version and graph for each coalesced state update.
      clearTimeout(refreshAfter);
      if (type === "resync") {
        refresh(id, epoch, true);
        inspector.recoverLogs();
      } else refreshAfter = setTimeout(() => { refresh(id, epoch); health(); }, 70);
    },
  });
}

async function selectTask(id) {
  resetTask();
  state.id = id;
  savePreference("dashboard-task", id);
  const epoch = taskEpoch;
  form.hidden = true;
  view("chat");
  drawer(false);
  connection("connecting");
  render();
  await refresh(id, epoch);
  if (epoch !== taskEpoch) return;
  if (!state.snapshot) {
    connection("offline");
    return;
  }
  connectTask(id, epoch, state.snapshot.last_seq);
  notice = setInterval(() => {
    for (const timer of $("flow").querySelectorAll("[data-elapsed]")) {
      const node = state.snapshot?.nodes.find(item => item.id === timer.dataset.elapsed);
      if (node) timer.textContent = elapsed(node);
    }
  }, 1000);
}

let commandTask;
async function command(type, argumentsByType = {}, version = state.snapshot.state_version) {
  const id = state.id;
  if (commandTask === id) return "기존 요청을 처리 중입니다.";
  commandTask = id;
  tell("");
  try {
    const next = await request(taskPath(id) + "/commands", {
      body: { type, expected_state_version: version, ...argumentsByType },
    });
    if (id === state.id) {
      snapshotRequest++;
      applySnapshot(next);
    }
    return null;
  } catch (error) {
    if (state.id === id) {
      if (error.status === 409 && error.body.snapshot) {
        snapshotRequest++;
        applySnapshot(error.body.snapshot);
      }
      tell(error.message);
    }
    return error.message;
  } finally {
    if (commandTask === id) commandTask = null;
  }
}

function addPath() {
  const row = el("div", "path-row");
  const input = el("input", "mono");
  input.name = "write_path";
  input.required = true;
  const digest = el("input", "mono");
  digest.readOnly = true;
  digest.tabIndex = -1;
  digest.name = "write_sha";
  input.addEventListener("input", () => updatePath(row));
  row.append(field("프로젝트 상대 경로", input), field("SHA-256", digest), button("삭제", () => row.remove()));
  $("write-paths").append(row);
  return input;
}

function updatePath(row) {
  const input = row.querySelector("[name=write_path]");
  const digest = row.querySelector("[name=write_sha]");
  const path = input.value.trim();
  digest.value = baseline && path ? (Object.hasOwn(baseline.files, path) ? baseline.files[path] : "NEW") : "";
}

function addCheck() {
  const row = el("div", "check-row");
  const argv = el("input", "mono");
  argv.name = "argv";
  argv.placeholder = '["python3", "-m", "unittest"]';
  argv.required = true;
  const expected = el("input");
  expected.name = "expected";
  expected.required = true;
  row.append(field("명령 인자(JSON 배열)", argv), field("기대 결과", expected), button("삭제", () => {
    if ($("acceptance").children.length > 1) row.remove();
  }));
  $("acceptance").append(row);
  return argv;
}

function clearErrors() {
  for (const error of form.querySelectorAll(".field-error")) error.remove();
  for (const input of form.querySelectorAll("[aria-invalid]")) input.removeAttribute("aria-invalid");
  $("order-error").hidden = true;
}

function fieldError(message, name, control) {
  const input = control || form.querySelector('[name="' + name + '"]');
  if (!input || input.type === "hidden") {
    $("order-error").textContent = message;
    $("order-error").hidden = false;
    return;
  }
  input.setAttribute("aria-invalid", "true");
  const note = el("span", "error field-error", message);
  note.setAttribute("role", "alert");
  input.closest("label").append(note);
  for (let parent = input.parentElement; parent; parent = parent.parentElement) {
    if (parent.tagName === "DETAILS") parent.open = true;
  }
}

function serverField(message) {
  const rules = [
    [/routing reason/i, "route_reason"], [/revision/i, "revision"],
    [/source precondition/i, "write_path"], [/source digest|source sha/i, "source_sha256"],
    [/required output/i, "required_outputs"], [/command|acceptance/i, "argv"],
    [/write|path|sha256/i, "write_path"], [/harness|runner/i, "harness"], [/timeout|budget/i, "timeout_seconds"],
    [/project and goal/i, "goal"],
  ];
  return rules.find(([regex]) => regex.test(message))?.[1];
}

async function loadBaseline() {
  const project = state.project;
  const epoch = taskEpoch;
  clearErrors();
  const requestId = ++baselineRequest;
  $("baseline").disabled = true;
  try {
    const data = await request("/projects/" + encodeURIComponent(project) + "/baseline");
    if (epoch !== taskEpoch) return;
    baseline = data;
    fields.revision.value = data.revision;
    fields.source_sha256.value = data.source_sha256;
    for (const row of $("write-paths").children) updatePath(row);
  } catch (error) { if (epoch === taskEpoch) fieldError(error.message, "revision"); }
  finally { if (requestId === baselineRequest) $("baseline").disabled = false; }
}

const lines = value => value.split("\n").map(line => line.trim()).filter(Boolean);
form.addEventListener("invalid", event => {
  for (let parent = event.target.parentElement; parent; parent = parent.parentElement) {
    if (parent.tagName === "DETAILS") parent.open = true;
  }
}, true);
form.addEventListener("submit", async event => {
  event.preventDefault();
  clearErrors();
  if (!baseline) { fieldError("기준 소스를 불러오세요.", "revision"); return; }
  const data = new FormData(form);
  const acceptance = [];
  for (const row of $("acceptance").children) {
    const input = row.querySelector("[name=argv]");
    try {
      const argv = JSON.parse(input.value);
      if (!Array.isArray(argv) || !argv.length || argv.some(arg => typeof arg !== "string" || !arg.trim())) throw new Error();
      acceptance.push({ argv, expected: row.querySelector("[name=expected]").value.trim() });
    } catch {
      fieldError("명령과 각 인자를 JSON 문자열 배열로 입력하세요.", "argv", input);
      input.focus();
      return;
    }
  }
  const values = Object.fromEntries(instructionFields.map(([name]) => [name, lines(data.get(name))]));
  const payload = {
    project: state.project, goal: data.get("goal").trim(), runner: "agent",
    harness: data.get("harness"), route_reason: data.get("route_reason").trim(),
    timeout_seconds: Number(data.get("timeout_seconds")), revision: baseline.revision, source_sha256: baseline.source_sha256,
    write_paths: data.getAll("write_path").map((path, index) => ({ path: path.trim(), sha256: data.getAll("write_sha")[index] })),
    acceptance, ...values,
  };
  const serialized = JSON.stringify(payload);
  if (draftBody !== serialized) { draftBody = serialized; draftKey = crypto.randomUUID(); }
  const epoch = taskEpoch;
  $("send").disabled = true;
  try {
    const result = await request("/tasks", { body: payload, headers: { "Idempotency-Key": draftKey } });
    if (epoch === taskEpoch) await selectTask(result.task_id);
  } catch (error) {
    if (epoch === taskEpoch) fieldError(error.message, error.status === 422 ? serverField(error.message) : null);
  } finally { if (epoch === taskEpoch) $("send").disabled = false; }
});

async function signedIn() {
  const epoch = ++authEpoch;
  await session();
  const data = await request("/projects");
  if (epoch !== authEpoch) return;
  $("login").hidden = true;
  $("workspace").hidden = false;
  state.projects = data.projects;
  const previous = sessionStorage.getItem("dashboard-project");
  const task = sessionStorage.getItem("dashboard-task");
  state.project = state.projects.includes(previous) ? previous : state.projects[0];
  savePreference("dashboard-project", state.project);
  newTask();
  if (previous === state.project && task) selectTask(task);
  loadTasks();
}

function signedOut() {
  if ($("workspace").hidden) return;
  authEpoch++;
  chatEpoch++;
  conversation = [];
  listEpoch++;
  const project = state.project;
  resetTask();
  savePreference("dashboard-project", project);
  form.reset();
  $("workspace").hidden = true;
  $("login").hidden = false;
  $("login-help").textContent = "바탕화면의 WSL Dev Harness 바로가기로 열면 자동 로그인됩니다.";
}

for (const [name, label] of instructionFields) {
  const control = el("textarea");
  control.name = name;
  control.rows = 2;
  control.required = name !== "required_outputs";
  control.placeholder = "한 줄에 한 항목";
  $("instructions").append(field(label, control));
}
$("logout").addEventListener("click", async () => {
  try { await request("/logout", { method: "POST" }); signedOut(); }
  catch (error) { if (error.status !== 401) tell(error.message); }
});
$("menu-toggle").addEventListener("click", () => drawer(!$("sidebar").classList.contains("open")));
$("backdrop").addEventListener("click", () => { drawer(false); $("menu-toggle").focus(); });
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && $("sidebar").classList.contains("open")) {
    drawer(false);
    $("menu-toggle").focus();
  }
});
$("new-task").addEventListener("click", () => { newTask(); $("chat-input").focus(); });
$("mobile-nav").addEventListener("click", event => { if (event.target.dataset.view) view(event.target.dataset.view); });
$("flow-toggle").addEventListener("click", event => {
  $("flow").hidden = !$("flow").hidden;
  event.currentTarget.textContent = $("flow").hidden ? "펼치기" : "접기";
  event.currentTarget.setAttribute("aria-expanded", String(!$("flow").hidden));
});
$("chat-form").addEventListener("submit", sendChat);
$("starter-prompts").addEventListener("click", event => {
  const text = event.target.closest("button")?.dataset.prompt;
  if (!text) return;
  $("chat-input").value = text;
  $("chat-form").requestSubmit();
});
$("chat-input").addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("chat-form").requestSubmit();
  }
});
$("close-order").addEventListener("click", () => { form.hidden = true; $("chat-input").focus(); });
for (const [control, panel] of [["view-flow", "desktopFlow"], ["view-detail", "desktopDetail"]]) {
  $(control).addEventListener("click", () => {
    const visible = $(control).getAttribute("aria-pressed") !== "true";
    $(control).setAttribute("aria-pressed", String(visible));
    $("workspace").dataset[panel] = String(visible);
  });
}
$("baseline").addEventListener("click", loadBaseline);
$("add-path").addEventListener("click", () => addPath().focus());
$("add-check").addEventListener("click", () => addCheck().focus());
mobile.addEventListener("change", () => { if (mobile.matches) $("flow").hidden = false; render(); });
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !$("workspace").hidden) {
    if (state.id) refresh(state.id, taskEpoch);
    inspector.recoverLogs();
    health();
  }
});
setInterval(() => { if (!document.hidden && !$("workspace").hidden) health(); }, 15000);
window.addEventListener("dashboard-session-ended", signedOut);
async function start() {
  const ticket = new URLSearchParams(location.hash.slice(1)).get("open");
  if (ticket) {
    history.replaceState(null, "", location.pathname + location.search);
    $("login-help").textContent = "Windows에서 시작한 열기 요청을 확인하고 있습니다.";
    try { await request("/open", { body: { ticket } }); }
    catch (error) {
      $("login-help").textContent = "바탕화면의 WSL Dev Harness 바로가기로 다시 열어 주세요.";
      $("login-error").textContent = error.message;
    }
  }
  try { await signedIn(); }
  catch (error) {
    if (error.status !== 401) $("login-error").textContent = error.message;
  }
}
start();
