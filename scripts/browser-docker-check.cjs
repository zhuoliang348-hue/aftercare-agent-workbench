/* Deployed UI verification. Only the isolated free regression is started. */
const { chromium } = require("../.tools/node_modules/playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { createHash } = require("node:crypto");
const base = "http://127.0.0.1:8765";
const artifacts = path.resolve(__dirname, "../artifacts");
const errors = [];
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
let browser;
async function api(name, options) {
  const response = await fetch(base + "/api/" + name, options);
  assert.ok(response.ok, `API ${name}: ${response.status}`);
  return response.json();
}
async function businessSnapshot() {
  const entries = await Promise.all(
    ["orders", "receipts", "runs"].map(async (name) => {
      const value = await api(name);
      return [
        name,
        createHash("sha256").update(JSON.stringify(value)).digest("hex"),
      ];
    }),
  );
  return Object.fromEntries(entries);
}
(async () => {
  fs.mkdirSync(artifacts, { recursive: true });
  const before = await businessSnapshot();
  const config = await api("config");
  assert.equal(config.default_strategy, "multi");
  const modelEvaluation = await api("model-evaluations");
  assert.equal(
    modelEvaluation.running,
    false,
    "Wait for the active model evaluation",
  );
  assert.equal((await api("evaluations")).running, false);
  await api("evaluations/run", { method: "POST" });
  let regression;
  for (let i = 0; i < 240; i++) {
    await wait(250);
    regression = await api("evaluations");
    if (!regression.running) break;
  }
  assert.equal(regression.running, false);
  assert.equal(regression.report.mode, "demo");
  assert.equal(regression.report.cases.length, 24);
  assert.ok(
    regression.report.cases.every((c) => c.passed && c.model_calls === 0),
  );
  assert.equal(regression.report.summaries.length, 1);
  fs.writeFileSync(
    path.join(artifacts, "offline-evaluation.json"),
    JSON.stringify(regression.report, null, 2),
  );

  browser = await chromium.launch({ channel: "msedge", headless: true });
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1000 },
    acceptDownloads: true,
  });
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  await page.goto(base);
  await page.locator(".order-card").first().waitFor();
  assert.deepEqual(
    await page
      .locator("#strategy option")
      .evaluateAll((xs) => xs.map((x) => x.value)),
    ["multi", "single"],
  );
  assert.equal(await page.locator(".team-agent").count(), 3);
  await page.screenshot({
    path: path.join(artifacts, "docker-workbench.png"),
    fullPage: true,
  });
  await page.locator("#strategy").selectOption("single");
  await page.locator('[data-example="partial"]').click();
  assert.equal(await page.locator("#strategy").inputValue(), "single");
  await page.locator("#new-run").click();
  assert.equal(await page.locator("#strategy").inputValue(), "multi");

  await page.locator('[data-page="evaluation"]').click();
  await page.locator(".eval-card").waitFor();
  assert.equal(await page.locator(".eval-card").count(), 1);
  assert.equal(await page.locator("[data-model-case]").count(), 12);
  assert.deepEqual(
    await page
      .locator("#model-eval-strategy option")
      .evaluateAll((xs) => xs.map((x) => x.value)),
    ["multi", "single"],
  );
  if (modelEvaluation.job) {
    await page.locator(".model-job-heading a").waitFor();
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.locator(".model-job-heading a").click(),
    ]);
    assert.deepEqual(
      JSON.parse(fs.readFileSync(await download.path(), "utf8")),
      modelEvaluation.job,
    );
  } else {
    await page.locator(".model-eval-empty").waitFor();
  }
  await page.screenshot({
    path: path.join(artifacts, "docker-evaluation.png"),
    fullPage: true,
  });
  for (const pageName of ["evaluation", "workspace"]) {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator(`[data-page="${pageName}"]`).click();
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth + 1,
      ),
      `${pageName} mobile overflow`,
    );
  }
  await page.screenshot({
    path: path.join(artifacts, "docker-mobile.png"),
    fullPage: true,
  });
  assert.deepEqual(errors, []);
  assert.deepEqual(await businessSnapshot(), before);
  assert.deepEqual((await api("model-evaluations")).job, modelEvaluation.job);
  const report = {
    passed: true,
    mode: "deployed-app-no-model-calls",
    version: (await api("health")).version,
    checks: [
      "two available strategies",
      "24 free isolated cases",
      "three team roles",
      "example preserves selected strategy",
      "new request defaults to multi",
      "evaluation report or empty state",
      "mobile layouts",
      "no browser errors",
      "business data unchanged",
      "model evaluation unchanged",
    ],
    screenshots: 3,
  };
  fs.writeFileSync(
    path.join(artifacts, "docker-ui.json"),
    JSON.stringify(report, null, 2),
  );
  console.log(JSON.stringify(report));
})()
  .catch((error) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(async () => {
    await browser?.close();
  });
