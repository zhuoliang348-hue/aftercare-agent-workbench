const workspaceChoices = ["customer", "support", "admin"];
const requestedWorkspace = new URLSearchParams(location.search).get("workspace");
let workspace = workspaceChoices.includes(requestedWorkspace)
  ? requestedWorkspace
  : sessionStorage.getItem("aftercare-workspace") || "support";
sessionStorage.setItem("aftercare-workspace", workspace);
const $ = (id) => document.getElementById(id);
const B = AftercareBusiness;
const { esc: escapeHtml, money, date, number, badge, risk, status } = B;
const statusNames = {
  pending: "待复核",
  claimed: "已接单",
  approved: "已批准",
  rejected: "已拒绝",
  revised: "已修订",
  awaiting_approval: "待确认",
  handoff: "待人工处理",
  completed: "已完成",
  retryable: "待恢复",
  stale: "方案失效",
  cancelled: "已撤回",
  needs_input: "待补充",
};
let user,
  tickets = [],
  selected,
  evalData,
  timer,
  busy = false;
let selectedRevision = 1,
  selectedApprovalToken = null;
let detailRequest = 0;
let displayedRun = null;
let ticketsRequest = 0;
let noticeTimer;
let reviewMode = "decision";
let quickReplies;
const recoveryLabel = "恢复原审批执行 / 回查结果";
async function api(path, options = {}) {
  const response = await fetch("/api" + path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...options.headers,
      "X-Workspace": workspace,
    },
  });
  const data = await response.json();
  if (response.status === 401 && path !== "/auth/login") {
    showLogin();
    throw new Error("请登录后继续");
  }
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "请求失败，请检查输入");
  return data;
}
function notify(text) {
  $("notice").textContent = text;
  $("notice").hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => ($("notice").hidden = true), 6000);
}
function updateWorkspace() {
  const label = { customer: "买家售后中心", support: "客服协作坐席", admin: "AI 运营控制台" }[workspace];
  $("role-label").textContent = label;
  $("login-title").textContent = "登录" + label;
  $("ops-home").href = "/operations?workspace=" + encodeURIComponent(workspace);
  $("login-description").textContent = {
    customer: "查看订单、咨询售后规则，或联系智能客服处理退换货。",
    support: "处理售后工单、与客户沟通，并核对 AI 审核依据。",
    admin: "监控工单运行、查看评测报告和管理沙箱测试资产。",
  }[workspace];
  $("login-process").hidden = workspace !== "support";
  for (const link of document.querySelectorAll("[data-workspace]")) {
    if (link.dataset.workspace === workspace) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  document.title = label + " · Aftercare";
}
function showLogin() {
  clearTimeout(timer);
  ticketsRequest++;
  detailRequest++;
  selected = displayedRun = null;
  quickReplies = null;
  $("login-panel").hidden = false;
  $("desk-panel").hidden = true;
  $("logout").hidden = $("refresh").hidden = $("identity-chip").hidden = true;
  $("ticket-detail").innerHTML = '<p class="empty-content">选择工单，查看方案、客户留言与凭证。</p>';
  $("ticket-review").innerHTML = '<p class="empty-content">选择工单后查看核查依据和审核操作。</p>';
  $("detail-status").textContent = "";
  $("tickets").textContent = "";
  $("queue-badge").textContent = "0";
}
async function identify() {
  updateWorkspace();
  const session = await api("/auth/session?workspace=" + encodeURIComponent(workspace));
  user = session.user;
  if (user?.role === "customer") {
    location.replace("/?workspace=customer");
    return;
  }
  if (!["admin", "support"].includes(user?.role)) {
    showLogin();
    return;
  }
  $("identity").textContent = user.username;
  $("identity-avatar").textContent = Array.from(user.username)[0]?.toUpperCase() || "客";
  $("login-panel").hidden = true;
  $("desk-panel").hidden = false;
  $("logout").hidden = $("refresh").hidden = $("identity-chip").hidden = false;
  $("eval-tab").hidden = $("assets-tab").hidden = user.role !== "admin";
  await selectTab("tickets");
}
$("toggle-password").onclick = (event) => {
  const visible = $("password").type === "password";
  $("password").type = visible ? "text" : "password";
  event.currentTarget.textContent = visible ? "隐藏" : "显示";
  event.currentTarget.setAttribute("aria-pressed", visible);
};
$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("login-button").disabled = true;
  $("login-error").hidden = true;
  try {
    const loggedIn = await api("/auth/login", {
      method: "POST",
      body: JSON.stringify({
        username: $("username").value,
        password: $("password").value,
      }),
    });
    workspace = loggedIn.workspace || loggedIn.role;
    sessionStorage.setItem("aftercare-workspace", workspace);
    history.replaceState(null, "", "/operations?workspace=" + encodeURIComponent(workspace));
    $("password").value = "";
    await identify();
  } catch (error) {
    $("login-error").textContent = error.message;
    $("login-error").hidden = false;
  } finally {
    $("login-button").disabled = false;
  }
});
$("logout").onclick = async () => {
  try {
    await api("/auth/logout", { method: "POST" });
    showLogin();
  } catch (error) {
    notify(error.message);
  }
};
function renderTickets() {
  const search = $("search").value.trim().toLowerCase();
  const rows = tickets.filter((r) =>
    [r.id, r.customer_id, r.order_id, r.item_name, r.message].join(" ").toLowerCase().includes(search),
  );
  $("ticket-count").textContent = `${number(rows.length)} 条`;
  $("tickets").innerHTML =
    rows
      .map(
        (
          r,
        ) => `<button class="ops-ticket ${selected === r.id ? "selected" : ""}" data-id="${escapeHtml(r.id)}" data-risk-level="${escapeHtml(r.risk_level)}" aria-pressed="${selected === r.id}">
    <span class="record-head">${status(r.review_status, statusNames[r.review_status])} ${risk(r.risk_level)}</span>
    <small>${escapeHtml(r.customer_id)} · ${escapeHtml(r.order_id || "订单待明确")}</small>
    <strong>${escapeHtml(r.item_name || B.actions[r.action] || r.message)}${r.estimated_amount_cents == null ? "" : " · " + money(r.estimated_amount_cents, r.currency)}</strong>
    <small>${escapeHtml(r.message)}</small>
    <span class="ticket-counters"><b>${r.customer_confirmed ? "✓ 客户已确认" : "待客户确认"}</b>
      <span>留言 ${number(r.message_count)}</span><span>附件 ${number(r.attachment_count)}</span></span>
  </button>`,
      )
      .join("") || '<p class="empty-content">当前没有符合条件的复核工单。</p>';
}
async function loadTickets() {
  const request = ++ticketsRequest;
  const params = new URLSearchParams();
  const riskLevel = $("risk-filter").querySelector('[aria-pressed="true"]').dataset.risk;
  if ($("status-filter").value) params.set("status", $("status-filter").value);
  if (riskLevel) params.set("risk", riskLevel);
  const all = api("/desk");
  const [rows, queue] = await Promise.all([params.size ? api("/desk?" + params) : all, all]);
  if (request !== ticketsRequest) return;
  tickets = rows;
  $("queue-badge").textContent = number(
    queue.filter((row) => ["pending", "claimed"].includes(row.review_status)).length,
  );
  renderTickets();
}
function summaryCard(r) {
  const p = r.plan || {},
    review = r.review || {};
  const itemName = r.assessment?.item_name || (p.action === "cancel" ? "整单商品" : "待明确");
  const action = B.actions[p.action] || "待确认";
  const reason =
    { quality: "质量问题", change_mind: "个人原因", unknown: "待确认" }[p.reason] || p.reason || "待确认";
  const amount = r.receipt?.amount_cents ?? r.assessment?.amount_cents;
  return `<section class="ops-card">
    <div class="approval-head"><h3>售后方案与核算</h3>${badge(review.customer_confirmed ? "客户已确认" : "待客户确认", review.customer_confirmed ? "success" : "warning")}</div>
    ${B.versions(r)}
    <dl class="plan-details">
      <div><dt>订单 / 商品</dt><dd>${escapeHtml(p.order_id || "待明确")} · ${escapeHtml(itemName)}</dd></div>
      <div><dt>售后动作 / 数量</dt><dd>${escapeHtml(action)} · ${p.action === "cancel" ? "整单" : p.quantity ? number(p.quantity) + " 件" : "待明确"}</dd></div>
      <div><dt>申请原因</dt><dd>${escapeHtml(reason)}</dd></div>
      <div class="amount"><dt>${r.receipt ? "回执金额" : "核算金额"}</dt><dd>${amount == null ? "待核算" : money(amount, r.receipt?.currency || r.currency)}</dd></div>
    </dl>
    <p class="small-muted">客户 ${escapeHtml(r.customer_id)} · 处理人 ${escapeHtml(review.assignee || "未分配")}</p>
    ${r.order_source ? `<p class="small-muted">UCI 公开数据 · 原票据 ${escapeHtml(r.order_source.invoice_no)} · ${escapeHtml(r.order_source.scope)}</p>` : ""}
    ${B.details(r.assessment?.settlement, r.currency)}
  </section>`;
}
function deskAction(name, label, className, disabled = false) {
  return `<button class="${className}" data-action="${name}" data-blocked="${disabled}" ${busy || disabled ? "disabled" : ""}>${label}</button>`;
}
function recoveryControl(r) {
  if (!r.budget_exhausted && r.execution?.recovery_required &&
      (r.review?.assignee === user.username || user.role === "admin")) {
    return `<div class="review-options">${deskAction("recover", recoveryLabel, "primary-button")}</div>`;
  }
  return "";
}
function setDeskBusy(value) {
  busy = value;
  document.querySelectorAll("#ticket-detail [data-action], #ticket-review [data-action], #reply-send")
    .forEach((control) => (control.disabled = value || control.dataset.blocked === "true"));
}
function communication(r) {
  const original = (r.events || []).find((event) => event.kind === "request");
  const messages = [
    B.message(original?.detail || r.message, { who: "客户原话", createdAt: original?.created_at }),
    ...(r.case_messages || []).map((entry) =>
      B.message(entry.body, {
        kind: entry.sender_role === "customer" ? "" : "staff user",
        label: (entry.sender_role === "customer" ? "客户 · " : "人工客服 · ") + entry.sender_name,
        createdAt: entry.created_at,
      }),
    ),
  ];
  return `<section class="ops-card"><h3>客户沟通</h3>${messages.join("")}
    ${
      r.can_message
        ? `<form id="reply-form"><label>回复客户<textarea id="reply-body" required maxlength="2000" rows="3" placeholder="输入回复，客户将在原会话中收到消息…"></textarea></label>
    <div id="quick-replies" class="toolbar quick-replies" aria-label="快捷话术"></div>
    <button class="primary-button" id="reply-send" type="submit" ${busy ? "disabled" : ""}>发送回复</button></form>`
        : ""
    }
  </section>`;
}
function reviewControls(r) {
  const review = r.review || {};
  if (!review.status && !r.execution?.recovery_required) return "";
  const pending = ["pending", "claimed"].includes(review.status);
  const assignedElsewhere = !!review.assignee && review.assignee !== user.username;
  const canDecide = pending && !assignedElsewhere && !r.read_only && !r.receipt;
  const approvalReady = r.status === "awaiting_approval" && review.revision === r.revision &&
    review.customer_confirmed && review.confirmed_revision === r.revision && !!r.approval_token &&
    r.next_nodes?.includes("approval");
  const manualRejection = ["retryable", "handoff"].includes(r.status) && review.revision === r.revision;
  const blocked = r.budget_exhausted
    ? `本版本（v${r.revision}）模型调用已达上限，无法继续重跑本版检查点。可切换至「修订方案」生成新版本（重置本版调用预算），或直接人工拒绝、回复客户。`
    : !pending
    ? "当前工单已处理。"
    : assignedElsewhere
      ? "此工单由其他坐席处理。"
      : r.status !== "awaiting_approval"
        ? "当前还没有可批准的方案。请核对诉求并修订方案。"
        : !review.customer_confirmed || review.confirmed_revision !== r.revision
          ? "等待客户确认当前版本。"
          : !r.approval_token || !r.next_nodes?.includes("approval")
            ? "当前版本的审批检查点不可用。请刷新并核对原工单。"
            : "";
  return `<section class="ops-card"><h3>审核操作</h3>
    <nav class="app-tabs review-tabs" aria-label="审核操作">
      <button class="${reviewMode === "decision" ? "active" : ""}" data-review-tab="decision" aria-pressed="${reviewMode === "decision"}">审核决策</button>
      <button class="${reviewMode === "revision" ? "active" : ""}" data-review-tab="revision" aria-pressed="${reviewMode === "revision"}">修订方案</button>
    </nav>
    ${blocked ? `<p class="review-blocked">${escapeHtml(blocked)}</p>` : ""}
    <div data-review-panel="decision" ${reviewMode === "decision" ? "" : "hidden"}>
      <label>复核备注<textarea id="review-note" maxlength="1000" rows="3" placeholder="例如：已核对客户确认、商品数量及适用规则。"></textarea></label>
      <div class="toolbar review-options">
        ${deskAction("claim", "接单", "secondary-button", !canDecide || review.status === "claimed")}
        ${deskAction("approve", "批准当前方案", "primary-button", !canDecide || !approvalReady)}
        ${deskAction("reject", "拒绝申请", "danger-button", !canDecide || !(approvalReady || manualRejection))}
      </div>
      ${recoveryControl(r)}
    </div>
    <div data-review-panel="revision" ${reviewMode === "revision" ? "" : "hidden"}>
      <label>修订后的客户诉求<textarea id="revised-request" maxlength="1000" rows="3" placeholder="例如：只退一条数据线，其他商品保留。"></textarea></label>
      <label>修订说明<textarea id="revision-note" maxlength="1000" rows="2" placeholder="记录调整原因，便于客户核对新版本。"></textarea></label>
      <p class="small-muted">提交后会生成新版本，客户需在原会话重新确认。</p>
      <div class="review-options">${deskAction("revise", "更新当前方案（需客户重新确认）", "primary-button", !canDecide || r.status === "running")}</div>
    </div></section>`;
}
function riskOverview(r) {
  return `<section class="ops-card"><div class="approval-head"><h3>AI 风险摘要</h3>${risk(r.risk_level)}</div>
    <p>${escapeHtml(r.risk_summary || "按当前工单事实核查。")}</p>
    <div class="policy-chips">${(r.risk_tags || []).map((tag) => `<span>${escapeHtml(tag)}</span>`).join("")}</div>
    ${B.route(r)}</section>`;
}
function reviewEvidence(r) {
  return `<section class="ops-card"><h3>专家核查依据</h3>
    ${Object.entries(r.team || {})
      .map(
        ([
          role,
          report,
        ]) => `<article class="team-agent"><div class="team-agent-top"><span class="member ${role === "policy" ? "policy" : "fulfillment"}">${role === "policy" ? "策" : "单"}</span><strong>${role === "policy" ? "政策专家" : "订单专家"}</strong></div>
      <p>${escapeHtml(report.summary)}</p></article>`,
      )
      .join("")}
    ${B.policyChips(r.assessment?.policies)}${B.policyReferences(r.assessment?.policies)}
    <details class="business-details"><summary>结构化核查记录</summary><pre>${escapeHtml(JSON.stringify({ team: r.team, synthesis: r.synthesis, self_check: r.self_check, route_decision: r.route_decision }, null, 2))}</pre></details>
    <details class="business-details"><summary>执行时间线（SSE） · ${number(r.events?.length)} 条</summary>
      ${(r.events || []).map((e) => `<div class="trace-event"><div class="actor">${escapeHtml(e.actor)} · ${escapeHtml(date(e.created_at))}</div><strong>${escapeHtml(e.title)}</strong>${e.detail ? `<details><summary>查看执行依据</summary><pre>${escapeHtml(e.detail)}</pre></details>` : ""}</div>`).join("")}
    </details>
  </section>`;
}
async function detail(id, { sync = false } = {}) {
  const request = ++detailRequest;
  selected = id;
  renderTickets();
  const r = await api("/desk/" + encodeURIComponent(id));
  if (request !== detailRequest || (sync && busy)) return;
  const fields = ["review-note", "revised-request", "revision-note", "reply-body"];
  const sameRun = displayedRun === id && selectedRevision === (r.revision || 1);
  const keepDraft = sameRun || (sync && displayedRun === id);
  const draft = keepDraft ? fields.map((name) => $(name)?.value) : [];
  const input = document.activeElement;
  const focusedDraft = keepDraft && fields.includes(input?.id);
  if (!sameRun) {
    reviewMode = "decision";
    $("ticket-detail").scrollTop = 0;
    $("ticket-review").scrollTop = 0;
  }
  selectedRevision = r.revision || 1;
  displayedRun = id;
  selectedApprovalToken = r.approval_token;
  $("detail-status").innerHTML = status(
    r.review?.status || r.status,
    statusNames[r.review?.status || r.status],
  );
  $("ticket-detail").innerHTML =
    B.execution(r, recoveryControl(r)) +
    summaryCard(r) +
    communication(r) +
    '<section class="ops-card"><h3>凭证画廊</h3><div id="desk-attachments" class="small-muted">正在读取凭证…</div></section>';
  $("ticket-review").innerHTML = riskOverview(r) + reviewControls(r) + reviewEvidence(r);
  fields.forEach((name, i) => {
    if ($(name) && draft[i] !== undefined) $(name).value = draft[i];
  });
  if (focusedDraft && $(input.id)) {
    $(input.id).focus({ preventScroll: true });
    $(input.id).setSelectionRange(input.selectionStart, input.selectionEnd, input.selectionDirection);
  }
  if (!sameRun) {
    $("ticket-detail").scrollTop = 0;
    $("ticket-review").scrollTop = 0;
  }
  const attachments = api("/attachments?run_id=" + encodeURIComponent(id))
    .then((rows) => {
      if (request !== detailRequest) return;
      $("desk-attachments").innerHTML = rows.length
        ? B.attachments(rows, workspace, { lightbox: true })
        : "<p>尚无附件。</p>";
    })
    .catch((error) => {
      if (request === detailRequest) $("desk-attachments").textContent = error.message;
    });
  if (r.can_message) {
    quickReplies ||= api("/desk/quick-replies").catch((error) => {
      quickReplies = null;
      throw error;
    });
    try {
      const replies = await quickReplies;
      if (request === detailRequest && $("quick-replies")) {
        $("quick-replies").innerHTML = replies
          .map(
            (reply, index) =>
              `<button type="button" data-quick-reply="${index}">${escapeHtml(reply.title)}</button>`,
          )
          .join("");
      }
    } catch (error) {
      if (request === detailRequest && !sync) notify(error.message);
    }
  }
  await attachments;
}
$("tickets").onclick = (event) => {
  const button = event.target.closest("[data-id]");
  if (button) detail(button.dataset.id).catch((e) => notify(e.message));
};
$("ticket-detail").addEventListener("submit", async (event) => {
  if (event.target.id !== "reply-form") return;
  event.preventDefault();
  const input = $("reply-body");
  if (!input.value.trim() || busy || displayedRun !== selected) return;
  const id = displayedRun;
  setDeskBusy(true);
  try {
    await api(`/desk/${encodeURIComponent(id)}/reply`, {
      method: "POST",
      body: JSON.stringify({ body: input.value.trim() }),
    });
    input.value = "";
    notify("回复已发送");
    await loadTickets();
    if (selected === id) await detail(id);
  } catch (error) {
    notify(error.message);
  } finally {
    setDeskBusy(false);
  }
});
$("ticket-detail").onclick = async (event) => {
  if (event.target.closest('[data-action="recover"]')) {
    await handleDeskAction(event);
    return;
  }
  const suggestion = event.target.closest("[data-quick-reply]");
  const preview = event.target.closest("[data-preview]");
  if (suggestion) {
    const replies = await quickReplies;
    const reply = replies?.[Number(suggestion.dataset.quickReply)];
    const input = $("reply-body");
    if (input && reply && $("ticket-detail").contains(suggestion)) {
      input.value = reply.body;
      input.focus();
    }
  }
  if (preview) {
    const original = preview.querySelector("img");
    const image = $("lightbox-image");
    image.src = original.src;
    image.alt = original.alt;
    $("lightbox-caption").textContent = original.alt;
    $("lightbox-download").href = preview.closest(".attachment-tile").querySelector("a[download]").href;
    $("evidence-lightbox").showModal();
  }
};
$("evidence-lightbox").addEventListener("click", (event) => {
  if (event.target !== $("evidence-lightbox")) return;
  const bounds = event.target.getBoundingClientRect();
  if (
    event.clientX < bounds.left ||
    event.clientX > bounds.right ||
    event.clientY < bounds.top ||
    event.clientY > bounds.bottom
  )
    event.target.close();
});
$("evidence-lightbox").addEventListener("close", () => $("lightbox-image").removeAttribute("src"));

