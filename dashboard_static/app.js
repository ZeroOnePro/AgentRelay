import { closeEvents, el, request, session, subscribe, taskPath } from "./api.js";
import { drawTopology, drawFlow, elapsed, mobile, stateLabel } from "./flow.js";
import { createInspector } from "./inspector.js";

const $ = id => document.getElementById(id);
const activeStates = new Set(["created", "planning", "pending", "queued", "running", "verifying", "review_pending", "correction_pending"]);
const state = { projects: [], project: null, providers: [], tasks: [], id: null, snapshot: null, node: null, next: null, messages: [] };
let listEpoch = 0, taskEpoch = 0, authEpoch = 0, notice, refreshAfter, renderedFlow, renderedMessages;
let snapshotRequest = 0;
let flowMode = "run";
let chatEpoch = 0, chatBusy = false, conversation = [], flowNotice = "", draft = null, conversationId = null;
const inspector = createInspector($("inspector"), command);
function button(text, action, className) {
  const control = el("button", className, text);
  control.type = "button";
  control.addEventListener("click", action);
  return control;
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
  const providers = heading("AI 실행기");
  providers.classList.add("project-list");
  for (const provider of state.providers) {
    const row = el("div", "project-row");
    row.append(el("span", "project-mark", provider.name.slice(0, 1).toUpperCase()),
      el("span", "", provider.name), el("span", "muted", provider.ready ? "준비" : "미연결"));
    row.title = (provider.capabilities || []).join(", ");
    providers.append(row);
  }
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
  $("task-list").replaceChildren(projects, ...[providers, ongoing, history].filter(section => section.children.length > 1));
}

