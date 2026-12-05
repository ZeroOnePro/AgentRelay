import { copyText, el } from "./api.js";

export const mobile = matchMedia("(max-width: 767px)");
const states = {
  not_used: ["∅", "미사용"], queued: ["○", "대기"], running: ["●", "실행 중"],
  review_pending: ["◈", "승인 필요"], correction_pending: ["↺", "수정 지시 대기"],
  waiting_user: ["◇", "입력 필요"], blocked: ["◇", "차단됨"], succeeded: ["✓", "완료"], failed: ["✕", "실패"],
  interrupted: ["⚠", "중단됨 · 재개 필요"], cancelled: ["⊘", "취소됨"],
};
const aliases = {
  CREATED: "queued", PLANNING: "queued", VERIFYING: "running",
  pending: "queued", submitted: "running", submitting: "running", applying: "running",
  passed: "succeeded", escalated: "failed", timeout: "failed", log_limit: "failed",
};

export function stateLabel(value) {
  const key = aliases[value] || aliases[value?.toLowerCase()] || value?.toLowerCase();
  const [symbol, name] = states[key] || ["?", value || "상태 없음"];
  const label = el("span", "state");
  if (key) label.dataset.state = key;
  const signal = el("span", "signal", symbol);
  signal.setAttribute("aria-hidden", "true");
  label.append(signal, " " + name);
  return label;
}

const time = value => typeof value === "number" ? value * 1000 : Date.parse(value);

export function elapsed(node) {
  if (!node.started_at) return "—";
  const seconds = Math.max(0, Math.floor(((node.ended_at ? time(node.ended_at) : Date.now()) - time(node.started_at)) / 1000));
  if (!Number.isFinite(seconds)) return "—";
  return seconds < 60 ? seconds + "초" : Math.floor(seconds / 60) + "분 " + seconds % 60 + "초";
}

function svg(tag, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}