$("ticket-review").onclick = async (event) => {
  const tab = event.target.closest("[data-review-tab]");
  if (tab) {
    reviewMode = tab.dataset.reviewTab;
    for (const button of $("ticket-review").querySelectorAll("[data-review-tab]")) {
      button.classList.toggle("active", tab === button);
      button.setAttribute("aria-pressed", tab === button);
    }
    for (const panel of $("ticket-review").querySelectorAll("[data-review-panel]")) {
      panel.hidden = panel.dataset.reviewPanel !== reviewMode;
    }
    return;
  }
  await handleDeskAction(event);
};
async function handleDeskAction(event) {
  const button = event.target.closest("[data-action]");
  if (!button || button.disabled || busy || displayedRun !== selected) return;
  const id = displayedRun;
  const revision = selectedRevision;
  const action = button.dataset.action;
  const revising = action === "revise";
  const message = $("revised-request")?.value.trim();
  if (revising && !message) {
    notify("请填写修订后的客户诉求。");
    $("revised-request")?.focus();
    return;
  }
  setDeskBusy(true);
  try {
    const result = await api(`/desk/${encodeURIComponent(id)}/${action}`, {
      method: "POST",
      body: JSON.stringify({
        revision,
        approval_token: selectedApprovalToken,
        note: ($(revising ? "revision-note" : "review-note")?.value || "").trim(),
        ...(revising ? { message } : {}),
      }),
    });
    if (action === "approve" && result.status === "retryable" && result.execution?.recovery_required &&
        result.events?.some((e) => e.kind === "fault" && e.revision === result.revision)) {
      notify(`执行阶段发生响应超时（本地回执已落库），请点击「${recoveryLabel}」验证幂等恢复。`);
    } else if (revising && result.status === "awaiting_approval") {
      notify(`原申请已更新为 v${result.revision}，等待客户重新确认。`);
    } else {
      notify("工单操作已保存");
    }
    await loadTickets();
    if (selected === id) await detail(id);
  } catch (error) {
    notify(error.message);
  } finally {
    setDeskBusy(false);
  }
}
$("search").oninput = renderTickets;
$("status-filter").onchange = () => loadTickets().catch((e) => notify(e.message));
$("risk-filter").onclick = (event) => {
  const button = event.target.closest("[data-risk]");
  if (!button) return;
  for (const filter of $("risk-filter").querySelectorAll("button"))
    filter.setAttribute("aria-pressed", filter === button);
  loadTickets().catch((error) => notify(error.message));
};
async function metrics() {
  const m = await api("/metrics");
  const total = m.statuses.reduce((sum, row) => sum + row.count, 0);
  const latency = (value) => (m.model_samples ? number(Math.round(value)) + " ms" : "暂无样本");
  $("metrics").innerHTML = `<div class="ops-stats">
    ${[
      ["任务总量", number(total)],
      ["返回 Tokens", number(m.returned_tokens)],
      ["模型延迟 P50", latency(m.model_p50_ms)],
      ["模型延迟 P95", latency(m.model_p95_ms)],
    ]
      .map(
        ([label, value]) =>
          `<article class="panel ops-stat"><small>${label}</small><strong>${value}</strong></article>`,
      )
      .join("")}
    </div>
    <div class="metric-detail-grid">
      <section class="panel ops-section"><h2>状态分布</h2>
        ${m.statuses.map((s) => `<div class="metric-row"><span>${escapeHtml(statusNames[s.status] || s.status)}</span><progress aria-label="${escapeHtml(statusNames[s.status] || s.status)}" value="${Number(s.count)}" max="${Math.max(1, total)}"></progress><small>${number(s.count)}</small></div>`).join("") || '<p class="small-muted">暂无任务。</p>'}
      </section>
      <section class="panel ops-section"><h2>Agent 与工具</h2>
        <div class="ops-details-grid">${m.roles.map((role) => `<div><strong>${escapeHtml(role.actor)}</strong><small>模型 ${number(role.model_calls)} 次 · 工具 ${number(role.tool_calls)} 次 · 错误 ${number(role.errors)} 次</small></div>`).join("") || '<p class="small-muted">暂无调用记录。</p>'}</div>
      </section>
    </div>`;
  $("audit").innerHTML = m.audit.length
    ? `<div class="table-scroll"><table><thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>目标</th><th>详情</th></tr></thead><tbody>
    ${m.audit.map((a) => `<tr><td>${escapeHtml(date(a.created_at))}</td><td>${escapeHtml(a.actor)}</td><td>${escapeHtml(a.action)}</td><td><code>${escapeHtml(a.target)}</code></td><td>${escapeHtml(a.detail)}</td></tr>`).join("")}</tbody></table></div>`
    : '<p class="small-muted">暂无操作记录。</p>';
}
let activeTab = "tickets";
async function selectTab(name) {
  clearTimeout(timer);
  activeTab = name;
  for (const button of document.querySelectorAll("[data-tab]")) {
    const active = button.dataset.tab === name;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
    $(button.dataset.tab + "-tab").hidden = !active;
  }
  if (name === "tickets") await loadTickets();
  if (name === "metrics") await metrics();
  if (name === "evaluation") await evaluation();
  if (name === "policies") await loadPolicies();
  if (name === "datasets") await loadDatasets();
}
for (const button of document.querySelectorAll("[data-tab]")) {
  button.onclick = () => selectTab(button.dataset.tab).catch((error) => notify(error.message));
}
$("refresh").onclick = async () => {
  try {
    await selectTab(activeTab);
    if (activeTab === "tickets" && selected) await detail(selected);
  } catch (error) {
    notify(error.message);
  }
};
let syncingDesk = false;
let lastDeskSync = -Infinity;
let deskSyncTimer;
async function syncDesk() {
  if (document.hidden || busy || syncingDesk || $("desk-panel").hidden || activeTab !== "tickets") return;
  clearTimeout(deskSyncTimer);
  const wait = 1500 - (performance.now() - lastDeskSync);
  if (wait > 0) {
    deskSyncTimer = setTimeout(syncDesk, wait);
    return;
  }
  lastDeskSync = performance.now();
  syncingDesk = true;
  const id = selected;
  try {
    await loadTickets();
    if (!busy && id && id === selected && id === displayedRun && activeTab === "tickets")
      await detail(id, { sync: true });
  } catch {
    // The existing ticket stays available if a background refresh fails.
  } finally {
    syncingDesk = false;
  }
}
window.addEventListener("focus", syncDesk);
document.addEventListener("visibilitychange", syncDesk);
async function evaluation() {
  clearTimeout(timer);
  evalData = await api("/model-evaluations");
  if (!$("model-catalog").children.length)
    $("model-catalog").innerHTML = evalData.catalog
      .map(
        (c) =>
          `<label><input type="checkbox" value="${escapeHtml(c.id)}" ${evalData.default_ids.includes(c.id) ? "checked" : ""}>${escapeHtml(c.title)}</label>`,
      )
      .join("");
  $("start-eval").disabled = !evalData.available || evalData.running;
  $("stop-eval").hidden = !evalData.running;
  document
    .querySelectorAll("#model-catalog input,#eval-strategy,#eval-budget")
    .forEach((e) => (e.disabled = evalData.running));
  const j = evalData.job;
  $("eval-result").innerHTML = j
    ? `<div class="ops-details-grid"><div><small>状态</small>${escapeHtml(j.status)}</div><div><small>通过 / 已运行 / 总数</small>${j.summary.passed} / ${j.summary.completed} / ${j.total_runs}</div><div><small>调用 / 上限</small>${j.calls_reserved} / ${j.max_calls}</div><div><small>返回 Tokens</small>${j.summary.tokens}</div></div><a class="ops-link" href="/api/model-evaluations/${encodeURIComponent(j.id)}/report?workspace=${encodeURIComponent(workspace)}" download>下载 JSON 报告 ↗</a>${j.cases.map((c) => `<details class="ops-eval-row"><summary>${c.passed ? "✓ 通过" : "× 未通过"} · ${escapeHtml(c.title)}</summary><pre>${escapeHtml(JSON.stringify({ plan: c.plan, failures: c.failures, assertions: c.assertions, model_calls: c.model_calls, usage: c.usage }, null, 2))}</pre></details>`).join("")}`
    : `<p>${evalData.available ? "尚无真实模型评测报告。" : "尚未加载真实模型配置；仍可运行下方免费回归。"}</p>`;
  if (evalData.running && !$("evaluation-tab").hidden)
    timer = setTimeout(() => evaluation().catch((e) => notify(e.message)), 1500);
}
$("start-eval").onclick = async () => {
  const case_ids = [...document.querySelectorAll("#model-catalog input:checked")].map((e) => e.value);
  if (!case_ids.length) {
    notify("请至少选择一个案例");
    return;
  }
  try {
    $("start-eval").disabled = true;
    await api("/model-evaluations", {
      method: "POST",
      body: JSON.stringify({
        case_ids,
        strategy: $("eval-strategy").value,
        max_calls: Number($("eval-budget").value),
      }),
    });
    await evaluation();
  } catch (error) {
    notify(error.message);
    $("start-eval").disabled = false;
  }
};
$("stop-eval").onclick = async () => {
  try {
    await api("/model-evaluations/" + evalData.job.id + "/cancel", {
      method: "POST",
    });
    await evaluation();
  } catch (error) {
    notify(error.message);
  }
};
$("offline-eval").onclick = async () => {
  try {
    $("offline-eval").disabled = true;
    await api("/evaluations/run", { method: "POST" });
    let report;
    do {
      await new Promise((r) => setTimeout(r, 1000));
      report = await api("/evaluations");
    } while (report.running);
    $("offline-result").textContent = report.report.summaries
      .map((s) => `${s.strategy}：${s.passed}/${s.total} 通过；模型调用 ${s.model_calls}`)
      .join("；");
  } catch (error) {
    notify(error.message);
  } finally {
    $("offline-eval").disabled = false;
  }
};
identify().catch((error) => {
  showLogin();
  if (error.message !== "请登录后继续") notify(error.message);
});

