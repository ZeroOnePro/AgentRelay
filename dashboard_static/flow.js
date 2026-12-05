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
  const maxRank = Math.max(0, ...nodes.map(node => node.rank));
  const maxLane = Math.max(0, ...nodes.map(node => node.lane));
  const width = 172;
  const height = mobile.matches ? 142 : 111;
  const gapX = 42;
  const gapY = 37;
  const margin = 14;
  const stageWidth = margin * 2 + maxLane * (width + gapX) + width + 43;
  const stageHeight = margin * 2 + maxRank * (height + gapY) + height;
  const stage = el("div", "flow-stage");
  stage.style.width = stageWidth + "px";
  stage.style.height = stageHeight + "px";
  const geometry = new Map(nodes.map(node => [node.id, {
    x: margin + node.lane * (width + gapX),
    y: margin + node.rank * (height + gapY),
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
      const right = stageWidth - margin;
      path = `M${start.x + width},${start.y + height * .75} C${right},${start.y + height * .75} ${right},${end.y + height * .75} ${end.x + width + 2},${end.y + height * .75}`;
      labelX = right - 16;
      labelY = (start.y + end.y) / 2 + height * .75;
    } else {
      const a = start.x + width / 2, b = end.x + width / 2;
      const mid = (start.y + height + end.y) / 2;
      path = `M${a},${start.y + height} C${a},${mid} ${b},${mid} ${b},${end.y - 2}`;
      labelX = (a + b) / 2 + 22;
      labelY = mid;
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
    if (node.started_at) {
      const timer = el("span", "flow-timer", elapsed(node));
      timer.dataset.elapsed = node.id;
      meta.append(timer);
    }
    const modelName = [node.harness === "codex_oss" ? "Codex OSS" : node.harness, node.model].filter(Boolean).join(" · ");
    if (modelName) {
      const modelLabel = el("span", "flow-model", modelName);
      modelLabel.title = modelName;
      meta.append(modelLabel);
    }
    if (node.job_ids.length > 1) meta.append(el("span", "", `작업 ${node.job_ids.length}개`));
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


export function drawTopology(container) {
  const figure = el("figure", "topology");
  const diagram = svg("svg", {
    viewBox: "0 0 324 586", role: "img", "aria-labelledby": "topology-title topology-description",
  });
  const title = svg("title", { id: "topology-title" });
  title.textContent = "WSL Dev Harness MCP 연결 구조";
  const details = svg("desc", { id: "topology-description" });
  details.textContent = "ChatGPT에서 Secure MCP Tunnel을 거쳐 로컬 MCP 서버에 연결합니다. " +
    "Cloudflare와 Tailscale 경로는 참고 구성입니다. 세 경로는 권한, 도구, 프로젝트 정책과 감사를 거칩니다.";
  const defs = svg("defs", {});
  for (const [id, color] of [["confirmed", "#74dbcd"], ["reference", "#a9a0cf"], ["shared", "#9fa5d0"]]) {
    const marker = svg("marker", { id: "topology-" + id, viewBox: "0 0 10 10", refX: 9, refY: 5,
      markerWidth: 6, markerHeight: 6, orient: "auto" });
    marker.append(svg("path", { d: "M0 0L10 5L0 10Z", fill: color }));
    defs.append(marker);
  }
  diagram.append(title, details, defs);
  const routes = [
    { x: 6, client: ["ChatGPT"], gateway: ["OpenAI", "Secure MCP", "Tunnel"], style: "confirmed" },
    { x: 115, client: ["Claude /", "Gemini"], gateway: ["Cloudflare", "Access JWT"], style: "reference" },
    { x: 224, client: ["Muse"], gateway: ["Tailscale", "Serve", "Bearer token"], style: "reference" },
  ];
  function line(path, style) {
    diagram.append(svg("path", { d: path, class: "topology-edge " + style, "marker-end": "url(#topology-" + style + ")" }));
  }
  function card(x, y, width, height, labels, style, caption) {
    const group = svg("g", { class: "topology-node " + style });
    group.append(svg("rect", { x, y, width, height, rx: 10 }));
    labels.forEach((label, index) => {
      const text = svg("text", { x: x + width / 2, y: y + (labels.length === 1 && !caption ? height / 2 + 4 : labels.length === 3 ? 17 + 14 * index : 22 + 15 * index),
        "text-anchor": "middle" });
      text.textContent = label;
      group.append(text);
    });
    if (caption) {
      const text = svg("text", { x: x + width / 2, y: y + height - 9, "text-anchor": "middle", class: "topology-caption" });
      text.textContent = caption;
      group.append(text);
    }
    diagram.append(group);
  }
  const y = 218;
  const layers = [
    ["Loopback MCP 서버", "127.0.0.1:8769/mcp"],
    ["도구 인증과 컨텍스트 확인", "등록된 호출 · 프로젝트 식별"],
    ["공유 도구와 프로젝트 정책", "권한 검사 · 실행 · 감사 기록"],
    ["등록된 프로젝트와 기기", "WSL 작업 공간 · 승인된 로컬 기기"],
  ];
  routes.forEach(({ x, style }) => {
    const mid = x + 47;
    const landing = style === "confirmed" ? 119 : x === 115 ? 162 : 205;
    line(`M${mid},57 V86`, style);
    line(`M${mid},145 V170 Q${mid},183 ${(mid + landing) / 2},183 Q${landing},183 ${landing},198 V218`, style);
  });
  layers.slice(1).forEach((_, index) => line(`M162,${y + 89 * index + 61} V${y + 89 * (index + 1)}`, "shared"));
  routes.forEach(({ x, client, gateway, style }) => {
    card(x, 5, 94, 52, client, style);
    card(x, 86, 94, 59, gateway, style);
  });
  layers.forEach(([label, detail], index) => card(47, y + 89 * index, 230, 61, [label], "shared", detail));
  const caption = el("figcaption", "topology-legend");
  caption.append(el("span", "confirmed", "운영 경로"), el("span", "reference", "참고 구성 · 미확인"));
  figure.append(caption, diagram);
  container.replaceChildren(figure);
}
