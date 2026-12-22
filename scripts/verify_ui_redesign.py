"""Exercise the three Aftercare workspaces in headless Edge with isolated demo data."""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(AGENT_MODE="demo", COMMERCE_URL="", COMMERCE_BRIDGE_TOKEN="")

import httpx
import uvicorn

from app.agents import Agents, ModelBudgetExhausted
from app.config import Settings
from app.main import create_app

original_plan = Agents.plan


def plan_with_budget_fixture(agents, state):
    if state["messages"][-1] == "离线预算耗尽测试":
        agents.event(state, "协调 Agent", "model", "离线预算测试记录")
        raise ModelBudgetExhausted("当前版本模型调用已达上限")
    return original_plan(agents, state)

JS = r"""
const { chromium, expect } = require("./.tools/node_modules/playwright/test");
const assert = require("node:assert/strict");
const path = require("node:path");

const base = process.env.AFTERCARE_UI_BASE;
const credentials = JSON.parse(process.env.AFTERCARE_UI_CREDENTIALS);
const screenshotDir = process.env.AFTERCARE_UI_SCREENSHOTS;
async function makePng(page) {
  const encoded = await page.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width = 360;
    canvas.height = 220;
    const paint = canvas.getContext("2d");
    paint.fillStyle = "#ebe6df";
    paint.fillRect(0, 0, 360, 220);
    paint.fillStyle = "#d5af83";
    paint.fillRect(59, 44, 242, 132);
    paint.strokeStyle = "#8d654a";
    paint.lineWidth = 3;
    paint.strokeRect(59, 44, 242, 132);
    paint.fillStyle = "#f3dac0";
    paint.fillRect(164, 44, 33, 132);
    paint.fillStyle = "#f9fbff";
    paint.fillRect(74, 63, 75, 48);
    paint.fillStyle = "#475569";
    paint.font = "14px sans-serif";
    paint.fillText("样例凭证", 83, 86);
    paint.beginPath();
    paint.moveTo(263, 138);
    paint.lineTo(248, 148);
    paint.lineTo(273, 154);
    paint.lineTo(256, 171);
    paint.stroke();
    return canvas.toDataURL("image/png").split(",")[1];
  });
  return Buffer.from(encoded, "base64");
}
const pdf = Buffer.from("%PDF-1.4\n%%EOF\n");
const buyerNote = '箱子有压痕，请联系我确认。<b data-ui-sentinel="1">';
const photoName = '外箱 <凭证&".png';
const auth = (workspace) => ({ "X-Workspace": workspace });

async function screenshot(page, name) {
  if (screenshotDir) await page.screenshot({ path: path.join(screenshotDir, name), animations: "disabled" });
}
async function assertBrandLogo(page) {
  const logo = page.locator(".app-bar .brand img");
  await expect(logo).toBeVisible();
  await expect.poll(() => logo.evaluate((image) => image.naturalWidth)).toBeGreaterThan(0);
}
async function login(page, workspace) {
  await page.goto(base + "/operations?workspace=" + workspace);
  await expect(page.locator("#login-panel")).toBeVisible();
  await page.locator("#username").fill(workspace);
  await page.locator("#password").fill(credentials[workspace]);
  await page.locator("#login-button").click();
  await expect(page.locator(workspace === "customer" ? "#workspace-page" : "#tickets-tab")).toBeVisible();
}
async function api(context, workspace, method, endpoint, data, expected = 200) {
  const response = await context.request.fetch(base + "/api" + endpoint, { method, headers: auth(workspace), data });
  assert.equal(response.status(), expected, endpoint + ": " + await response.text());
  return response.json();
}
async function seedReview(context, order, message, expectedRisk) {
  const run = await api(context, "customer", "POST", "/runs", {
    order_id: order, message, strategy: "multi",
  }, 201);
  assert.equal(run.status, "awaiting_approval", run.response);
  assert.equal(run.risk_level, expectedRisk);
  return api(context, "customer", "POST", "/runs/" + run.id + "/resume", {
    approve: true, revision: run.revision, approval_token: run.approval_token,
  });
}
async function waitRun(page, status) {
  await page.waitForFunction((expected) => !state.busy && state.current?.status === expected, status);
  const run = await page.evaluate(() => state.current);
  assert.equal(run.total_model_calls, 0);
  return run;
}
async function switchTo(page, event = "focus") {
  await page.bringToFront();
  // Headless Edge does not consistently emit OS focus or visibility events on tab switches.
  await page.evaluate((event) => {
    if (document.hidden) throw new Error("The target workspace is hidden");
    (event === "focus" ? window : document).dispatchEvent(new Event(event));
  }, event);
}
async function attach(page, name, mimeType, buffer) {
  const uploaded = page.waitForResponse((response) => response.request().method() === "POST" &&
    new URL(response.url()).pathname === "/api/attachments");
  await page.locator("#evidence-file").setInputFiles({ name, mimeType, buffer });
  assert.equal((await uploaded).status(), 201);
  await expect(page.locator("#evidence-list").getByText(name, { exact: true })).toBeVisible();
}
async function assertFits(page, name) {
  for (const [width, height] of [[1440, 900], [1280, 800], [1024, 768], [390, 844], [320, 720]]) {
    await page.setViewportSize({ width, height });
    const dimensions = await page.evaluate(() => {
      const root = document.documentElement;
      return {
        available: root.clientWidth,
        actual: root.scrollWidth,
        overflowing: Array.from(document.querySelectorAll(
          ".app-bar, .orders-list, .conversation, .insights-body, .ops-tabs, .ops-scroll, .ops-ticket-list, .content-page"
        )).filter((node) => node.clientWidth && node.scrollWidth > node.clientWidth + 2).map((node) => node.className),
      };
    });
    assert(dimensions.actual <= dimensions.available + 2, name + " overflow at " + width + ": " + JSON.stringify(dimensions));
    assert.deepEqual(dimensions.overflowing, [], name + " panel overflow at " + width);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

(async () => {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const errors = [], unauthorized = [];
  function track(page) {
    page.on("pageerror", (error) => errors.push(page.url() + " " + error.message));
    page.on("console", (message) => {
      if (message.type() === "error") errors.push(page.url() + " " + message.text());
    });
    page.on("response", (response) => {
      if (response.status() === 401) unauthorized.push(response.url());
    });
  }
  context.on("page", track);
  const buyer = await context.newPage();
  let stage = "匿名会话与买家登录";
  try {
    await buyer.goto(base + "/?workspace=customer");
    await expect(buyer.locator("#login-panel")).toBeVisible();
    assert.match(buyer.url(), /operations\?workspace=customer$/);
    await assertBrandLogo(buyer);
    await expect(buyer.getByText("local-accounts.txt")).toHaveCount(0);
    await buyer.locator("#toggle-password").click();
    await expect(buyer.locator("#password")).toHaveAttribute("type", "text");
    await buyer.locator("#toggle-password").click();
    await expect(buyer.locator("#password")).toHaveAttribute("type", "password");
    await screenshot(buyer, "01-login.png");
    await assertFits(buyer, "登录");
    await login(buyer, "customer");
    await assertBrandLogo(buyer);

    stage = "买家欢迎区、策略、商品与无订单规则咨询";
    await expect(buyer.locator('[data-order="O1001"]')).toBeVisible();
    await expect(buyer.locator("#strategy")).toHaveValue("multi");
    for (const label of ["评测实验", "模型接入"]) {
      await expect(buyer.getByRole("button", { name: label, exact: true })).toHaveCount(0);
    }
    await expect(buyer.locator("#conversation")).toContainText("你好，有什么可以帮你？");
    await assertFits(buyer, "买家欢迎页");
    await screenshot(buyer, "02-buyer.png");
    for (const [label, words] of [
      [/部分退货/, /想退货/],
      [/取消待发货订单/, /取消订单/],
      [/定制商品质量售后/, /刻字马克杯.*坏了/],
    ]) {
      await buyer.getByRole("button", { name: label }).click();
      const draft = await buyer.locator("#message").inputValue();
      assert.match(draft, words);
      assert(!/\bI\d{4,}\b/.test(draft));
      await buyer.locator("#new-run").click();
    }
    await buyer.locator("#order-search").fill("O1001");
    await expect(buyer.locator("[data-order]")).toHaveCount(1);
    await buyer.locator("#order-search").clear();
    await buyer.locator("#clear-context").click();
    await expect(buyer.locator("#selected-context")).toContainText("未关联订单");
    await buyer.getByRole("button", { name: /运费与退货规则咨询/ }).click();
    const inquiry = await waitRun(buyer, "completed");
    assert.equal(inquiry.plan.inquiry_scope, "policy");
    assert.equal(inquiry.plan.order_id, null);
    await expect(buyer.locator("#conversation")).toContainText("七天无理由退货运费谁承担？");
    await buyer.getByText("查看政策依据", { exact: true }).click();
    await expect(buyer.locator("#conversation").getByRole("link", { name: "官方来源" }).first()).toBeVisible();
    await expect(buyer.locator("#conversation")).toContainText("CN20");

    stage = "退货确认、上传凭证、客户留言";
    await buyer.locator("#new-run").click();
    await buyer.locator('[data-order="O1001"]').click();
    const cable = buyer.locator(".product-item").filter({ hasText: "USB-C 数据线" });
    await cable.getByRole("button", { name: "申请退货" }).click();
    const message = await buyer.locator("#message").inputValue();
    assert.match(message, /O1001.*USB-C 数据线/);
    assert(!message.includes("I1002"));
    await buyer.locator("#send").click();
    const run = await waitRun(buyer, "awaiting_approval");
    assert.equal(run.assessment.amount_cents, 4900);
    await expect(buyer.locator("#approve-run")).toHaveText("确认并提交客服复核");
    await buyer.locator("#approve-run").click();
    await buyer.waitForFunction(() => !state.busy && state.current?.review?.customer_confirmed);
    await expect(buyer.locator("#message")).toHaveAttribute("placeholder", "向客服补充说明或咨询问题…");
    await expect(buyer.locator("#upload-evidence")).toBeEnabled();
    await attach(buyer, photoName, "image/png", await makePng(buyer));
    await attach(buyer, "凭证.pdf", "application/pdf", pdf);
    const buyerImage = buyer.locator("#evidence-list img");
    await expect(buyerImage).toHaveAttribute("src", /workspace=customer&inline=1$/);
    await expect.poll(() => buyerImage.evaluate((image) => image.naturalWidth)).toBeGreaterThan(0);
    await expect(buyer.locator("#evidence-list img")).toHaveCount(1);
    await buyer.locator("#message").fill(buyerNote);
    await buyer.locator("#send").click();
    await expect(buyer.locator(".chat-body").getByText(buyerNote, { exact: true })).toBeVisible();
    await expect(buyer.locator("[data-ui-sentinel]")).toHaveCount(0);
    await assertFits(buyer, "买家待复核对话");

    stage = "售后摘要与规则分类";
    await buyer.getByRole("button", { name: "我的售后", exact: true }).click();
    const record = buyer.locator(".record-card").filter({ hasText: "O1001" });
    await expect(record).toContainText("¥49.00");
    await expect(record).toContainText("预估金额");
    await expect(record).not.toContainText("尚无执行回执");
    await assertFits(buyer, "我的售后");
    await buyer.getByRole("button", { name: "售后规则", exact: true }).click();
    const search = buyer.locator("#policy-search");
    await search.fill("CN01");
    await buyer.getByRole("button", { name: "国家法规与官方依据", exact: true }).click();
    const policy = buyer.locator(".policy-card");
    await expect(policy).toHaveCount(1);
    await expect(policy).toContainText("CN01");
    await expect(policy).toContainText("国家法规与官方依据");
    await expect(policy).not.toContainText("店铺演示规则");
    await expect(policy.getByRole("link", { name: "官方原文" })).toHaveAttribute("href", /^https?:/);
    await search.fill("运费");
    await expect(buyer.locator(".policy-card").filter({ hasText: "CN20" })).toBeVisible();
    await assertFits(buyer, "售后规则");

    stage = "客服登录、风险筛选与凭证放大";
    const agent = await context.newPage();
    await login(agent, "support");
    await expect(agent.locator("#eval-tab")).toBeHidden();
    await expect(agent.locator("#assets-tab")).toBeHidden();
    const admin = await context.newPage();
    await login(admin, "admin");
    const high = await seedReview(context, "O1001", "O1001 的机械键盘损坏了，质量问题，想退货，只退 1 件。", "high");
    const discount = await api(context, "admin", "POST", "/admin/settlement-orders", {}, 201);
    const order = (await api(context, "customer", "GET", "/orders")).find((candidate) => candidate.id === discount.order_id);
    const medium = await seedReview(context, order.id, "订单 " + order.id + " 的 " + order.items[0].name + " 买错了，想退货，只退 1 件。", "medium");
    for (const [level, id] of [["high", high.id], ["medium", medium.id], ["low", run.id]]) {
      const response = agent.waitForResponse((r) => new URL(r.url()).searchParams.get("risk") === level);
      await agent.locator('#risk-filter [data-risk="' + level + '"]').click();
      assert.equal((await response).status(), 200);
      const cards = agent.locator(".ops-ticket");
      await expect(cards).toHaveCount(1);
      await expect(cards).toHaveAttribute("data-risk-level", level);
      await expect(cards).toHaveAttribute("data-id", id);
    }
    await agent.locator('[data-id="' + run.id + '"]').click();
    await expect(agent.locator("#ticket-detail")).toContainText(buyerNote);
    const thumb = agent.locator("#desk-attachments img");
    await expect(thumb).toHaveAttribute("src", /workspace=support&inline=1$/);
    await expect.poll(() => thumb.evaluate((image) => image.naturalWidth)).toBeGreaterThan(0);
    await agent.locator("#desk-attachments .attachment-preview").click();
    await expect(agent.locator("#evidence-lightbox")).toBeVisible();
    await expect(agent.locator("#lightbox-image")).toHaveAttribute("src", /workspace=support&inline=1$/);
    await expect(agent.locator("#lightbox-download")).toHaveAttribute("href", /workspace=support$/);
    await agent.locator("#evidence-lightbox").getByRole("button", { name: "关闭" }).click();
    await expect(agent.getByRole("link", { name: "下载文档" })).toHaveAttribute("href", /workspace=support$/);
    await expect(agent.locator("[data-ui-sentinel]")).toHaveCount(0);
    await assertFits(agent, "客服三栏坐席");

    stage = "快捷回复、接单、批准";
    await agent.getByRole("button", { name: "修订方案", exact: true }).click();
    await expect(agent.locator("#review-note")).toBeHidden();
    await expect(agent.locator("#revised-request")).toBeVisible();
    await agent.getByRole("button", { name: "审核决策", exact: true }).click();
    await expect(agent.locator("#review-note")).toBeVisible();
    await expect(agent.locator("#revised-request")).toBeHidden();
    await agent.locator("#quick-replies button").first().click();
    const supportReply = await agent.locator("#reply-body").inputValue();
    assert(supportReply.length > 10);
    await agent.locator("#reply-send").click();
    await expect(agent.locator("#ticket-detail").getByText(supportReply, { exact: true })).toBeVisible();
    await agent.getByRole("button", { name: "接单", exact: true }).click();
    await expect(agent.locator("#detail-status")).toHaveText("已接单");
    await expect(agent.getByRole("button", { name: "批准当前方案" })).toBeEnabled();
    const allRisks = agent.waitForResponse((r) => r.url().endsWith("/api/desk"));
    await agent.locator('#risk-filter [data-risk=""]').click();
    await allRisks;
    await expect(agent.locator(".ops-ticket")).toHaveCount(3);
    await agent.locator("#ticket-detail").evaluate((panel) => { panel.scrollTop = 0; });
    await screenshot(agent, "03-support.png");
    await agent.getByRole("button", { name: "批准当前方案" }).click();
    await expect(agent.locator("#detail-status")).toHaveText("已批准");

    stage = "买家刷新并收到人工回复与完成回执";
    await buyer.reload();
    const completed = await waitRun(buyer, "completed");
    assert.equal(completed.id, run.id);
    assert(completed.receipt?.id);
    await expect(buyer.locator("#conversation")).toContainText("人工客服 · support");
    await expect(buyer.locator("#conversation")).toContainText(supportReply);
    await expect(buyer.locator("#conversation")).toContainText("已核验业务回执");
    await expect(buyer.locator("#conversation")).toContainText("¥49.00");
    await screenshot(buyer, "04-buyer-receipt.png");

    stage = "任务 6B：澄清、切页同步、超时与幂等恢复";
    await buyer.locator('[data-page="workspace"]').click();
    await buyer.locator("#new-run").click();
    await buyer.locator('[data-order="O1001"]').click();
    await buyer.getByText("恢复实验", { exact: true }).click();
    await buyer.locator("#simulate-timeout").check();
    await expect(buyer.locator("#timeout-banner")).toHaveText("模拟超时已开启 · 将在客服批准执行时触发待恢复");
    const freshOrder = async () => (await api(context, "customer", "GET", "/orders")).find((o) => o.id === "O1001");
    const beforeTimeout = await freshOrder();
    const cableLeft = (o) => {
      const item = o.items.find((i) => i.id === "I1002");
      return item.quantity - item.serviced;
    };
    assert(cableLeft(beforeTimeout) > 0);
    await buyer.locator("#message").fill("O1001 的 USB-C 数据线申请退货 1 件。");
    await buyer.locator("#send").click();
    const clarification = await waitRun(buyer, "needs_input");
    assert(clarification.simulate_timeout);
    await expect(buyer.locator("#timeout-banner")).toContainText("请先补充完信息并确认方案");
    await buyer.locator("#message").fill("个人原因，买多了");
    await buyer.locator("#send").click();
    const beforeApproval = await waitRun(buyer, "awaiting_approval");
    assert.equal(beforeApproval.id, clarification.id);
    await expect(buyer.locator("#timeout-banner")).toBeVisible();
    await buyer.locator("#approve-run").click();
    await buyer.waitForFunction(() => !state.busy && state.current?.review?.customer_confirmed);
    await switchTo(agent);
    await agent.locator('[data-id="' + beforeApproval.id + '"]').click();
    await expect(agent.locator('[data-action="approve"]')).toBeEnabled();

    await agent.locator("#review-note").fill("正在核对客户的退货数量");
    await agent.locator("#reply-body").fill("尚未提交的客服回复草稿");
    await switchTo(buyer);
    const timeoutNote = "请按确认的数量处理，谢谢。";
    await buyer.locator("#message").fill(timeoutNote);
    await buyer.locator("#send").click();
    await expect(buyer.locator("#conversation")).toContainText(timeoutNote);
    await switchTo(agent, "visibilitychange");
    await expect(agent.locator("#ticket-detail")).toContainText(timeoutNote);
    await expect(agent.locator("#review-note")).toHaveValue("正在核对客户的退货数量");
    await expect(agent.locator("#reply-body")).toHaveValue("尚未提交的客服回复草稿");
    await agent.locator('[data-action="approve"]').click();
    await expect(agent.locator("#notice")).toContainText("执行阶段发生响应超时（本地回执已落库）");
    const progressRecovery = agent.locator("#ticket-detail .execution-card [data-action=recover]");
    const deskRecovery = agent.locator("#ticket-review [data-action=recover]");
    for (const control of [progressRecovery, deskRecovery]) {
      await expect(control).toBeVisible();
      await expect(control).toBeEnabled();
      await expect(control).toHaveText("恢复原审批执行 / 回查结果");
    }
    const timedOut = await api(context, "customer", "GET", "/runs/" + beforeApproval.id);
    assert(timedOut.can_retry && timedOut.execution.recovery_required && timedOut.receipt?.id);
    assert.equal(timedOut.status, "retryable");
    assert.equal(timedOut.events.filter((event) => event.kind === "fault").length, 1);
    assert.equal(cableLeft(await freshOrder()), cableLeft(beforeTimeout) - 1);
    await switchTo(buyer);
    await expect(buyer.locator("#retry-run.primary-button")).toBeVisible();
    await expect(buyer.locator("#timeout-banner")).toBeHidden();
    await buyer.locator("#refresh-run").click();
    await expect(buyer.locator("#retry-run")).toBeEnabled();
    await buyer.locator("#retry-run").click();
    const recovered = await waitRun(buyer, "completed");
    assert.equal(recovered.receipt.id, timedOut.receipt.id);
    assert.equal(recovered.events.filter((event) => event.kind === "commit").length, 1);
    assert.equal(recovered.events.filter((event) => event.kind === "dedupe").length, 1);
    assert.equal(cableLeft(await freshOrder()), cableLeft(beforeTimeout) - 1);
    const receipts = await api(context, "customer", "GET", "/receipts");
    assert.equal(receipts.filter((receipt) => receipt.id === timedOut.receipt.id).length, 1);

    stage = "预算耗尽：买家转人工，客服修订，切页显示 v2";
    await buyer.locator("#new-run").click();
    await buyer.locator('[data-order="O1002"]').click();
    await buyer.locator("#message").fill("离线预算耗尽测试");
    await buyer.locator("#send").click();
    await buyer.waitForFunction(() => !state.busy && state.current?.budget_exhausted === true);
    const budget = await buyer.evaluate(() => state.current);
    assert.equal(budget.can_retry, false);
    await expect(buyer.locator("#retry-run")).toHaveCount(0);
    await expect(buyer.locator("#budget-warning")).toContainText("当前版本模型调用已达上限（1 / 1 次），无法继续从检查点恢复。");
    await buyer.getByRole("button", { name: "转人工客服处理" }).click();
    await expect(buyer.locator("#budget-warning")).toContainText("已转交客服处理");
    await expect(buyer.locator("#budget-new-run")).toBeVisible();
    await expect(buyer.locator("#retry-run")).toHaveCount(0);
    await switchTo(agent);
    await agent.locator('[data-id="' + budget.id + '"]').click();
    await expect(agent.locator("#ticket-review")).toContainText("本版本（v1）模型调用已达上限");
    await expect(agent.locator('[data-action="reject"]')).toBeEnabled();
    await expect(agent.locator('[data-action="approve"]')).toBeDisabled();
    await agent.getByRole("button", { name: "修订方案", exact: true }).click();
    await agent.locator("#revised-request").fill("取消订单 O1002，个人原因。");
    await agent.locator('[data-action="revise"]').click();
    await expect(agent.locator("#notice")).toContainText("原申请已更新为 v2");
    await switchTo(buyer, "visibilitychange");
    await expect(buyer.locator("#conversation")).toContainText("v2");
    await expect(buyer.locator("#approve-run")).toBeEnabled();
    await expect(buyer.locator("#budget-warning")).toHaveCount(0);
    assert.equal(await buyer.evaluate(() => state.current.model_calls), 0);

    stage = "管理员监控、评测与资产";
    await expect(admin.locator("#eval-tab")).toBeVisible();
    await admin.getByRole("button", { name: "运行监控" }).click();
    await expect(admin.locator("#metrics")).toContainText("模型延迟 P95");
    await expect(admin.locator("#audit")).toContainText("support");
    await assertFits(admin, "运行监控");
    await admin.locator("#eval-tab").click();
    await expect(admin.locator("#eval-strategy")).toBeVisible();
    await expect(admin.locator("#start-eval")).toBeDisabled();
    await assertFits(admin, "模型评测");
    await admin.locator("#assets-tab").click();
    await expect(admin.getByRole("heading", { name: "沙箱演示数据生成" })).toBeVisible();
    await expect(admin.getByRole("heading", { name: "当前模型接入状态" })).toBeVisible();
    await expect(admin.locator("#model-connection")).toContainText("规则演示");
    await expect(admin.locator("#dataset-catalog")).toContainText("已适配任务");
    await expect(admin.locator("#public-eval")).toBeDisabled();
    await expect(admin.getByRole("button", { name: "新建优惠结算订单" })).toBeVisible();
    await assertFits(admin, "测试资产与数据");
    await screenshot(admin, "05-admin.png");

    assert.deepEqual(unauthorized, []);
    assert.deepEqual(errors, []);
    console.log("PASS Edge E2E: three roles, responsive workspaces, evidence and approvals; case 6B, focus sync and draft retention, receipt reuse, budget handoff and v2 revision; zero real model calls.");
  } catch (error) {
    await screenshot(buyer, "failure-buyer.png");
    console.error(stage + "\n" + error.stack);
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})().catch((error) => { console.error(error.stack); process.exitCode = 1; });
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path, help="Save browser screenshots in this directory.")
    args = parser.parse_args()
    screenshots = args.screenshots.resolve() if args.screenshots else None
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)

    with (
        tempfile.TemporaryDirectory(prefix="aftercare-ui-redesign-") as directory,
        patch.object(Agents, "ask", side_effect=AssertionError("Model calls are forbidden in this test")) as ask,
        patch.object(Agents, "plan", plan_with_budget_fixture),
        socket.socket() as listener,
    ):
        data_dir = Path(directory)
        app = create_app(Settings(
            data_dir=data_dir, mode="demo", team_max_calls=1, auth_required=True, staff_review_required=True
        ))
        listener.bind(("127.0.0.1", 0))
        base = "http://127.0.0.1:" + str(listener.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                try:
                    if httpx.get(base + "/api/health", timeout=1, trust_env=False).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("Temporary Aftercare server did not start")
            logo = httpx.get(base + "/static/aftercare.svg", timeout=1, trust_env=False)
            assert logo.status_code == 200, logo.status_code
            assert "image/svg+xml" in logo.headers.get("content-type", ""), logo.headers
            credentials = dict(
                line.split("\t")[:2]
                for line in (data_dir / "local-accounts.txt").read_text(encoding="utf-8").splitlines()
            )
            result = subprocess.run(
                ["node", "-"],
                cwd=ROOT,
                input=JS,
                encoding="utf-8",
                text=True,
                env={
                    **os.environ,
                    "AFTERCARE_UI_BASE": base,
                    "AFTERCARE_UI_CREDENTIALS": json.dumps(credentials),
                    "AFTERCARE_UI_SCREENSHOTS": str(screenshots) if screenshots else "",
                },
                capture_output=True,
                timeout=150,
            )
            if result.stdout:
                print(result.stdout.rstrip())
            if result.stderr:
                print(result.stderr.rstrip(), file=sys.stderr)
            assert result.returncode == 0, "Aftercare browser verification failed"
            ask.assert_not_called()
        finally:
            server.should_exit = True
            thread.join(timeout=10)


if __name__ == "__main__":
    main()
