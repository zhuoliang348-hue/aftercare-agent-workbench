/* Optional browser regression: npm install --prefix .tools playwright */
const { chromium } = require("../.tools/node_modules/playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const { spawn } = require("node:child_process");

const root = path.resolve(__dirname, "..");
const artifacts = path.join(root, "artifacts");
const base = process.env.BROWSER_BASE_URL || "http://127.0.0.1:8766";
const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "aftercare-browser-"));
let server, browser;
const errors = [];

function startServer() {
  server = spawn(
    "python",
    ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8766"],
    {
      cwd: root,
      windowsHide: true,
      env: {
        ...process.env,
        APP_DATA_DIR: dataDir,
        AGENT_MODE: "demo",
        LLM_API_KEY: "",
        LLM_MODEL: "",
      },
      stdio: ["ignore", "pipe", "pipe"],
    },
  );
  server.stdout.on("data", () => {});
  server.stderr.on("data", () => {});
}
async function waitForHealth() {
  for (let i = 0; i < 100; i++) {
    try {
      if ((await fetch(base + "/api/health")).ok) return;
    } catch {}
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error("Test server did not become healthy");
}
async function stopServer() {
  if (server && server.exitCode === null) {
    const exited = new Promise((resolve) => server.once("exit", resolve));
    server.kill();
    await exited;
  }
}
async function json(url) {
  const r = await fetch(base + url);
  assert.equal(r.status, 200);
  return r.json();
}

(async () => {
  fs.mkdirSync(artifacts, { recursive: true });
  if (!process.env.BROWSER_BASE_URL) startServer();
  await waitForHealth();
  browser = await chromium.launch({ channel: "msedge", headless: true });
  const page = await browser.newPage({
    viewport: { width: 1600, height: 1000 },
    deviceScaleFactor: 1,
  });
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text());
  });
  await page.goto(base);
  await page.locator('[data-example="partial"]').waitFor();
  await page.locator(".order-card").first().waitFor();
  await page.screenshot({
    path: path.join(artifacts, "workbench-desktop.png"),
    fullPage: true,
  });
  assert.equal(await page.locator(".order-card").count(), 6);
  assert.equal(await page.locator("#strategy").inputValue(), "multi");
  assert.equal(await page.locator(".team-agent").count(), 3);

  await page.locator('[data-example="partial"]').click();
  await page.locator("#send").click();
  await page.locator("#approve-run").waitFor();
  assert.match(await page.locator(".approval-card").innerText(), /49\.00/);
  assert.match(await page.locator("#team-results").innerText(), /核查通过/);
  assert.equal(await page.locator(".agent-state.ok").count(), 3);
  await page.screenshot({
    path: path.join(artifacts, "approval-desktop.png"),
    fullPage: true,
  });
  await page.locator("#decline-run").click();
  await page.waitForFunction(() =>
    document.querySelector("#run-info").textContent.includes("已撤回"),
  );
  assert.equal((await json("/api/receipts")).length, 0);

  await page.locator("#new-run").click();
  await page.locator('[data-example="cancel"]').click();
  await page.locator("#send").click();
  await page.locator("#approve-run").waitFor();
  assert.match(await page.locator(".approval-card").innerText(), /整单取消/);
  assert.match(await page.locator(".approval-card").innerText(), /159\.00/);
  await page.locator("#decline-run").click();
  await page.waitForFunction(() =>
    document.querySelector("#run-info").textContent.includes("已撤回"),
  );
  assert.equal((await json("/api/receipts")).length, 0);

  await page.locator("#new-run").click();
  await page.locator('[data-example="quality"]').click();
  await page.locator("#strategy").selectOption("multi");
  await page.locator("#send").click();
  await page.locator("#approve-run").waitFor();
  assert.match(await page.locator("#trace").innerText(), /政策核查 Agent/);
  assert.match(await page.locator(".approval-card").innerText(), /P03/);
  await page.locator("#decline-run").click();
  await page.waitForFunction(() =>
    document.querySelector("#run-info").textContent.includes("已撤回"),
  );

  await page.locator("#new-run").click();
  await page.locator('[data-example="partial"]').click();
  await page.locator(".experiment-options summary").click();
  await page.locator("#simulate-timeout").check();
  await page.locator("#send").click();
  await page.locator("#approve-run").waitFor();
  await page.locator("#approve-run").click();
  await page.locator("#retry-run").waitFor();
  // Wait for the UI's three refresh requests before deliberately stopping its server.
  await page.waitForFunction(
    () => !document.querySelector("#new-run").disabled,
  );
  const receipt = (await json("/api/receipts"))[0];
  assert.ok(receipt);
  if (!process.env.BROWSER_BASE_URL) {
    await stopServer();
    startServer();
    await waitForHealth();
  }
  await page.reload();
  await page.locator("#retry-run").waitFor();
  await page.locator("#retry-run").click();
  await page.waitForFunction(() =>
    document.querySelector("#run-info").textContent.includes("已完成"),
  );
  const receipts = await json("/api/receipts");
  assert.equal(receipts.length, 1);
  assert.equal(receipts[0].id, receipt.id);
  assert.match(await page.locator("#trace").innerText(), /复用既有回执/);
  await page.screenshot({
    path: path.join(artifacts, "recovery-desktop.png"),
    fullPage: true,
  });

  await page.locator('[data-page="receipts"]').click();
  await page.locator(".data-table tbody tr").first().waitFor();
  assert.equal(await page.locator(".data-table tbody tr").count(), 1);
  await page.locator('[data-page="policies"]').click();
  await page.locator(".policy-card").first().waitFor();
  assert.equal(await page.locator(".policy-card").count(), 8);
  await page.locator('[data-page="evaluation"]').click();
  await page.locator("#run-evaluation").click();
  await page.locator(".eval-card").first().waitFor({ timeout: 120000 });
  assert.equal(await page.locator(".pass-tag").count(), 24);
  assert.equal((await json("/api/receipts")).length, 1);
  await page.screenshot({
    path: path.join(artifacts, "evaluation-desktop.png"),
    fullPage: true,
  });

  await page.locator('[data-page="workspace"]').click();
  await page.locator("#new-run").click();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({
    path: path.join(artifacts, "workbench-mobile.png"),
    fullPage: true,
  });
  assert.ok(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth + 1,
    ),
    "Mobile layout overflows",
  );
  await page.setViewportSize({ width: 1280, height: 900 });
  assert.ok(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth + 1,
    ),
    "Laptop layout overflows",
  );
  await page.locator("#model-settings").click();
  assert.equal(await page.locator("#settings-dialog").isVisible(), true);
  await page.locator("#close-settings").click();
  assert.deepEqual(errors, [], "Browser console contains errors");
  const report = {
    passed: true,
    checks: [
      "partial-return preview",
      "pending-order cancellation preview",
      "decline causes no write",
      "policy exception evidence",
      "post-commit timeout",
      "server restart recovery",
      "receipt deduplication",
      "receipt and policy pages",
      "24 isolated regressions",
      "mobile and laptop overflow",
      "settings dialog",
      "no browser errors",
    ],
    screenshots: 5,
  };
  fs.writeFileSync(
    path.join(artifacts, "browser-report.json"),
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
    if (!process.env.BROWSER_BASE_URL) await stopServer();
  });