async function loadPolicies() {
  const data = await api("/policy-library?query=" + encodeURIComponent($("policy-query").value));
  const sources = Object.fromEntries((data.sources || []).map((s) => [s.id, s]));
  $("policy-library").innerHTML =
    '<p class="small-muted">' +
    escapeHtml(data.warning || data.scope || "") +
    "</p>" +
    (data.items || [])
      .map((p) => {
        const source = sources[p.source_id] || {};
        const url = B.safeURL(source.url);
        return `<details class="ops-eval-row"><summary>${escapeHtml(p.id)} · ${escapeHtml(p.title)}</summary><p>${escapeHtml(p.text)}</p><p class="small-muted">${escapeHtml(p.article)} · ${escapeHtml(p.kind)} · ${escapeHtml(p.version)}</p>${url ? `<a class="ops-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(source.title || "原始来源")} ↗</a>` : ""}${user.role === "admin" ? `<form class="policy-review" data-policy="${escapeHtml(p.id)}"><label>审核注释<input name="note" required maxlength="1000"></label><button class="secondary-button">保存审核注释</button></form>` : ""}</details>`;
      })
      .join("");
}
$("policy-search").onsubmit = (event) => {
  event.preventDefault();
  loadPolicies().catch((e) => notify(e.message));
};
$("policy-library").onsubmit = async (event) => {
  const form = event.target.closest(".policy-review");
  if (!form) return;
  event.preventDefault();
  try {
    await api("/admin/policy-library/revisions", {
      method: "POST",
      body: JSON.stringify({
        policy_id: form.dataset.policy,
        note: new FormData(form).get("note"),
        reviewed: true,
      }),
    });
    notify("审核注释已保存，原始条文保持原样。");
  } catch (error) {
    notify(error.message);
  }
};
let publicConfigured = false;
async function loadDatasets() {
  await Promise.all([loadModelConnection(), loadDatasetCatalog(), loadOrderDataset()]);
  await publicReport();
}
async function loadModelConnection() {
  const config = await api("/config");
  publicConfigured = config.model_configured;
  $("model-connection").innerHTML = `<div class="ops-details-grid">
    <div><small>当前模式</small>${badge(config.mode === "llm" ? "实时模型" : "规则演示", "blue")}</div>
    <div><small>模型配置</small>${badge(config.model_configured ? "已配置" : "未配置", config.model_configured ? "success" : "muted")}</div>
    <div><small>模型</small>${escapeHtml(config.model || "未配置")}</div>
    <div><small>服务商主机</small>${escapeHtml(config.provider_host || "未配置")}</div>
    <div><small>默认策略</small>${escapeHtml(B.strategies[config.default_strategy])}</div>
    <div><small>运行引擎</small>${escapeHtml(config.engine)}</div>
  </div>`;
}
async function loadDatasetCatalog() {
  const data = await api("/datasets/catalog");
  const source = B.safeURL(data.source?.repository);
  $("dataset-catalog").innerHTML = `<p>${escapeHtml(data.scope)}</p><div class="ops-details-grid">
    <div><small>公开任务</small>${number(data.tasks)}</div>
    <div><small>开发 / 留出</small>${number(data.split.development)} / ${number(data.split.heldout)}</div>
    <div><small>已适配任务</small>${escapeHtml(data.supported_plan_subset.join("、"))}</div>
    <div><small>许可证</small>${escapeHtml(data.source?.license)} ${source ? `· <a href="${escapeHtml(source)}" target="_blank" rel="noopener noreferrer">原始项目 ↗</a>` : ""}</div>
  </div>`;
}
$("public-eval").onclick = async () => {
  $("public-eval").disabled = true;
  try {
    await api("/admin/datasets/evaluate", { method: "POST", body: JSON.stringify({ max_calls: 10 }) });
    await publicReport();
  } catch (error) {
    notify(error.message);
    $("public-eval").disabled = !publicConfigured;
  }
};
async function publicReport() {
  const data = await api("/admin/datasets/report");
  $("public-eval").disabled = data.running || !publicConfigured;
  const report = data.report;
  const message = data.running
    ? "评测运行中…"
    : publicConfigured
      ? "尚无公开任务评测报告。"
      : "配置模型后可运行公开任务评测。";
  $("public-result").innerHTML = report
    ? `<div class="ops-details-grid">
        <div><small>语义评估</small>${report.summary.semantic_score == null ? "未评估" : (report.summary.semantic_score * 100).toFixed(1) + "%"}</div>
        <div><small>实际运行 / 已适配</small>${number(report.summary.run)} / ${number(report.summary.supported_cases)}</div>
        <div><small>实际请求</small>${number(report.summary.calls_reserved)}</div>
        <div><small>返回 Tokens</small>${number(report.summary.returned_tokens)}</div>
      </div><p>${escapeHtml(report.scope)}</p><details class="business-details"><summary>查看用例报告</summary><pre>${escapeHtml(JSON.stringify(report.cases, null, 2))}</pre></details>`
    : `<p class="small-muted">${message}</p>`;
  if (data.running && !$("datasets-tab").hidden)
    timer = setTimeout(() => publicReport().catch((err) => notify(err.message)), 1500);
}
$("seed-orders").onclick = async () => {
  $("seed-orders").disabled = true;
  try {
    const result = await api("/admin/sandbox-orders", {
      method: "POST",
      body: "{}",
    });
    $("seed-result").textContent =
      "新建批次 " +
      (result.batch_id || "") +
      "：" +
      (result.order_ids || []).join("、") +
      " · 客户登录后刷新订单即可使用。";
  } catch (error) {
    notify(error.message);
  } finally {
    $("seed-orders").disabled = false;
  }
};

