/* Free UI regression: all model responses are intercepted; no provider calls. */
const { chromium } = require("../.tools/node_modules/playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const { spawn } = require("node:child_process");
const root = path.resolve(__dirname, "..");
const base = "http://127.0.0.1:8767";
const { fixture, teamCase } = require("./fixtures/model-ui.cjs");
const directory = fs.mkdtempSync(path.join(os.tmpdir(), "aftercare-model-ui-"));
let browser,
  server,
  job = null,
  available = true,
  startBody,
  runBody;
const errors = [];
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  server = spawn(
    "python",
    ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8767"],
    {
      cwd: root,
      windowsHide: true,
      env: {
        ...process.env,
        APP_DATA_DIR: directory,
        AGENT_MODE: "demo",
        LLM_API_KEY: "",
        LLM_MODEL: "",
      },
      stdio: "ignore",
    },
  );
  let healthy = false;
  for (let i = 0; i < 100; i++) {
    try {
      if ((await fetch(base + "/api/health")).ok) {
        healthy = true;
        break;
      }
    } catch {}
    await wait(200);
  }
  assert.ok(healthy, "isolated server not ready");
  const catalog = await (await fetch(base + "/api/model-evaluations")).json();
  browser = await chromium.launch({ channel: "msedge", headless: true });
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1000 },
    acceptDownloads: true,
  });
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text());
  });
  await page.route("**/api/config", async (route) => {
    const original = await (await route.fetch()).json();
    await route.fulfill({
      json: {
        ...original,
        mode: "llm",
        model: "browser-test-model",
        model_configured: true,
      },
    });
  });
  await page.route("**/api/model-evaluations**", async (route) => {
    const request = route.request(),
      url = new URL(request.url());
    if (url.pathname.endsWith("/report")) {
      await route.fulfill({
        json: job,
        headers: {
          "Content-Disposition": 'attachment; filename="browser-report.json"',
        },
      });
      return;
    }
    if (request.method() === "POST" && url.pathname.endsWith("/cancel")) {
      job.status = "cancelled";
      job.cases = structuredClone(fixture.cases.slice(0, 2));
      job.cases[1].passed = false;
      job.cases[1].failures = ["plan.quantity"];
      job.cases[1].assertions.push({
        check: "plan.quantity",
        expected: 1,
        actual: 2,
        passed: false,
      });
      job.summary = { ...fixture.summary, completed: 2, passed: 1 };
      job.calls_reserved = 5;
    } else if (request.method() === "POST") {
      startBody = request.postDataJSON();
      job = {
        ...structuredClone(fixture),
        status: "running",
        case_ids: startBody.case_ids,
        max_calls: startBody.max_calls,
        cases: [],
        calls_reserved: 0,
        summary: {
          completed: 0,
          passed: 0,
          tokens: 0,
          p50_latency_ms: 0,
          p95_latency_ms: 0,
        },
        current_case: startBody.case_ids[0],
      };
    }
    await route.fulfill({
      json: {
        ...catalog,
        available,
        model: "browser-test-model",
        job,
        running: job?.status === "running",
      },
    });
  });
  await page.route("**/api/runs", async (route) => {
    if (route.request().method() !== "POST") {
      await route.continue();
      return;
    }
    runBody = route.request().postDataJSON();
    const row = fixture.cases[0];
    await route.fulfill({
      status: 201,
      json: {
        id: "run_browser",
        mode: "llm",
        strategy: runBody.strategy,
        status: "awaiting_approval",
        message: runBody.message,
        plan: row.plan,
        response: "规则核验通过，等待确认。",
        assessment: {
          item_name: "USB-C 数据线",
          amount_cents: 4900,
          policies: [],
        },
        events: row.events,
        model_calls: row.model_calls,
        usage: row.usage,
        receipt: null,
        approval_token: "browser-only",
      },
    });
  });
  await page.goto(base);
  await page.locator(".order-card").first().waitFor();
  assert.equal(await page.locator("#strategy").inputValue(), "multi");
  await page.locator("#message").fill("别取消整单，只退一条充电线，键盘保留。");
  await page.locator("#send").click();
  await page.locator(".interpretation-card").waitFor();
  assert.equal(runBody.strategy, "multi");
  assert.match(await page.locator(".interpretation-card").innerText(), /I1002/);
  // Synthetic role reports test rendering without provider requests.
  const replay = {
    id: "run_team_replay",
    mode: "llm",
    strategy: "multi",
    status: "awaiting_approval",
    plan: teamCase.plan,
    team: teamCase.team,
    synthesis: teamCase.synthesis,
    assessment: JSON.parse(
      teamCase.events.find((e) => e.kind === "validation").detail,
    ),
    response: teamCase.response,
    events: teamCase.events,
    model_calls: teamCase.model_calls,
    call_limit: 12,
    usage: teamCase.usage,
    receipt: null,
    approval_token: "browser-replay-only",
  };
  await page.evaluate((r) => acceptRun(r), replay);
  assert.equal(await page.locator(".team-agent").count(), 3);
  assert.equal(await page.locator(".agent-state.ok").count(), 3);
  assert.match(await page.locator("#team-results").innerText(), /P02/);
  assert.match(await page.locator("#team-results").innerText(), /核算 ¥0.00/);
  assert.match(
    await page.locator("#usage").innerText(),
    new RegExp(`${teamCase.model_calls} / 12`),
  );
  assert.ok(await page.locator(".agent-report-detail").count());
  await page.screenshot({
    path: path.join(root, "artifacts", "team-collaboration-desktop.png"),
    fullPage: true,
  });
  await page.evaluate(
    (r) =>
      acceptRun({
        ...r,
        status: "handoff",
        assessment: { ...r.assessment, team_agreed: false },
      }),
    replay,
  );
  assert.equal(await page.locator(".team-disagreement").count(), 1);
  assert.equal(await page.locator("#approve-run").count(), 0);
  await page.screenshot({
    path: path.join(root, "artifacts", "model-understanding-desktop.png"),
    fullPage: true,
  });
  await page.evaluate((r) => acceptRun({ ...r, read_only: true }), replay);
  assert.equal(await page.locator("#send").isDisabled(), true);
  assert.equal(await page.locator("#approve-run").count(), 0);
  await page.locator("#new-run").click();
  assert.equal(await page.locator("#message").isEnabled(), true);
  await page.locator('[data-page="evaluation"]').click();
  await page.locator("[data-model-case]").first().waitFor();
  assert.equal(await page.locator("[data-model-case]").count(), 12);
  assert.equal(await page.locator("[data-model-case]:checked").count(), 6);
  await page.locator("#select-model-all").click();
  assert.equal(await page.locator("[data-model-case]:checked").count(), 12);
  await page.locator("#select-model-smoke").click();
  await page.locator("#run-model-evaluation").click();
  await page.locator("#cancel-model-evaluation").waitFor();
  assert.equal(startBody.case_ids.length, 6);
  assert.equal(startBody.strategy, "multi");
  assert.equal(startBody.max_calls, 64);
  assert.equal(await page.locator("#run-model-evaluation").isDisabled(), true);
  await page.locator("#cancel-model-evaluation").click();
  await page.waitForFunction(() =>
    document
      .querySelector("#model-evaluation-content")
      .textContent.includes("已停止"),
  );
  assert.equal(await page.locator(".model-result").count(), 2);
  await page.locator(".model-result").nth(1).locator("summary").first().click();
  assert.match(
    await page.locator(".model-result").nth(1).innerText(),
    /不符合预期：plan.quantity/,
  );
  const reportsDirectory = path.join(directory, "model-evaluations");
  fs.mkdirSync(reportsDirectory, { recursive: true });
  fs.writeFileSync(
    path.join(reportsDirectory, job.id + ".json"),
    JSON.stringify(job),
  );
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.locator(".model-job-heading a").click(),
  ]);
  assert.match(download.suggestedFilename(), /\.json$/);
  const downloaded = JSON.parse(fs.readFileSync(await download.path(), "utf8"));
  assert.equal(downloaded.id, job.id);
  assert.equal(downloaded.summary.completed, 2);
  await page.screenshot({
    path: path.join(root, "artifacts", "model-evaluation-desktop.png"),
    fullPage: true,
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({
    path: path.join(root, "artifacts", "model-evaluation-mobile.png"),
    fullPage: true,
  });
  assert.ok(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth + 1,
    ),
    "model evaluation overflows mobile",
  );
  available = false;
  await page.locator('[data-page="workspace"]').click();
  await page.locator('[data-page="evaluation"]').click();
  await page.waitForFunction(
    () => document.querySelector("#run-model-evaluation").disabled,
  );
  assert.deepEqual(errors, []);
  const report = {
    passed: true,
    mode: "mock-browser-no-provider-calls",
    checks: [
      "multi-agent default",
      "visible interpretation",
      "synthetic role reports and role metrics",
      "disagreement hides approval",
      "saved read-only task cannot execute",
      "12 selectable cases",
      "6-case default",
      "shared budget request",
      "running controls",
      "cancellation",
      "failed assertion diagnostics",
      "JSON download",
      "mobile overflow",
      "disabled unconfigured model",
      "no browser errors",
    ],
  };
  fs.writeFileSync(
    path.join(root, "artifacts", "browser-model-report.json"),
    JSON.stringify(report, null, 2),
  );
  console.log(JSON.stringify(report));
})()
  .catch((e) => {
    console.error(e);
    process.exitCode = 1;
  })
  .finally(async () => {
    await browser?.close();
    if (server && server.exitCode === null) {
      const exit = new Promise((r) => server.once("exit", r));
      server.kill();
      await exit;
    }
  });