export function drawFlow(container, snapshot, selected, select) {
  if (!snapshot) {
    container.replaceChildren(el("p", "muted", "작업을 선택하면 실행 플로우가 표시됩니다."));
    return;
  }
  const { nodes, edges, acceptance } = snapshot;
  const vertical = mobile.matches;
  const maxRank = Math.max(0, ...nodes.map(node => node.rank));
  const maxLane = Math.max(0, ...nodes.map(node => node.lane));
  const width = vertical ? 156 : 140;
  const height = vertical ? 142 : 104;
  const gapX = vertical ? 44 : 58;
  const gapY = vertical ? 44 : 28;
  const margin = 14;
  const stageWidth = margin * 2 + (vertical ? maxLane : maxRank) * (width + gapX) + width + (vertical ? 38 : 0);
  const stageHeight = margin * 2 + (vertical ? maxRank : maxLane) * (height + gapY) + height + (vertical ? 0 : 37);
  const stage = el("div", "flow-stage");
  stage.style.width = stageWidth + "px";
  stage.style.height = stageHeight + "px";
  const geometry = new Map(nodes.map(node => [node.id, {
    x: margin + (vertical ? node.lane : node.rank) * (width + gapX),
    y: margin + (vertical ? node.rank : node.lane) * (height + gapY),
    state: node.state,
  }]));
  const diagram = svg("svg", { class: "flow-edges", width: stageWidth, height: stageHeight, "aria-hidden": "true" });
  const defs = svg("defs", {});
  for (const tone of ["idle", "run", "done"]) {
    const marker = svg("marker", { id: "arrow-" + tone, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 6, markerHeight: 6, orient: "auto" });
    marker.append(svg("path", { d: "M0 0L10 5L0 10Z", fill: "var(--" + tone + ")" }));
    defs.append(marker);
  }
  diagram.append(defs);
  for (const edge of edges) {
    const start = geometry.get(edge.from);
    const end = geometry.get(edge.to);
    if (!start || !end) continue;
    const correction = edge.kind === "correction";
    const feedback = edge.kind === "feedback";
    const tone = feedback || end.state === "running" ? "run"
      : start.state === "succeeded" && end.state === "succeeded" ? "done" : "idle";
    let path, labelX, labelY;
    if (correction) {
      if (vertical) {
        const right = stageWidth - margin;
        path = `M${start.x + width},${start.y + height * .75} C${right},${start.y + height * .75} ${right},${end.y + height * .75} ${end.x + width + 2},${end.y + height * .75}`;
        labelX = right - 20;
        labelY = (start.y + end.y) / 2 + height * .75;
      } else {
        const bottom = stageHeight - 12;
        const a = start.x + width / 2, b = end.x + width / 2;
        path = `M${a},${start.y + height} C${a},${bottom} ${a},${bottom} ${a - 16},${bottom} H${b + 16} C${b},${bottom} ${b},${bottom} ${b},${end.y + height + 2}`;
        labelX = (a + b) / 2;
        labelY = bottom - 4;
      }
    } else if (vertical) {
      const a = start.x + width / 2, b = end.x + width / 2;
      const mid = (start.y + height + end.y) / 2;
      path = `M${a},${start.y + height} C${a},${mid} ${b},${mid} ${b},${end.y - 2}`;
      labelX = (a + b) / 2 + 22;
      labelY = mid;
    } else {
      const a = start.y + height / 2, b = end.y + height / 2;
      const mid = (start.x + width + end.x) / 2;
      path = `M${start.x + width},${a} C${mid},${a} ${mid},${b} ${end.x - 2},${b}`;
      labelX = mid;
      labelY = (a + b) / 2 - 5;
    }
    diagram.append(svg("path", { d: path, stroke: "var(--" + tone + ")", "stroke-width": 2,
      fill: "none", "marker-end": "url(#arrow-" + tone + ")", ...(feedback && { "stroke-dasharray": "4 4" }) }));
    if (correction || feedback) {
      const label = svg("text", { x: labelX, y: labelY, "text-anchor": "middle", "font-size": 10, fill: "var(--text)" });
      label.textContent = correction ? "수정 지시" : "실시간";
      diagram.append(label);
    }
  }
  stage.append(diagram);
  const focused = container.contains(document.activeElement) && document.activeElement.dataset.focus;
  const buttons = new Map();
  for (const node of nodes) {
    const { x, y } = geometry.get(node.id);
    const card = el("article", "flow-node");
    card.dataset.state = node.state;
    if (node.id === selected) card.setAttribute("aria-current", "true");
    Object.assign(card.style, { left: x + "px", top: y + "px", width: width + "px", height: height + "px" });
    const pick = el("button", "", node.title);
    pick.type = "button";
    pick.dataset.focus = node.id;
    pick.setAttribute("aria-pressed", String(node.id === selected));
    pick.addEventListener("click", () => select(node.id));
    pick.addEventListener("keydown", event => {
      const directions = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
      const direction = directions[event.key];
      if (!direction) return;
      event.preventDefault();
      const [dx, dy] = direction;
      const target = nodes.filter(other => (dx ? Math.sign(geometry.get(other.id).x - x) === dx : Math.sign(geometry.get(other.id).y - y) === dy))
        .sort((a, b) => Math.hypot(geometry.get(a.id).x - x, geometry.get(a.id).y - y)
          - Math.hypot(geometry.get(b.id).x - x, geometry.get(b.id).y - y))[0];
      buttons.get(target?.id)?.focus();
    });
    buttons.set(node.id, pick);
    const status = el("div", "", "");
    status.append(stateLabel(node.state));
    if (node.kind === "acceptance") status.append(` · ${acceptance.passed}/${acceptance.total}`);
    const meta = el("div", "flow-meta");
    const timer = el("span", "", elapsed(node));
    timer.dataset.elapsed = node.id;
    meta.append(timer, [node.harness, node.model].filter(Boolean).join(" · "));
    if (node.job_ids.length > 1) meta.append(` · 작업 ${node.job_ids.length}개`);
    const copy = el("button", "copy-id mono", node.id.slice(0, 14));
    copy.type = "button";
    copy.title = node.id;
    copy.setAttribute("aria-label", node.id + " ID 복사");
    copy.addEventListener("click", async () => {
      try { await copyText(node.id); copy.textContent = "복사됨"; }
      catch (error) { copy.textContent = error.message; }
    });
    card.append(pick, status, meta, copy);
    stage.append(card);
  }
  container.replaceChildren(stage);
  if (focused) buttons.get(focused)?.focus({ preventScroll: true });
}