async function loadOrderDataset() {
  const data = await api("/datasets/orders");
  const s = data.source;
  $("order-dataset-preview").innerHTML =
    `<p><a href="${escapeHtml(B.safeURL(s.source_url))}" target="_blank" rel="noopener">${escapeHtml(s.name)}</a> · ${escapeHtml(s.license)} · ${escapeHtml(s.citation)}</p><p>从 ${s.original_rows.toLocaleString()} 行原始交易中固定选择 ${s.sale_invoices} 张完整销售票据、${s.cancellation_invoices} 张取消票据，共 ${s.selected_rows} 行。每次按钮导入前6张销售票据。</p><p>${escapeHtml(data.replay_note)}</p><p>原始历史模式：${escapeHtml(data.modes.history)}<br>演练副本模式：${escapeHtml(data.modes.replay)}<br>匿名原客户编号奇数映射 customer，偶数映射 customer2；仅代表演示身份。</p><details><summary>销售票据原始预览</summary><pre>${escapeHtml(JSON.stringify(data.preview, null, 2))}</pre></details><details><summary>取消票据原始预览（不推断退款原因、不关联销售、不生成可执行申请）</summary><pre>${escapeHtml(JSON.stringify(data.cancellation_preview, null, 2))}</pre></details>`;
}
let datasetRequestId;
$("dataset-mode").onchange = () => {
  datasetRequestId = null;
};
$("import-orders").onclick = async () => {
  $("import-orders").disabled = true;
  datasetRequestId ||= crypto.randomUUID();
  try {
    const result = await api("/admin/dataset-orders", {
      method: "POST",
      body: JSON.stringify({
        mode: $("dataset-mode").value,
        count: 6,
        request_id: datasetRequestId,
      }),
    });
    $("import-result").textContent =
      `批次 ${result.batch_id} · ${result.mode === "replay" ? "中国规则演练副本" : "原始历史（仅查询）"} · GBP · ` +
      result.orders
        .map((o) => `${o.customer_id === "C001" ? "customer" : "customer2"}: ${o.order_id}`)
        .join("；") +
      "。客户刷新并筛选订单来源。";
    datasetRequestId = null;
  } catch (error) {
    notify(error.message);
  } finally {
    $("import-orders").disabled = false;
  }
};

$("seed-settlement").onclick = async () => {
  $("seed-settlement").disabled = true;
  try {
    const r = await api("/admin/settlement-orders", {
      method: "POST",
      body: "{}",
    });
    $("settlement-seed-result").textContent = r.order_id + " · " + r.note;
  } catch (e) {
    notify(e.message);
  } finally {
    $("seed-settlement").disabled = false;
  }
};
