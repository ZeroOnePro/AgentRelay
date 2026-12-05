import { copyText, el, request, taskPath } from "./api.js";
import { stateLabel } from "./flow.js";

const tabs = [["overview", "개요"], ["logs", "로그"], ["checks", "검증"], ["files", "변경 파일"], ["local", "로컬 승인"]];
const size = 65536;
const date = value => value ? new Date(typeof value === "number" ? value * 1000 : value).toLocaleString("ko-KR") : "—";

function button(text, action, className) {
  const element = el("button", className, text);
  element.type = "button";
  element.addEventListener("click", action);
  return element;
}

function field(label, input) {
  const wrapper = el("label", "", label);
  wrapper.append(input);
  return wrapper;
}

export function createInspector(root, command) {
  let snapshot, selection, tab = "overview", currentNode, renderKey;
  let log, review, sessionKey = 0;
  const head = el("header", "panel-head");
  head.append(el("h2", "", "상세"));
  const navigation = el("div", "tabs");
  navigation.setAttribute("role", "tablist");
  navigation.setAttribute("aria-label", "상세 탭");
  const content = el("section", "inspector-content");
  content.id = "detail-content";
  content.setAttribute("role", "tabpanel");
  content.tabIndex = 0;
  root.append(head, navigation, content);

  for (const [id, text] of tabs) {
    const control = button(text, () => open(id));
    control.id = "tab-" + id;
    control.dataset.tab = id;
    control.setAttribute("role", "tab");
    control.setAttribute("aria-controls", content.id);
    control.addEventListener("keydown", event => {
      const index = tabs.findIndex(([key]) => key === tab);
      const next = { ArrowLeft: (index + 4) % 5, ArrowRight: (index + 1) % 5, Home: 0, End: 4 }[event.key];
      if (next == null) return;
      event.preventDefault();
      open(tabs[next][0]);
      navigation.children[next].focus();
    });
    navigation.append(control);
  }

  function open(id) {
    tab = id;
    render();
  }

  function values(rows) {
    const list = el("dl");
    for (const [label, value, mono] of rows) {
      const item = el("dd", mono ? "mono" : "");
      item.append(value ?? "—");
      list.append(el("dt", "", label), item);
    }
    return list;
  }

  function overview() {
    const task = snapshot.task;
    content.append(values([
      ["담당 작업", task.goal], ["작업 ID", task.id, true],
      ["노드", currentNode?.title], ["상태", stateLabel(currentNode?.state || task.state)],
      ["시작", date(currentNode?.started_at)], ["종료", date(currentNode?.ended_at)],
      ["작업 지시", task.planner === "gpt" ? "GPT" : null],
      ["실행기", task.harness], ["실행 모델", currentNode?.model || task.model],
      ["선정 사유", task.route_reason], ["현재 사유", task.execution_reason],
    ]));
    const jobs = currentNode?.job_ids || [];
    if (!jobs.length) return;
    content.append(el("h3", "", "연결된 실행 작업"));
    for (const job of jobs) content.append(button(job, () => { log = null; openLog(job); }, "mono"));
  }

  function verification() {
    const { passed, total, items } = snapshot.acceptance;
    content.append(el("h3", "", `검증 ${passed}/${total} 통과`));
    for (const item of items) {
      const block = el("section");
      block.append(el("h3", "", "검증 " + item.index));
      block.append(values([
        ["argv", el("code", "", item.argv ? JSON.stringify(item.argv) : "—")],
        ["상태", stateLabel(item.state)], ["종료 코드", item.exit_code?.toString()],
        ["작업 ID", item.job_id ? button(item.job_id, () => openLog(item.job_id), "mono") : null],
      ]));
      content.append(block);
    }
  }

  function availableJobs() {
    const all = [...snapshot.nodes.flatMap(node => node.job_ids), ...snapshot.acceptance.items.map(item => item.job_id)];
    return [...new Set([...(currentNode?.job_ids || []), ...all].filter(Boolean))];
  }

  function openLog(job) {
    if (log?.job !== job) log = newLog(job);
    open("logs");
  }

  function newLog(job) {
    return { job, task: snapshot.task.id, next: 0, tail: { start: 0, text: "" }, history: null, error: "", wanted: false };
  }

  async function logPage(state, offset) {
    return request(taskPath(state.task) + "/logs?" + new URLSearchParams({ job_id: state.job, offset, limit: size }));
  }

  async function readTail(state) {
    if (state.loading) { state.wanted = true; return; }
    state.loading = true;
    try {
      do {
        state.wanted = false;
        const offset = state.next;
        const page = await logPage(state, offset);
        if (page.next_offset > offset) {
          const start = Math.floor((page.next_offset - 1) / size) * size;
          if (start !== state.tail.start) {
            const tail = await logPage(state, start);
            state.tail = { start, text: tail.output };
            state.next = tail.next_offset;
          } else {
            state.tail.text += page.output;
            state.next = page.next_offset;
          }
          if (state.next - offset >= size) state.wanted = true;
        }
        state.error = "";
      } while (state.wanted && state === log);
    } catch (error) { state.error = error.message; }
    finally {
      state.loading = false;
      if (state === log && tab === "logs") paintLog();
    }
  }

  async function older(state) {
    const start = Math.max(0, (state.history || state.tail).start - size);
    try {
      const page = await logPage(state, start);
      state.history = { start, text: page.output };
      state.error = "";
    } catch (error) { state.error = error.message; }
    if (state === log && tab === "logs") paintLog();
  }

  function paintLog() {
    const area = content.querySelector(".log-page");
    if (!area || !log) return;
    const shown = log.history || log.tail;
    area.querySelector("pre").textContent = shown.text || (log.loading ? "로그를 읽는 중…" : "기록된 로그가 없습니다.");
    area.querySelector(".error").textContent = log.error;
    area.querySelector("[data-older]").disabled = shown.start === 0;
    area.querySelector("[data-latest]").hidden = !log.history;
  }

  function logs() {
    const jobs = availableJobs();
    if (!jobs.length) {
      content.append(el("p", "muted", "아직 연결된 로그가 없습니다."));
      return;
    }
    if (!jobs.includes(log?.job)) log = newLog(jobs[0]);
    const choice = el("select", "mono");
    for (const id of jobs) choice.add(new Option(id, id));
    choice.value = log.job;
    choice.addEventListener("change", () => openLog(choice.value));
    const page = el("div", "log-page inspector-content");
    const previous = button("이전 로그 보기", () => older(log));
    previous.dataset.older = "";
    const latest = button("최신 로그 보기", () => { log.history = null; paintLog(); });
    latest.dataset.latest = "";
    const actions = el("div", "controls");
    actions.append(previous, latest);
    const error = el("p", "error");
    error.setAttribute("role", "alert");
    page.append(actions, error, el("pre"));
    content.append(field("실행 작업 ID", choice), page);
    paintLog();
    readTail(log);
  }

  function difference(file) {
    if (file.before_text == null) return el("pre", "", file.text);
    const before = file.before_text === "" ? [] : file.before_text.split("\n");
    const after = file.text.split("\n");
    let start = 0, suffix = 0;
    while (start < Math.min(before.length, after.length) && before[start] === after[start]) start++;
    while (suffix < Math.min(before.length, after.length) - start
      && before.at(-1 - suffix) === after.at(-1 - suffix)) suffix++;
    const output = el("pre");
    const prefix = before.slice(Math.max(0, start - 3), start).map(line => "  " + line).join("\n");
    const removed = before.slice(start, before.length - suffix).map(line => "- " + line).join("\n");
    const added = after.slice(start, after.length - suffix).map(line => "+ " + line).join("\n");
    const next = after.slice(after.length - suffix, after.length - suffix + 3).map(line => "  " + line).join("\n");
    if (prefix) output.append(prefix + "\n");
    if (removed) output.append(el("span", "diff-remove", removed + "\n"));
    if (added) output.append(el("span", "diff-add", added + "\n"));
    if (next) output.append(next);
    return output;
  }

  function files() {
    const candidate = snapshot.candidate;
    const identity = sessionKey;
    const status = snapshot.task.state.toLowerCase();
    if (candidate) {
      content.append(el("h3", "", "승인 필요"), el("p", "muted", "검토 대상 SHA-256"), el("code", "", candidate.sha256));
      const selected = el("select", "mono");
      selected.setAttribute("aria-label", "변경 파일");
      selected.add(new Option("변경 파일 선택", ""));
      for (const file of candidate.changed_files) selected.add(new Option(file.path, file.path));
      selected.value = review.path;
      const fileOutput = el("div", "inspector-content");
      const approve = button("승인 검토", () => confirmation("approve"), "primary");
      const showFile = async () => {
        const path = selected.value;
        review.path = path;
        if (!path) { fileOutput.replaceChildren(); return; }
        fileOutput.replaceChildren(el("p", "muted", "파일을 읽는 중…"));
        try {
          const file = await request(taskPath(snapshot.task.id) + "/candidate/file?" + new URLSearchParams({ path }));
          if (identity !== sessionKey || path !== selected.value) return;
          const item = candidate.changed_files.find(entry => entry.path === path);
          if (file.sha256 !== item.sha256) throw new Error("파일 해시가 변경되었습니다.");
          fileOutput.replaceChildren(el("code", "", file.sha256), difference(file));
          if (file.before_text == null) {
            fileOutput.prepend(el("p", "error", "기준 원문을 확인할 수 없습니다."));
            return;
          }
          review.seen.add(path);
          approve.disabled = review.seen.size !== candidate.changed_files.length;
        } catch (error) { fileOutput.replaceChildren(el("p", "error", error.message)); }
      };
      selected.addEventListener("change", showFile);
      if (candidate.changed_files.length) content.append(field("변경 파일", selected), fileOutput);
      else content.append(el("p", "muted", "변경 파일이 없습니다."));
      const actions = el("div", "controls");
      approve.disabled = review.seen.size !== candidate.changed_files.length;
      actions.append(approve, button("수정 지시", () => confirmation("resume")));
      content.append(actions);
      if (review.path) showFile();
    } else {
      content.append(el("p", "muted", "검토할 후보 파일이 없습니다."));
      if (snapshot.task.runner === "agent" && ["correction_pending", "interrupted"].includes(status)) {
        content.append(button("수정 지시", () => confirmation("resume")));
      }
    }
  }

  function confirmation(type) {
    if (content.querySelector(".confirmation")) return;
    const version = snapshot.state_version;
    const hash = snapshot.candidate?.sha256;
    const form = el("form", "confirmation inspector-content");
    const isApproval = type === "approve";
    form.append(el("h3", "", isApproval ? "후보 승인 확인" : "수정 지시 보내기"));
    if (isApproval) form.append(el("p", "", "이 SHA-256의 후보를 승인하고 반영을 요청합니다."), el("code", "", hash));
    const input = el("textarea");
    input.required = true;
    input.rows = 3;
    const submit = el("button", "primary", isApproval ? "이 후보 승인" : "수정 지시 전송");
    const error = el("p", "error");
    error.setAttribute("role", "alert");
    const actions = el("div", "controls");
    actions.append(submit, button("닫기", () => form.remove()));
    form.append(field(isApproval ? "검토 기록" : "수정 내용", input), actions, error);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (!input.value.trim()) { error.textContent = "내용을 입력하세요."; return; }
      submit.disabled = true;
      const argumentsByType = isApproval ? { reviewed_sha256: hash, review_notes: input.value.trim() }
        : { instruction: input.value.trim() };
      const failure = await command(type, argumentsByType, version);
      if (failure) error.textContent = failure;
      else form.remove();
      submit.disabled = false;
    });
    content.append(form);
    input.focus();
  }

  function local() {
    if (!snapshot.local_approvals.length) content.append(el("p", "muted", "연결된 로컬 승인이 없습니다."));
    for (const item of snapshot.local_approvals) {
      content.append(el("p", "", item.description));
      if (!item.cli_command) continue;
      content.append(el("pre", "", item.cli_command), button("CLI 명령 복사", async event => {
        const target = event.currentTarget;
        try { await copyText(item.cli_command); target.textContent = "복사됨"; }
        catch (error) { target.textContent = error.message; }
      }));
    }
  }

  function render() {
    const key = JSON.stringify([tab, snapshot?.task.id, selection, tab === "logs" ? [snapshot && availableJobs(), log?.job]
      : tab === "files" ? [snapshot?.state_version, snapshot?.candidate?.sha256]
      : tab === "checks" ? snapshot?.acceptance : tab === "local" ? snapshot?.local_approvals : [snapshot?.task, currentNode]]);
    if (key === renderKey) return;
    renderKey = key;
    sessionKey++;
    for (const control of navigation.children) {
      const active = control.dataset.tab === tab;
      control.setAttribute("aria-selected", String(active));
      control.tabIndex = active ? 0 : -1;
    }
    content.setAttribute("aria-labelledby", "tab-" + tab);
    content.replaceChildren();
    if (!snapshot) { content.append(el("p", "muted", "선택된 작업이 없습니다.")); return; }
    ({ overview, logs, checks: verification, files, local })[tab]();
  }

  return {
    update(next, selected) {
      const currentHash = next?.candidate?.sha256;
      if (next?.task.id !== snapshot?.task.id) { log = null; tab = "overview"; review = null; }
      if (!review || currentHash !== review.hash) review = { hash: currentHash, seen: new Set(), path: "" };
      snapshot = next;
      selection = selected;
      currentNode = snapshot?.nodes.find(node => node.id === selection);
      render();
    },
    open,
    logEvent(event) { if (log?.job === event.payload?.job_id && tab === "logs") readTail(log); },
    recoverLogs() { if (log && tab === "logs") readTail(log); },
  };
}