async function loadProviders() {
  const project = state.project;
  state.providers = [];
  if (!project) return;
  try {
    const data = await request("/providers?" + new URLSearchParams({project}));
    if (state.project !== project || $("workspace").hidden) return;
    state.providers = data.providers;
    sidebar();
  } catch { /* Older server or unavailable provider discovery: do not invent readiness. */ }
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
  newTask(true);
  loadTasks();
  loadProviders();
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

function newTask(restore = false) {
  resetTask();
  chatEpoch++;
  chatBusy = false;
  conversation = [];
  const key = "dashboard-conversation:" + state.project;
  const saved = restore && state.project ? sessionStorage.getItem(key) : null;
  conversationId = saved && /^[a-f0-9]{32}$/.test(saved) ? saved : crypto.randomUUID().replaceAll("-", "");
  if (state.project) savePreference(key, conversationId);
  flowNotice = "";
  $("chat-input").value = "";
  $("chat-send").disabled = false;
  draft = null;
  $("chat-form").hidden = !state.project;
  view("chat");
  drawer(false);
  render();
  health();
  if (saved) return restoreConversation(state.project, conversationId, chatEpoch);
}

async function restoreConversation(project, id, epoch) {
  chatWorking(true);
  try {
    const data = await request("/conversations/" + encodeURIComponent(id) + "?" + new URLSearchParams({ project }));
    if (epoch !== chatEpoch || id !== conversationId) return;
    conversation = data.messages.map(m => m.role === "user" ? { user: true, text: m.text }
      : { answer: true, text: m.text });
  } catch (error) {
    if (epoch === chatEpoch) tell(error.message);
  } finally {
    if (epoch === chatEpoch) { chatWorking(false); render(); }
  }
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
  $("flow-chat-status").textContent = flowNotice;
  $("flow-chat-status").hidden = flowMode !== "run" || !flowNotice;
  $("flow").hidden = flowMode !== "run" || !snap && Boolean(flowNotice);
  $("topology").hidden = flowMode !== "topology";
  const messages = conversation.length ? [...conversation]
    : [...(snap ? [{ text: snap.task.goal }] : []), ...state.messages];
  const isEmpty = !messages.length;
  $("chat-panel").dataset.empty = String(isEmpty && !state.id);
  $("starter-prompts").hidden = !isEmpty || !state.project || Boolean(state.id);
  if (isEmpty) {
    messages.push({ welcome: true, project: state.id ? null : state.project, text: state.id
      ? "작업 기록을 읽는 중…" : state.project ? "무엇을 할까요?" : "프로젝트를 선택하세요." });
  }
  const messageKey = JSON.stringify([messages, draft?.key, chatBusy]);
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
  if (snap?.candidate) actions.push(button("변경 검토", openReview));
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
  if (entry.plan) block.append(planCard(entry.plan));
  if (entry.review && state.id === entry.review) block.append(button("변경 검토", openReview));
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

function planCard(plan) {
  const card = el("section", "chat-plan");
  const size = { small: "작은 작업", medium: "중간 작업", large: "큰 작업" }[plan.difficulty];
  card.append(el("h3", "", plan.draft.goal),
    el("p", "muted", [plan.planner + " 지시", plan.name + " 실행", size, plan.reason].filter(Boolean).join(" · ")));
  const paths = plan.draft.write_paths.map(item => item.path);
  const scope = el("p", "", paths.length ? "수정 범위 " : "파일 변경 없이 확인합니다.");
  for (const path of paths) scope.append(el("code", "", path));
  card.append(scope);
  const instructions = el("details", "gpt-plan-steps");
  const steps = el("ol", "chat-check-plan");
  for (const step of plan.draft.steps) steps.append(el("li", "", step));
  instructions.append(el("summary", "", "GPT 작업 지시 보기"), steps);
  card.append(instructions);
  const checks = el("ul", "chat-check-plan");
  for (const check of plan.verification) checks.append(el("li", "", check));
  card.append(el("h3", "", "자동 검증"), checks);
  if (draft === plan) {
    const action = button("다시 접수", () => executeDraft(plan), "primary");
    action.hidden = chatBusy;
    card.append(action);
  }
  return card;
}

function chatWorking(busy) {
  chatBusy = busy;
  $("chat-send").disabled = busy;
}

async function executeDraft(plan) {
  if (chatBusy || draft !== plan || plan.draft.project !== state.project) return;
  const epoch = chatEpoch;
  chatWorking(true);
  flowNotice = "작업을 접수하고 있습니다.";
  openDesktopFlow();
  render();
  try {
    const result = await request("/tasks", { body: plan.draft, headers: { "Idempotency-Key": plan.key } });
    if (epoch !== chatEpoch) return;
    draft = null;
    conversation.push({ answer: true, text: mobile.matches
      ? "작업을 접수했습니다. 플로우 탭에서 진행 상황을 볼 수 있습니다."
      : "작업을 접수했습니다. 오른쪽 플로우에서 진행 상황을 볼 수 있습니다." });
    await selectTask(result.task_id);
  } catch (error) {
    if (epoch === chatEpoch) {
      flowNotice = "작업을 접수하지 못했습니다.";
      conversation.push({ answer: true, text: error.message });
    }
  } finally {
    if (epoch === chatEpoch) {
      chatWorking(false);
      render();
    }
  }
}

const abandon = /^(?:이 |현재 )?(?:작업 |계획 )?(?:취소|취소해(?:줘|라|요)?|중지|그만)[.!? ]*$/i;
const reviewRequest = /^(?:변경 검토|후보 검토|승인해(?:줘|라|요)?|후보 승인)[.!? ]*$/i;

function openReview() {
  if (mobile.matches) view("inspector");
  else if ($("view-detail").getAttribute("aria-pressed") !== "true") $("view-detail").click();
  inspector.open("files");
}

async function chatCommand(type, args = {}) {
  if (!state.snapshot) {
    conversation.push({ answer: true, text: "먼저 대상 작업을 선택해 주세요." });
    render();
    return;
  }
  const epoch = chatEpoch;
  chatWorking(true);
  render();
  const failure = await command(type, args);
  if (epoch !== chatEpoch) return;
  conversation.push({ answer: true, text: failure || (type === "cancel" ? "작업 취소를 요청했습니다." : "수정 지시를 보냈습니다.") });
  chatWorking(false);
  render();
}

async function sendChat(event) {
  event.preventDefault();
  const input = $("chat-input");
  const message = input.value.trim();
  if (!message || !state.project || chatBusy) return;
  const id = conversationId;
  const epoch = chatEpoch;
  const project = state.project;
  input.value = "";
  tell("");
  conversation.push({ user: true, text: message });
  if (abandon.test(message)) {
    if (draft && !state.id) {
      draft = null;
      flowNotice = "실행 계획을 취소했습니다.";
      conversation.push({ answer: true, text: "이 계획을 취소했습니다." });
      render();
    } else await chatCommand("cancel");
    return;
  }
  if (reviewRequest.test(message)) {
    if (state.snapshot?.candidate) {
      openReview();
      conversation.push({ answer: true, text: "후보의 변경 파일을 열었습니다. 변경을 확인한 뒤 반영을 승인할 수 있습니다." });
    } else conversation.push({ answer: true, text: "아직 검토할 변경 후보가 없습니다." });
    render();
    return;
  }
  draft = null;
  chatWorking(true);
  flowNotice = "AI가 요청을 분석하고 있습니다.";
  openDesktopFlow();
  const waiting = { system: true, text: "지시를 확인하고 있습니다…" };
  conversation.push(waiting);
  render();
  try {
    const result = await request("/chat", { body: { project, message, conversation_id: id, ...(state.id && { task_id: state.id }) } });
    if (epoch !== chatEpoch) return;
    if (result.kind === "answer") {
      flowNotice = result.clarification ? "추가 설명을 기다리고 있습니다."
        : "AI 응답 완료";
      conversation.push({ answer: true, text: result.text, tasks: result.tasks, activity: result.activity });
    } else if (result.kind === "correction" && state.id === result.task_id) {
      conversation.push({ answer: true, text: "GPT가 수정 지시를 정리해 기존 작업으로 보냅니다." });
      await chatCommand("resume", { instruction: result.instruction });
    } else if (result.ready) {
      draft = { ...result, key: crypto.randomUUID() };
      conversation = conversation.filter(entry => entry !== waiting);
      conversation.push({ answer: true, text: "이 범위에서 작업을 시작하겠습니다.", plan: draft });
      chatWorking(false);
      await executeDraft(draft);
    } else {
      flowNotice = "실행 준비 차단 · 채팅에서 사유를 확인하세요.";
      conversation.push({ answer: true, text: "실행 요청으로 판단했지만 이 프로젝트에서 승인된 실행기를 사용할 수 없습니다. " + (result.blocked_reason || "") });
    }
  } catch (error) {
    if (epoch === chatEpoch) {
      flowNotice = "요청 확인 중 오류가 발생했습니다.";
      conversation.push({ answer: true, text: error.message });
      if (!input.value) input.value = message;
    }
  } finally {
    if (epoch === chatEpoch) {
      conversation = conversation.filter(entry => entry !== waiting).slice(-60);
      chatWorking(false);
      render();
    }
  }
}

function applySnapshot(next) {
  if (next.task.id !== state.id) return;
  const previous = state.snapshot;
  if (previous && next.last_seq < previous.last_seq) return;
  state.snapshot = next;
  const outcome = next.task.state.toLowerCase();
  if ((!previous || previous.task.state !== next.task.state) && outcome === "correction_pending" && next.task.execution_reason) {
    const reason = next.task.execution_reason.replace(/^GPT corrective agent\.resume required:\s*/, "");
    const entry = { answer: true, text: "수정 지시 대기 · " + reason };
    if (conversation.length) conversation.push(entry);
    else state.messages.push(entry);
  }
  if (previous && previous.task.state !== next.task.state && ["succeeded", "failed", "cancelled", "interrupted"].includes(outcome)) {
    const result = stateLabel(next.task.state).textContent.trim();
    const counts = next.acceptance.total ? ` · 검증 ${next.acceptance.passed}/${next.acceptance.total} 통과` : "";
    const entry = { answer: true, text: result + counts };
    if (conversation.length) conversation.push(entry);
    else state.messages.push(entry);
  }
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
        const entry = { system: type !== "candidate.ready", answer: type === "candidate.ready", text: message,
          ...(type === "candidate.ready" && { review: id }) };
        if (conversation.length) conversation = [...conversation.slice(-99), entry];
        else state.messages = [...state.messages.slice(-99), entry];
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
  flowNotice = "";
  state.id = id;
  savePreference("dashboard-task", id);
  const epoch = taskEpoch;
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
  await newTask(true);
  if (epoch !== authEpoch) return;
  if (previous === state.project && task) selectTask(task);
  loadTasks();
  loadProviders();
}

function signedOut() {
  if ($("workspace").hidden) return;
  authEpoch++;
  chatEpoch++;
  conversation = [];
  conversationId = null;
  state.providers = [];
  listEpoch++;
  const project = state.project;
  resetTask();
  savePreference("dashboard-project", project);
  draft = null;
  $("workspace").hidden = true;
  $("login").hidden = false;
  $("login-help").textContent = "바탕화면의 WSL Dev Harness 바로가기로 열면 자동 로그인됩니다.";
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
function selectFlowMode(mode) {
  flowMode = mode;
  $("show-run-flow").setAttribute("aria-pressed", String(mode === "run"));
  $("show-topology").setAttribute("aria-pressed", String(mode === "topology"));
  render();
}
drawTopology($("topology"));
$("show-run-flow").addEventListener("click", () => selectFlowMode("run"));
$("show-topology").addEventListener("click", () => selectFlowMode("topology"));
function openDesktopFlow() {
  if (flowMode !== "run") selectFlowMode("run");
  if (!mobile.matches && $("view-flow").getAttribute("aria-pressed") !== "true") $("view-flow").click();
}
$("flow-toggle").addEventListener("click", () => $("view-flow").click());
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
for (const [control, panel] of [["view-flow", "desktopFlow"], ["view-detail", "desktopDetail"]]) {
  $(control).addEventListener("click", () => {
    const visible = $(control).getAttribute("aria-pressed") !== "true";
    $(control).setAttribute("aria-pressed", String(visible));
    $("workspace").dataset[panel] = String(visible);
  });
}
mobile.addEventListener("change", render);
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
