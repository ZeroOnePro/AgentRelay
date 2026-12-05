const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const path = require("node:path");
const readline = require("node:readline");
const test = require("node:test");

let chromium;
try { ({ chromium } = require(process.env.DASHBOARD_PLAYWRIGHT || "playwright")); }
catch (error) { if (error.code !== "MODULE_NOT_FOUND") throw error; }

const root = path.resolve(__dirname, "..");
const cases = [
  ["desktop", { width: 1440, height: 900 }],
  ["mobile", { width: 390, height: 844 }],
];

for (const [name, viewport] of cases) {
  test(`Dashboard review, approval and refresh on ${name}`, {
    skip: !chromium && "Playwright is not installed", timeout: 35000,
  }, async t => {
    const child = spawn(process.env.DASHBOARD_PYTHON || "python3",
      ["-B", "tests/dashboard_browser_fixture.py"], { cwd: root, stdio: ["pipe", "pipe", "inherit"] });
    let browser;
    t.after(async () => {
      await browser?.close();
      if (child.exitCode !== null) return;
      const exit = once(child, "exit");
      child.stdin.end("stop\n");
      const kill = setTimeout(() => child.kill(), 7000);
      try { await exit; } finally { clearTimeout(kill); }
    });
    const lines = readline.createInterface({ input: child.stdout })[Symbol.asyncIterator]();
    const startup = await lines.next();
    assert.equal(startup.done, false, "temporary dashboard started");
    const { url, ticket } = JSON.parse(startup.value);
    browser = await chromium.launch({ headless: true });
    const context = await browser.newContext({
      viewport, isMobile: name === "mobile", hasTouch: name === "mobile", serviceWorkers: "block",
      reducedMotion: "reduce",
    });
    await context.route("**/*", route => route.request().url().startsWith(url + "/") ? route.continue() : route.abort());
    const page = await context.newPage();
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => { if (message.type() === "error" && !/401|409/.test(message.text())) errors.push(message.text()); });
    await page.goto(url + "/#open=" + ticket, { waitUntil: "domcontentloaded" });
    const chat = page.getByLabel("프로젝트에 지시하기");
    await chat.waitFor();
    const welcome = await page.locator(".welcome").boundingBox();
    const composer = await page.locator("#chat-form").boundingBox();
    assert.ok(composer.y - welcome.y - welcome.height < 45, "starter and composer should be adjacent");
    if (process.env.DASHBOARD_VISUAL_DIR) {
      await page.screenshot({ path: path.join(process.env.DASHBOARD_VISUAL_DIR, name + "-empty.png") });
    }
    await page.getByRole("button", { name: "남은 작업", exact: true }).click();
    if (name === "desktop") assert.equal(await page.locator("#view-flow").getAttribute("aria-pressed"), "true");
    await page.getByText("Demo에 남은 작업이 1건 있습니다.").waitFor();
    await page.locator(".answer-tasks").getByText("Confirm server version").waitFor();
    assert.equal(await page.locator(".answer-tasks").getByText("Check startup").count(), 0);
    if (process.env.DASHBOARD_VISUAL_DIR) {
      await page.screenshot({ path: path.join(process.env.DASHBOARD_VISUAL_DIR, name + "-answer.png") });
    }
    assert.equal(await page.locator("#order").count(), 0);
    const submitted = page.waitForRequest(request => request.url().endsWith("/api/v1/tasks") && request.method() === "POST");
    await chat.fill("Set value to 2");
    await chat.press("Enter");
    await page.locator(".chat-plan").getByText("app.py", { exact: true }).waitFor();
    await page.locator(".chat-check-plan").getByText(/python 프로젝트/).waitFor();
    if (name === "desktop") {
      const flow = await page.locator("#flow-panel").boundingBox();
      const chatPanel = await page.locator("#chat-panel").boundingBox();
      assert.ok(flow.x >= chatPanel.x + chatPanel.width - 1 && Math.abs(flow.y - chatPanel.y) < 3,
        "the automatically opened flow belongs beside the chat");
    }
    const body = (await submitted).postDataJSON();
    assert.equal(body.goal, "Set value to 2");
    assert.match(body.plan_id, /^[A-Za-z0-9_-]{32}$/);
    assert.deepEqual(body.steps, ["app.py의 value를 2로 바꾼다."]);
    assert.equal(body.write_paths[0].path, "app.py");
    assert.equal(Object.hasOwn(body, "acceptance"), false);
    await page.locator("#connection[data-state=online]").waitFor();
    await page.locator("#top-task [data-state=queued]").waitFor();
    await page.getByRole("button", { name: "작업 취소" }).waitFor();
    if (name === "mobile") await page.getByRole("button", { name: "플로우", exact: true }).click();
    await page.locator(".flow-node[data-state=queued]").getByRole("button", { name: "Codex", exact: true }).waitFor();
    child.stdin.write("start\n");
    await page.locator(".flow-node[data-state=running]").getByRole("button", { name: "Codex", exact: true }).waitFor();
    await page.locator("#top-task [data-state=review_pending]").waitFor();
    assert.equal(await page.locator(".flow-node[data-state=review_pending]").count() >= 1, true);
    await page.getByRole("button", { name: "GPT 작업 지시", exact: true }).waitFor();
    await page.getByRole("button", { name: "연결 구조", exact: true }).click();
    const topology = page.getByRole("img", { name: "WSL Dev Harness MCP 연결 구조" });
    await topology.waitFor();
    assert.equal(await topology.locator(".topology-edge.reference").count(), 4);
    if (process.env.DASHBOARD_VISUAL_DIR) {
      await page.screenshot({ path: path.join(process.env.DASHBOARD_VISUAL_DIR, name + "-topology.png") });
    }
    await page.getByRole("button", { name: "작업 흐름", exact: true }).click();
    const agent = page.getByRole("button", { name: "Codex", exact: true });
    const card = agent.locator("..");
    await card.locator(".flow-model").evaluate(node => { node.textContent = "Codex OSS · qwen3.6:codex-ctx32k-6f7983cafbe272cb"; });
    const outer = await card.boundingBox();
    const copy = await card.locator(".copy-id").boundingBox();
    assert.ok(copy.y + copy.height <= outer.y + outer.height, "the copy button stays inside a card with a long model name");
    await agent.focus();
    await agent.press("ArrowDown");
    assert.notEqual(await page.evaluate(() => document.activeElement.textContent), "Codex");
    await agent.click();
    await page.getByRole("tab", { name: "검증", exact: true }).click();
    await page.locator("#detail-content").getByText("검증 2/2 통과").waitFor();
    await page.getByRole("tab", { name: "로그", exact: true }).click();
    await page.locator("#detail-content select").selectOption({ index: 1 });
    await page.locator(".log-page pre").getByText("latest log").waitFor();
    await page.getByRole("button", { name: "이전 로그 보기" }).click();
    await page.locator(".log-page pre").getByText(/^old log/).waitFor();
    assert.equal(Buffer.byteLength(await page.locator(".log-page pre").textContent()), 65536);
    await page.getByRole("button", { name: "최신 로그 보기" }).click();
    child.stdin.write("append\n");
    await page.locator(".log-page pre").getByText(/streamed log/).waitFor();
    if (name === "mobile") await page.getByRole("button", { name: "채팅", exact: true }).click();
    await chat.fill("변경 검토");
    await chat.press("Enter");
    await page.getByRole("tab", { name: "변경 파일" }).waitFor();
    await page.getByRole("combobox", { name: "변경 파일", exact: true }).selectOption("app.py");
    await page.locator(".diff-remove").getByText("- value = 1").waitFor();
    await page.locator(".diff-add").getByText("+ value = 2").waitFor();
    await page.getByRole("button", { name: "승인 검토" }).click();
    const hash = await page.locator(".confirmation code").textContent();
    assert.match(hash, /^[a-f0-9]{64}$/);
    await page.getByLabel("검토 기록").fill("Reviewed exact candidate and independent check");
    await page.route("**/commands", route => route.continue({
      postData: JSON.stringify({ ...route.request().postDataJSON(), expected_state_version: "stale-test-version" }),
    }), { times: 1 });
    await page.getByRole("button", { name: "이 후보 승인" }).click();
    await page.locator("#workspace-error").getByText("Task or worker state changed").waitFor();
    await page.locator("#top-task [data-state=review_pending]").waitFor();
    const posted = page.waitForRequest(request => request.url().endsWith("/commands"));
    await page.getByRole("button", { name: "이 후보 승인" }).click();
    assert.equal((await posted).postDataJSON().reviewed_sha256, hash);
    await page.locator("#top-task [data-state=succeeded]").waitFor();
    child.stdin.write("verify\n");
    assert.equal(JSON.parse((await lines.next()).value).source, "value = 2\n");
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.locator("#top-task [data-state=succeeded]").waitFor();
    await page.locator("#messages").getByText("Set value to 2", { exact: true }).waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth === innerWidth), true);
    assert.deepEqual(errors, []);
  });
}
