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
    const { url, token } = JSON.parse(startup.value);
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
    await page.goto(url, { waitUntil: "domcontentloaded" });
    await page.getByLabel("로컬 액세스 토큰").fill(token);
    await page.getByRole("button", { name: "로그인", exact: true }).click();
    try { await page.locator("select[name=harness] option:checked").waitFor({ state: "attached" }); }
    catch (error) { throw new Error(JSON.stringify({ errors, login: await page.locator("#login-error").textContent(), workspace: await page.locator("#workspace-error").textContent() }), { cause: error }); }
    assert.equal(await page.locator("select[name=harness]").inputValue(), "codex_oss");
    assert.equal(await page.locator("option[value=claude_code]").isDisabled(), true);
    await page.getByLabel("목표", { exact: true }).fill("Set value to 2");
    await page.getByLabel("선정 사유").fill("Explicit browser test operator choice");
    await page.getByText("작업 지시 상세", { exact: true }).click();
    await page.getByRole("button", { name: "기준 소스 불러오기" }).click();
    await page.waitForFunction(() => document.querySelector('[name="revision"]').value.length >= 40);
    await page.getByRole("button", { name: "경로 추가" }).click();
    await page.getByLabel("프로젝트 상대 경로").fill("app.py");
    assert.match(await page.getByLabel("SHA-256", { exact: true }).inputValue(), /^[a-f0-9]{64}$/);
    await page.getByLabel("명령 인자(JSON 배열)").fill(JSON.stringify(
      ["python3", "-c", 'assert open("app.py").read().strip()=="value = 2"']));
    await page.getByLabel("기대 결과").fill("exit 0");
    for (const label of ["수행 단계", "인터페이스", "금지 사항", "예외 상황", "중단·상신 조건", "제출 증거"]) {
      await page.getByLabel(label, { exact: true }).fill("Keep changes within the explicit file and verify.");
    }
    await page.getByLabel("필수 산출물").fill("app.py");
    await page.getByRole("button", { name: "작업 전송" }).click();
    await page.locator("#connection[data-state=online]").waitFor();
    await page.locator("#top-task [data-state=queued]").waitFor();
    await page.getByRole("button", { name: "작업 취소" }).waitFor();
    if (name === "mobile") await page.getByRole("button", { name: "플로우", exact: true }).click();
    await page.locator(".flow-node[data-state=queued]").getByRole("button", { name: "Codex", exact: true }).waitFor();
    child.stdin.write("start\n");
    await page.locator(".flow-node[data-state=running]").getByRole("button", { name: "Codex", exact: true }).waitFor();
    await page.locator("#top-task [data-state=review_pending]").waitFor();
    assert.equal(await page.locator(".flow-node[data-state=review_pending]").count() >= 1, true);
    const agent = page.getByRole("button", { name: "Codex", exact: true });
    await agent.focus();
    await agent.press(name === "mobile" ? "ArrowDown" : "ArrowRight");
    assert.notEqual(await page.evaluate(() => document.activeElement.textContent), "Codex");
    await agent.click();
    await page.getByRole("tab", { name: "검증", exact: true }).click();
    await page.locator("#detail-content").getByText("검증 1/1 통과").waitFor();
    await page.getByRole("tab", { name: "로그", exact: true }).click();
    await page.locator(".log-page pre").getByText("latest log").waitFor();
    await page.getByRole("button", { name: "이전 로그 보기" }).click();
    await page.locator(".log-page pre").getByText(/^old log/).waitFor();
    assert.equal(Buffer.byteLength(await page.locator(".log-page pre").textContent()), 65536);
    await page.getByRole("button", { name: "최신 로그 보기" }).click();
    child.stdin.write("append\n");
    await page.locator(".log-page pre").getByText(/streamed log/).waitFor();
    await page.getByRole("tab", { name: "변경 파일" }).click();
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
    await page.locator("#messages").getByText("Set value to 2").waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth === innerWidth), true);
    assert.deepEqual(errors, []);
  });
}
