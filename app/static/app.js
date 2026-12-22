const workspaceChoices = ["customer", "support", "admin"];
const requestedWorkspace = new URLSearchParams(location.search).get("workspace");
let workspace = workspaceChoices.includes(requestedWorkspace) ? requestedWorkspace : "customer";
sessionStorage.setItem("aftercare-workspace", workspace);
const $ = (id) => document.getElementById(id);
const B = AftercareBusiness;
const { esc, money, icon, badge, status, risk, actions: actionNames, strategies: strategyNames } = B;
const names = {
  awaiting_approval: "待确认",
  needs_input: "待补充",
  completed: "已完成",
  rejected: "不符合规则",
  handoff: "转人工",
  cancelled: "已撤回",
  retryable: "待恢复",
  stale: "方案失效",
  running: "处理中",
};
const orderNames = {
  delivered: "已签收",
  pending: "待发货",
  shipped: "运输中",
  cancelled: "已取消",
  historical: "历史交易 · 签收未知",
};
const terminalStatuses = ["completed", "rejected", "cancelled", "stale"];

let state = {
  orders: [],
  runs: [],
  receipts: [],
  config: null,
  current: null,
  selected: "O1001",
  busy: false,
  page: "workspace",
  deletedOrders: [],
  deletedRuns: [],
  orderTrash: false,
  runTrash: false,
  orderSelection: new Set(),
  runSelection: new Set(),
  listBusy: false,
};
let toastTimer,
  policyTimer,
  policyRequest = 0;
let attachmentRows = [],
  attachmentRequest = 0,
  uploading = false;
let conversationRequest = 0;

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
  if (response.status === 401) {
    location.replace("/operations?workspace=" + encodeURIComponent(workspace));
    throw new Error("请先登录");
  }
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "请求无效，请检查输入。");
  return data;
}
function toast(message) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 5500);
}
function isCaseMessage(run) {
  return (
    run?.can_message &&
    !terminalStatuses.includes(run.status) &&
    (["awaiting_approval", "handoff", "retryable"].includes(run.status) ||
      ["pending", "claimed"].includes(run.review?.status))
  );
}
function composerMode() {
  if (state.current?.read_only) return "new";
  if (state.current?.status === "needs_input") return "clarify";
  return isCaseMessage(state.current) ? "note" : "new";
}
function setBusy(value) {
  state.busy = value;
  const mode = composerMode();
  const unresolved =
    state.current && ["awaiting_approval", "handoff", "retryable", "running"].includes(state.current.status);
  $("new-run").disabled = value || uploading;
  $("refresh-run").disabled = value;
  $("strategy").disabled = value;
  $("message").disabled = value;
  $("team-results").classList.toggle("working", value);
  $("team-progress").textContent = value ? "正在处理…" : "";
  $("send").disabled = value || (unresolved && mode === "new" && state.current.status === "running");
  $("send").innerHTML = value ? "处理中…" : (mode === "note" ? "发送留言 " : "发送 ") + icon("send");
  $("message").placeholder = {
    new: "告诉我你想退换的商品，或直接咨询售后规则…",
    note: "向客服补充说明或咨询问题…",
    clarify: "请补充上方问题需要的信息…",
  }[mode];
  $("composer-hint").textContent = {
    new: "Enter 发送 · Shift + Enter 换行",
    note: "给客服补充留言",
    clarify: "继续当前会话",
  }[mode];
  $("upload-evidence").disabled = value || uploading || !state.current?.can_message;
  document.querySelectorAll(".approval-actions button, #retry-run, #handoff-run, #budget-new-run").forEach((button) => {
    button.disabled = value || (uploading && ["plan-evidence", "budget-new-run"].includes(button.id));
  });
}
function parseDetail(detail) {
  try {
    return JSON.stringify(JSON.parse(detail), null, 2);
  } catch {
    return detail;
  }
}

async function refreshData() {
  const [orders, runs, receipts, deletedOrders, deletedRuns] = await Promise.all([
    api("/orders"),
    api("/runs"),
    api("/receipts"),
    state.orderTrash ? api("/orders?deleted=true") : Promise.resolve([]),
    state.runTrash ? api("/runs?deleted=true") : Promise.resolve([]),
  ]);
  Object.assign(state, { orders, runs, receipts, deletedOrders, deletedRuns });
  if (state.selected && !orders.some((order) => order.id === state.selected))
    state.selected = orders[0]?.id || null;
  renderOrders();
  renderHistory();
  if (state.page === "receipts") renderReceipts();
}

function available(order) {
  return (
    order.status === "delivered" &&
    order.source?.mode !== "history" &&
    order.items.some((item) => item.quantity > item.serviced)
  );
}
function itemActions(order, item) {
  if (state.orderTrash || order.id !== state.selected || order.source?.mode === "history") return "";
  if (order.status === "pending") {
    return item === order.items[0]
      ? '<div class="item-actions"><button data-item-action="cancel" data-item="' +
          esc(item.id) +
          '">取消订单</button></div>'
      : "";
  }
  if (order.status !== "delivered" || item.quantity <= item.serviced) return "";
  return (
    '<div class="item-actions">' +
    [
      ["return", "申请退货"],
      ["exchange", "申请换货"],
      ["policy", "咨询规则"],
    ]
      .map(
        ([action, label]) =>
          '<button data-item-action="' + action + '" data-item="' + esc(item.id) + '">' + label + "</button>",
      )
      .join("") +
    "</div>"
  );
}
function renderOrders() {
  const origin = $("order-origin").value;
  const query = $("order-search").value.trim().toLowerCase();
  const filter = $("order-status").querySelector('[aria-pressed="true"]').dataset.orderStatus;
  const visible = (state.orderTrash ? state.deletedOrders : state.orders).filter(
    (o) =>
      (origin === "all" || (origin === "synthetic" ? !o.source : o.source?.mode === origin)) &&
      (filter === "all" ||
        (filter === "available"
          ? available(o)
          : filter === "history"
            ? o.source?.mode === "history"
            : o.status === filter)) &&
      [o.id, ...o.items.map((item) => item.name)].join(" ").toLowerCase().includes(query),
  );
  $("order-count").textContent = visible.length;
  $("orders").innerHTML =
    visible
      .map((o) => {
        const selected = !state.orderTrash && o.id === state.selected;
        const total =
          o.settlement?.cash_paid_cents ??
          o.items.reduce((sum, item) => sum + item.price_cents * item.quantity, 0);
        return `<article class="order-row ${selected ? "selected" : ""}" ${state.orderTrash ? "" : `data-order-row="${esc(o.id)}"`}>
      ${state.orderBulk || state.orderTrash ? `<label class="record-check" title="${esc(o.delete_block_reason)}"><input type="checkbox" data-select-order="${esc(o.id)}">选择订单</label>` : ""}
      <button class="order-card" ${state.orderTrash ? "disabled" : `data-order="${esc(o.id)}"`} aria-pressed="${selected}">
        <strong>${esc(o.id)}</strong>${status(o.status, orderNames[o.status])}<time datetime="${esc(o.display_time)}" title="${esc(o.time_basis)}">${esc(B.date(o.display_time))}</time>
      </button>
      ${o.items
        .map(
          (item) => `<div class="product-item">
        <span class="product-icon ${esc(item.category)}">${icon(item.category)}</span>
        <div><div class="product-label"><strong>${esc(item.name)}</strong><span class="product-price">${money(item.price_cents, o.currency)} × ${B.number(item.quantity)}</span></div>
        <small class="product-spec">${esc(item.sku_spec)}</small>
        <div class="product-meta">${(item.service_badges || []).map((label) => `<span>${esc(label)}</span>`).join("")}<small>余 ${B.number(item.quantity - item.serviced)} 件</small></div>
        ${itemActions(o, item)}</div></div>`,
        )
        .join("")}
      <div class="order-total"><span>${o.source ? badge(o.source.mode === "replay" ? "UCI · 演练" : "UCI · 历史") : "实付"}</span><b>${money(total, o.currency)}</b></div>
    </article>`;
      })
      .join("") || '<p class="empty-content">没有符合条件的订单。</p>';
  syncListControls("orders", visible);
  const order = state.orders.find((o) => o.id === state.selected);
  const linked = state.current?.plan?.order_id
    ? state.orders.find((o) => o.id === state.current.plan.order_id)
    : null;
  const context = composerMode() === "new" ? order : linked;
  $("selected-context").innerHTML = context
    ? `<div class="context-chip"><span>关联订单 ${esc(context.id)} · ${context.items.map((i) => esc(i.name)).join(" / ")}</span><button type="button" id="clear-context" aria-label="清除关联订单">×</button></div>`
    : "未关联订单 · 可直接咨询售后规则";
  renderOrderSource(linked || order);
}
function renderOrderSource(order) {
  if (!order) {
    $("order-source").innerHTML = '<p class="small-muted">选择一笔订单查看商品与结算。</p>';
    return;
  }
  const s = order.source;
  const source = B.safeURL(s?.source_url);
  $("order-source").innerHTML =
    `<p><strong>${esc(order.id)}</strong> · ${esc(orderNames[order.status])}</p><p class="small-muted">${order.items.map((item) => esc(item.name)).join(" / ")}</p>` +
    (s
      ? `<details class="business-details"><summary>UCI 公开订单 · ${s.mode === "replay" ? "演练副本" : "历史记录"}</summary>
      ${source ? `<a href="${esc(source)}" target="_blank" rel="noopener noreferrer">${esc(s.dataset_name)} ↗</a>` : esc(s.dataset_name)}
      <p>原票据 ${esc(s.invoice_no)} · ${esc(s.country)} · GBP<br>${esc(s.invoice_date)} · ${esc(s.license)}</p><p>${esc(s.scope)}</p>
      <details><summary>原始商品记录</summary>${(s.original_lines || []).map((line) => `<p>${esc(line.description)} · ${esc(line.stock_code)}<br>${B.number(line.quantity)} 件 · £${esc(line.unit_price)} · 来源行 ${B.number(line.source_row)}</p>`).join("")}</details></details>`
      : "") +
    B.order(order);
}
function renderHistory() {
  $("history").innerHTML =
    state.runs
      .slice(0, 5)
      .map(
        (run) =>
          `<button class="history-row ${run.id === state.current?.id ? "active" : ""}" data-run="${esc(run.id)}"><span class="status-dot ${esc(run.status)}"></span><strong>${esc(run.order_id || "规则咨询")}</strong><span class="history-name">${esc(run.message)}</span><span>${esc(names[run.status] || run.status)}</span></button>`,
      )
      .join("") || '<p class="small-muted">暂无会话。</p>';
}
const policyQuestion = "七天无理由退货运费谁承担？";
function welcome() {
  const examples = [
    ["partial", "return", "部分退货", "只退其中一件，其他商品保留"],
    ["cancel", "cancel", "取消待发货订单", "订单还没发出，想取消"],
    ["quality", "shield", "定制商品质量售后", "刻字杯子到货破损"],
    ["policy", "book", "运费与退货规则咨询", policyQuestion],
  ];
  return `<div class="welcome"><span class="welcome-mark">${icon("spark")}</span><h3>你好，有什么可以帮你？</h3>
    <p>可以从左侧选择商品，也可以直接问我售后规则。</p><div class="quick-examples">
    ${examples.map(([kind, symbol, title, copy]) => `<button data-example="${kind}">${icon(symbol)}<span><strong>${title}</strong><small>${copy}</small></span><span class="quick-arrow" aria-hidden="true">↗</span></button>`).join("")}
    </div></div>`;
}
function chat(body, user = false, createdAt) {
  return B.message(body, {
    who: user ? state.user?.username || "你" : "智能售后助手",
    kind: user ? "user" : "",
    createdAt,
  });
}
function renderTeam(run) {
  const strategy = run?.strategy || $("strategy").value;
  const actual = run?.effective_strategy || strategy;
  const multi = actual === "multi";
  const reports = { ...(run?.team || {}) };
  const roles = [
    {
      key: "synthesis",
      label: "协调 Agent",
      mark: "协",
      cls: "coordinator",
      actors: ["协调 Agent", "协调汇总 Agent"],
      report: run?.synthesis,
      description: "理解诉求，汇总核查结论",
    },
    {
      key: "policy",
      label: "政策核查 Agent",
      mark: "策",
      cls: "policy",
      actors: ["政策核查 Agent"],
      report: reports.policy,
      description: "只读规则，核查政策与例外",
    },
    {
      key: "fulfillment",
      label: "订单核查 Agent",
      mark: "单",
      cls: "fulfillment",
      actors: ["订单核查 Agent"],
      report: reports.fulfillment,
      description: "回读订单，核对数量与金额",
    },
  ];
  if (actual === "self_check" || !run)
    roles.push({
      key: "self_check",
      label: "协调自检",
      mark: "检",
      cls: "coordinator",
      actors: ["协调自检"],
      report: run?.self_check,
      description: "额外一轮核对原话与候选",
    });
  $("team-results").innerHTML =
    `<div class="team-result-heading"><h3>AI 协作核查</h3><small id="team-progress"></small></div>${B.route(run)}${roles
      .map((role) => {
        const enabled =
          role.key === "synthesis" || (role.key === "self_check" ? actual === "self_check" : multi);
        const report = role.report;
        const events = (run?.events || []).filter(
          (e) => role.actors.includes(e.actor) && (e.revision || 1) === (run?.revision || 1),
        );
        const calls = events.filter((e) => e.kind === "model").length;
        const tokens = events
          .filter((e) => e.kind === "usage")
          .reduce((sum, e) => {
            try {
              return sum + (JSON.parse(e.detail).total_tokens || 0);
            } catch {
              return sum;
            }
          }, 0);
        const decision = report
          ? {
              eligible: "已通过",
              rejected: "不符合规则",
              needs_input: "需补充",
              handoff: "需复核",
              proceed: "同意继续",
              pause: "分歧",
            }[report.decision] ||
            report.decision ||
            (role.key === "synthesis" ? "已理解诉求" : "已完成核查")
          : !enabled
            ? "未委派"
            : run
              ? role.key === "synthesis" && run.plan
                ? "已理解诉求"
                : run.status === "retryable"
                  ? "尚未完成"
                  : "本轮未委派"
              : "准备就绪";
        const summary =
          report?.summary ||
          (role.key === "synthesis" && run?.plan ? run.plan.summary : "") ||
          role.description;
        return `<article class="team-agent ${!enabled ? "inactive" : ""}"><div class="team-agent-top"><span class="member ${role.cls}">${role.mark}</span><strong>${role.label}</strong>${badge(decision, report ? (["eligible", "proceed"].includes(report.decision) ? "success" : report.decision === "rejected" ? "danger" : "warning") : "muted")}</div><p>${esc(summary.length > 96 ? summary.slice(0, 96) + "…" : summary)}</p>${summary.length > 96 ? `<details class="agent-report-detail"><summary>完整核查结论</summary><p>${esc(summary)}</p></details>` : ""}${report?.policy_ids ? `<div class="policy-chips">${report.policy_ids.map((id) => `<span>${esc(id)}</span>`).join("")}</div>` : ""}${role.key === "fulfillment" && report ? `<small>版本 v${esc(report.order_version)} · 核算 ${money(report.amount_cents, run?.currency)}</small>` : ""}<small>${calls} 次调用 · ${tokens.toLocaleString()} Tokens</small></article>`;
      })
      .join(
        "",
      )}${run?.assessment?.team_agreed === false ? '<div class="receipt-note warning">发现分歧，自动执行已暂停。请查看各 Agent 结论。</div>' : ""}`;
}
function planCard(run) {
  const p = run.plan,
    a = run.assessment;
  if (!p || !a || !["return", "exchange", "cancel"].includes(p.action)) return "";
  const confirmable =
    run.status === "awaiting_approval" && !run.read_only && !run.execution?.recovery_required;
  const waiting = ["pending", "claimed"].includes(run.review?.status) && run.review.customer_confirmed;
  const review = state.config?.staff_review_required || a.requires_staff;
  return `<section class="approval-card" aria-label="售后方案">
    <div class="approval-head"><h3>${esc(actionNames[p.action])}方案</h3>${status(run.status, waiting ? "待客服复核" : names[run.status])}</div>
    ${B.versions(run)}
    <dl class="plan-details">
      <div><dt>订单 / 商品</dt><dd>${esc(p.order_id)} · ${esc(a.item_name || "整单商品")}</dd></div>
      <div><dt>处理数量</dt><dd>${p.action === "cancel" ? "整单" : B.number(p.quantity) + " 件"}</dd></div>
      <div><dt>申请原因</dt><dd>${esc({ quality: "质量问题", change_mind: "个人原因", unknown: "待确认" }[p.reason] || p.reason)}</dd></div>
      <div class="amount"><dt>${run.receipt ? "回执金额" : "预估退款"}</dt><dd>${(run.receipt?.amount_cents ?? a.amount_cents) == null ? "待核算" : money(run.receipt?.amount_cents ?? a.amount_cents, run.receipt?.currency || run.currency)}</dd></div>
    </dl>
    ${B.details(a.settlement, run.currency)}${B.policyChips(a.policies)}${B.policyReferences(a.policies)}
    ${
      confirmable
        ? `<div class="approval-actions">
      ${waiting ? "" : `<button id="approve-run" class="primary-button">${review ? "确认并提交客服复核" : "确认并执行"}</button>`}
      <button id="decline-run" class="secondary-button">撤回申请</button>
      ${run.can_message ? `<button id="plan-evidence" class="text-button">${icon("clip")}上传凭证</button>` : ""}
      ${run.review?.status ? "" : '<button id="handoff-run" class="text-button">转人工客服</button>'}
    </div>`
        : ""
    }
  </section>`;
}
function renderTimeoutBanner() {
  const r = state.current;
  const armed = (composerMode() === "new" && $("simulate-timeout").checked) ||
    (r?.simulate_timeout && !terminalStatuses.includes(r.status) && !r.receipt && !r.events?.some((e) => e.kind === "fault"));
  $("timeout-banner").hidden = !armed;
  $("timeout-banner").textContent = armed
    ? "模拟超时已开启 · 将在客服批准执行时触发待恢复" +
      (r?.status === "needs_input" ? "。请先补充完信息并确认方案。" : "")
    : "";
}

function renderCurrent({ scroll = true } = {}) {
  const r = state.current;
  renderTimeoutBanner();
  renderTeam(r);
  if (!r) {
    $("conversation").innerHTML = welcome();
    $("trace").innerHTML = '<p class="small-muted">发起会话后可查看核查与执行记录。</p>';
    $("run-info").textContent = "";
    $("usage").textContent = "";
    $("flow-steps")
      .querySelectorAll("li")
      .forEach((step) => (step.className = ""));
    setBusy(state.busy);
    return;
  }
  const events = r.events || [];
  const original = events
    .filter((e) => ["request", "clarification"].includes(e.kind))
    .map((e) => chat(e.detail, true, e.created_at));
  const pending = ["pending", "claimed"].includes(r.review?.status);
  const reply =
    pending && r.review.customer_confirmed && r.status === "awaiting_approval"
      ? "已收到你的确认，客服正在复核。你可以在这里继续补充说明。"
      : r.response || "已收到你的申请。";
  const plan = planCard(r);
  const hasPlanControls = plan && r.status === "awaiting_approval" && !r.execution?.recovery_required;
  const hasHandoff =
    !hasPlanControls &&
    !r.read_only &&
    !r.review?.status &&
    !["completed", "handoff", "cancelled", "stale"].includes(r.status);
  const limit = r.call_limit ??
    (r.strategy === "single" ? state.config?.max_model_calls : state.config?.team_max_model_calls);
  $("conversation").innerHTML =
    original.join("") +
    chat(reply) +
    (plan ||
      `<div class="answer-policies">${B.policyChips(r.assessment?.policies)}${B.policyReferences(r.assessment?.policies)}</div>`) +
    (hasHandoff && !r.budget_exhausted ? '<button id="handoff-run" class="secondary-button">转人工客服</button>' : "") +
    (r.execution && (plan || r.review?.status || r.receipt) ? B.execution(r) : "") +
    (r.receipt
      ? `<div class="receipt-note"><strong>${r.status === "retryable" ? "已登记业务回执 · 等待恢复" : "已核验业务回执"}</strong><p><code>${esc(r.receipt.id)}</code></p><p>${esc(actionNames[r.receipt.action])} · ${B.number(r.receipt.quantity)} 件 · ${money(r.receipt.amount_cents, r.receipt.currency)}</p></div>`
      : "") +
    (r.budget_exhausted
      ? `<div class="receipt-note warning" id="budget-warning" role="status">
          <p>当前版本模型调用已达上限（${B.number(r.model_calls)} / ${B.number(limit)} 次），无法继续从检查点恢复。</p>
          ${hasHandoff
            ? '<button id="handoff-run" class="secondary-button">转人工客服处理</button>'
            : '<p>已转交客服处理，可在下方留言等待客服修订，或新建申请。</p><button id="budget-new-run" class="secondary-button">＋ 新建申请</button>'}
        </div>`
      : r.can_retry === true
        ? '<div class="receipt-note warning"><p>可以从原检查点继续处理。</p><button id="retry-run" class="primary-button">从检查点恢复</button></div>'
        : "") +
    (r.case_messages || [])
      .map((entry) =>
        B.message(entry.body, {
          kind: entry.sender_role === "customer" ? "user" : "staff",
          label: entry.sender_role === "customer" ? "补充留言" : "人工客服 · " + entry.sender_name,
          createdAt: entry.created_at,
        }),
      )
      .join("");

  $("run-info").innerHTML = `${status(r.status, names[r.status])} <code>${esc(r.id)}</code>`;
  $("trace").innerHTML = events.map((e) => traceEvent(e)).join("");
  $("usage").textContent =
    `本版模型调用 ${B.number(r.model_calls)} / ${B.number(limit)} 次 · ${B.number(r.usage?.total_tokens)} Tokens · 本申请累计 ${B.number(r.total_model_calls ?? r.model_calls)} 次`;
  const phase =
    r.status === "completed"
      ? 4
      : pending || events.some((e) => ["commit", "dedupe"].includes(e.kind))
        ? 3
        : r.status === "awaiting_approval"
          ? 2
          : events.some((e) => e.kind === "validation")
            ? 1
            : 0;
  $("flow-steps")
    .querySelectorAll("li")
    .forEach((step, i) => {
      step.className = i < phase ? "done" : i === phase ? "current" : "";
    });
  for (const [id, approve] of [
    ["approve-run", true],
    ["decline-run", false],
  ]) {
    $(id)?.addEventListener("click", () =>
      resume({ approve, approval_token: r.approval_token, revision: r.revision }),
    );
  }
  for (const [id, action] of [
    ["handoff-run", "handoff"],
    ["retry-run", "retry"],
  ]) {
    $(id)?.addEventListener("click", async () => {
      if (state.busy) return;
      setBusy(true);
      try {
        await acceptRun(await api(`/runs/${encodeURIComponent(r.id)}/${action}`, { method: "POST" }));
      } catch (error) {
        toast(error.message);
      } finally {
        setBusy(false);
      }
    });
  }
  $("plan-evidence")?.addEventListener("click", chooseEvidence);
  $("budget-new-run")?.addEventListener("click", () => resetRun());
  setBusy(state.busy);
  if (scroll) $("conversation").scrollTop = $("conversation").scrollHeight;
}
function traceEvent(e) {
  return `<div class="trace-event"><div class="actor"><span>${esc(e.actor)}</span>${e.created_at ? `<time datetime="${esc(e.created_at)}">${esc(new Date(e.created_at).toLocaleTimeString("zh-CN"))}</time>` : ""}</div>
    <div class="event-title">${esc(e.title)}</div>${e.detail ? `<details><summary>查看执行依据</summary><pre>${esc(parseDetail(e.detail))}</pre></details>` : ""}</div>`;
}
function renderEvidence() {
  const conversation = $("conversation");
  const pinnedToBottom = conversation.scrollHeight - conversation.scrollTop - conversation.clientHeight < 24;
  $("evidence-list").hidden = $("order-evidence").hidden = !attachmentRows.length;
  $("evidence-list").innerHTML = B.attachments(attachmentRows, workspace, { compact: true });
  $("order-evidence").innerHTML = B.attachments(attachmentRows, workspace);
  if (pinnedToBottom) conversation.scrollTop = conversation.scrollHeight;
}
async function loadEvidence(id) {
  const request = ++attachmentRequest;
  try {
    const rows = await api("/attachments?run_id=" + encodeURIComponent(id));
    if (request !== attachmentRequest || state.current?.id !== id) return;
    attachmentRows = rows;
    renderEvidence();
  } catch (error) {
    if (request === attachmentRequest) toast(error.message);
  }
}
function chooseEvidence() {
  if (!state.busy && !uploading && state.current?.can_message) $("evidence-file").click();
}
$("upload-evidence").innerHTML = icon("clip") + "上传凭证";
$("upload-evidence").onclick = chooseEvidence;
$("evidence-file").onchange = async () => {
  const input = $("evidence-file"),
    file = input.files[0],
    run = state.current;
  input.value = "";
  if (!file || !run?.can_message || uploading) return;
  if (!["image/png", "image/jpeg", "application/pdf"].includes(file.type))
    return toast("请选择 PNG、JPEG 或 PDF 文件");
  if (file.size > 2 * 1024 * 1024) return toast("附件不得超过 2MB");
  uploading = true;
  setBusy(state.busy);
  try {
    const params = new URLSearchParams({ run_id: run.id, filename: file.name });
    await api("/attachments?" + params, {
      method: "POST",
      headers: { "Content-Type": file.type },
      body: file,
    });
    if (state.current?.id === run.id) await loadEvidence(run.id);
    toast("凭证已上传");
  } catch (error) {
    toast(error.message);
  } finally {
    uploading = false;
    setBusy(state.busy);
  }
};
async function acceptRun(run) {
  if (state.current?.id !== run.id) {
    attachmentRows = [];
    renderEvidence();
  }
  state.current = run;
  sessionStorage.setItem("aftercare-run", run.id);
  state.selected = null;
  if (run.plan?.order_id && state.orders.some((o) => o.id === run.plan.order_id))
    state.selected = run.plan.order_id;
  $("strategy").value = run.strategy;
  renderCurrent();
  renderOrders();
  if (run.can_message || run.plan?.order_id) void loadEvidence(run.id);
  await refreshData();
}
async function resume(body) {
  if (state.busy) return;
  setBusy(true);
  try {
    await acceptRun(
      await api(`/runs/${state.current.id}/resume`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    );
  } catch (e) {
    toast(e.message);
  } finally {
    setBusy(false);
  }
}
async function submit(event) {
  event?.preventDefault();
  if (state.busy) return;
  if (uploading) return toast("凭证上传中，请稍候。");
  const message = $("message").value.trim();
  if (!message) return;
  const mode = composerMode();
  setBusy(true);
  try {
    if (mode === "note") {
      await acceptRun(
        await api(`/runs/${encodeURIComponent(state.current.id)}/messages`, {
          method: "POST",
          body: JSON.stringify({ body: message }),
        }),
      );
    } else if (mode === "clarify") {
      await resumeDirect(message);
    } else {
      const run = await api(state.config?.asynchronous_jobs ? "/jobs" : "/runs", {
        method: "POST",
        body: JSON.stringify({
          message,
          order_id: state.selected,
          strategy: $("strategy").value,
          simulate_timeout: $("simulate-timeout").checked,
        }),
      });
      if (run.events_url) await watchJob(run);
      else await acceptRun(run);
      $("simulate-timeout").checked = false;
      renderTimeoutBanner();
    }
    $("message").value = "";
  } catch (e) {
    toast(e.message);
  } finally {
    setBusy(false);
  }
}
async function resumeDirect(message) {
  await acceptRun(
    await api(`/runs/${state.current.id}/resume`, {
      method: "POST",
      body: JSON.stringify({ message, revision: state.current.revision }),
    }),
  );
}
function watchJob(job) {
  $("conversation").innerHTML = chat("申请已进入处理队列，核查进度将在右侧持续更新。");
  $("trace").innerHTML = "";
  sessionStorage.setItem("aftercare-run", job.id);
  return new Promise((resolve, reject) => {
    const stream = new EventSource(job.events_url);
    let failures = 0;
    stream.addEventListener("trace", (event) => {
      failures = 0;
      const value = JSON.parse(event.data);
      $("trace").insertAdjacentHTML("beforeend", traceEvent(value));
      $("trace").scrollTop = $("trace").scrollHeight;
    });
    stream.addEventListener("done", async () => {
      stream.close();
      try {
        await acceptRun(await api("/runs/" + encodeURIComponent(job.id)));
        resolve();
      } catch (error) {
        reject(error);
      }
    });
    stream.onerror = () => {
      failures++;
      if (failures >= 4) {
        stream.close();
        reject(new Error("进度连接暂时中断，任务可能仍在处理中。请刷新页面查看原任务，避免重复提交。"));
      }
    };
  });
}
function resetRun(preserveStrategy = false, focus = true) {
  if (state.busy || uploading) return;
  conversationRequest++;
  attachmentRequest++;
  state.current = null;
  attachmentRows = [];
  if (!preserveStrategy) $("strategy").value = state.config?.default_strategy || "multi";
  sessionStorage.removeItem("aftercare-run");
  $("message").value = "";
  renderEvidence();
  renderCurrent();
  renderOrders();
  renderHistory();
  $("conversation").scrollTop = 0;
  if (focus) $("message").focus();
}
function itemRequest(kind, order, item) {
  if (kind === "cancel") {
    if (!(state.config?.commerce_supported_actions || ["cancel"]).includes("cancel")) {
      toast("当前电商沙箱仅支持联动退货。请联系人工客服办理取消。");
      return null;
    }
    return `订单 ${order.id} 还没发货，我想取消订单。`;
  }
  if (kind === "policy") return `${item.name} 的七天无理由退货规则是什么？`;
  const quality = kind === "quality" || item.personalized;
  const reason = quality ? "收到时已经坏了" : kind === "exchange" ? "用起来有故障" : "买多了，有一件不想要";
  const request = kind === "exchange" ? "想换货，只换 1 件同款" : "想退货，只退 1 件";
  return `订单 ${order.id} 的 ${item.name}${reason}，${request}，其他商品保留。`;
}
function fillRequest(order, message) {
  resetRun(true, false);
  state.selected = order;
  renderOrders();
  $("message").value = message;
  $("message").focus();
}
function exampleRequest(kind) {
  if (kind === "policy") {
    fillRequest(null, policyQuestion);
    void submit();
    return;
  }
  const selected = state.orders.find((order) => order.id === state.selected);
  const candidates = [selected, ...state.orders.filter((order) => order !== selected)].filter(Boolean);
  for (const order of candidates) {
    if (kind === "cancel") {
      if (order.status !== "pending") continue;
      const message = itemRequest(kind, order);
      if (message) fillRequest(order.id, message);
      return;
    }
    if (!available(order)) continue;
    const items = order.items.filter(
      (item) =>
        item.quantity > item.serviced &&
        (kind === "quality"
          ? item.personalized
          : !item.personalized &&
            !item.hygiene_opened &&
            order.delivered_days != null &&
            order.delivered_days <= 7),
    );
    if (!items.length) continue;
    const item = items.find((i) => i.name.includes("数据线")) || items[0];
    fillRequest(order.id, itemRequest(kind, order, item));
    return;
  }
  toast("当前没有符合条件的订单。");
}
$("order-origin").onchange = renderOrders;
$("order-search").oninput = renderOrders;
$("order-status").onclick = (event) => {
  const button = event.target.closest("[data-order-status]");
  if (!button) return;
  for (const filter of $("order-status").querySelectorAll("button"))
    filter.setAttribute("aria-pressed", filter === button);
  renderOrders();
};
document.addEventListener("click", async (event) => {
  const nav = event.target.closest("[data-page]");
  if (nav) {
    await setPage(nav.dataset.page);
    return;
  }
  if (state.busy || uploading) return;
  const order = event.target.closest("[data-order-row]");
  const itemAction = event.target.closest("[data-item-action]");
  const example = event.target.closest("[data-example]");
  const history = event.target.closest("[data-run]");
  if (event.target.closest("#clear-context")) {
    const draft = $("message").value;
    fillRequest(null, draft);
  } else if (itemAction) {
    const selected = state.orders.find((row) => row.id === state.selected);
    const item = selected?.items.find((row) => row.id === itemAction.dataset.item);
    if (item) {
      const kind = itemAction.dataset.itemAction;
      const message = itemRequest(kind, selected, item);
      if (message) fillRequest(kind === "policy" ? null : selected.id, message);
    }
  } else if (order && !event.target.closest(".record-check")) {
    if (state.current && state.selected !== order.dataset.orderRow) resetRun(true, false);
    state.selected = order.dataset.orderRow;
    renderOrders();
    if (event.detail === 0)
      $("orders").querySelector(".selected .order-card")?.focus({ preventScroll: true });
  } else if (example) {
    exampleRequest(example.dataset.example);
  } else if (history) {
    const request = ++conversationRequest;
    try {
      const run = await api("/runs/" + encodeURIComponent(history.dataset.run));
      if (request !== conversationRequest || state.busy) return;
      $("message").value = "";
      if (state.page !== "workspace") await setPage("workspace");
      await acceptRun(run);
    } catch (error) {
      toast(error.message);
    }
  }
});
function renderReceipts() {
  const receipts = new Map(state.receipts.map((receipt) => [receipt.run_id, receipt]));
  const rows = state.runTrash ? state.deletedRuns : state.runs;
  $("receipts-content").innerHTML =
    rows
      .map((run) => {
        const receipt = receipts.get(run.id);
        const amount = receipt?.amount_cents ?? run.estimated_amount_cents;
        const moneyLabel = amount == null ? "待核算" : money(amount, receipt?.currency || run.currency);
        const runLabel =
          run.review_status === "rejected"
            ? "已拒绝"
            : run.status === "awaiting_approval" && run.customer_confirmed
              ? "待客服复核"
              : names[run.status] || run.status;
        return `<article class="panel record-card">
      <div class="record-head"><strong>${esc(run.order_id || "规则咨询")}</strong><div>${risk(run.risk_level)} ${status(run.status, runLabel)}</div></div>
      <h2>${esc(run.item_name || actionNames[run.action] || "售后申请")}</h2>
      <p>${esc(run.message)}</p>
      <dl class="plan-details"><div><dt>售后动作</dt><dd>${esc(actionNames[run.action] || "待确认")}</dd></div>
        <div><dt>${receipt || run.receipt_id ? "实退金额（回执）" : "预估金额"}</dt><dd>${run.action === "inquire" ? "无需退款" : moneyLabel}</dd></div></dl>
      ${run.latest_staff_reply ? `<p>${badge("客服已回复", "blue")} ${esc(B.date(run.latest_staff_reply.created_at))}</p>` : ""}
      <footer><small>更新于 ${esc(B.date(run.updated_at))}</small>
        ${state.runBulk || state.runTrash ? `<label class="check-label" title="${esc(run.delete_block_reason)}"><input type="checkbox" data-select-run="${esc(run.id)}">选择记录</label>` : ""}
        ${state.runTrash ? "" : `<button class="secondary-button" data-run="${esc(run.id)}">进入会话 <span aria-hidden="true">↗</span></button>`}
      </footer></article>`;
      })
      .join("") || '<div class="panel empty-content">此列表暂无售后记录。</div>';
  syncListControls("runs", rows);
}
function syncListControls(kind, rows) {
  const isOrder = kind === "orders";
  const trash = isOrder ? state.orderTrash : state.runTrash;
  const selection = isOrder ? state.orderSelection : state.runSelection;
  const eligible = new Set(rows.filter((r) => r.can_delete).map((r) => r.id));
  for (const id of selection) if (!eligible.has(id)) selection.delete(id);
  document.querySelectorAll(`[data-select-${isOrder ? "order" : "run"}]`).forEach((input) => {
    input.checked = selection.has(isOrder ? input.dataset.selectOrder : input.dataset.selectRun);
    input.disabled =
      state.listBusy || !eligible.has(isOrder ? input.dataset.selectOrder : input.dataset.selectRun);
  });
  const all = $(kind + "-select-all");
  all.checked = eligible.size > 0 && selection.size === eligible.size;
  all.indeterminate = selection.size > 0 && selection.size < eligible.size;
  all.disabled = state.listBusy || !eligible.size;
  all.parentElement.lastChild.textContent = trash ? " 全选可恢复项" : " 全选可删除项";
  const button = $(kind + "-delete");
  button.textContent = (trash ? "恢复所选" : "删除所选") + (selection.size ? ` (${selection.size})` : "");
  const bulk = isOrder ? state.orderBulk : state.runBulk;
  $(kind + "-bulk").hidden = !(trash || bulk);
  $(kind + "-mode").hidden = trash;
  $(kind + "-mode").textContent = bulk ? "退出批量管理" : "批量删除";
  button.disabled = state.listBusy || state.busy || !selection.size;
  $(kind + "-trash").textContent = trash ? "返回列表" : "回收站";
  $(kind + "-trash").disabled = state.listBusy;
  $(kind + "-list-note").textContent = trash
    ? "回收站：恢复仅返回客户列表，不重置订单、退款或处理数量。"
    : isOrder
      ? "时间从近到远；无创建时间时使用已标注的签收时间，时间未知的排在最后。删除不取消订单。"
      : "处理中或客服复核中的申请不可删除。删除不撤销售后，不清除审核和退款凭据。";
}

function renderLists() {
  renderOrders();
  renderReceipts();
}
document.addEventListener("change", (e) => {
  const input = e.target;
  const isOrder = input.hasAttribute("data-select-order");
  if (!isOrder && !input.hasAttribute("data-select-run")) return;
  const selection = isOrder ? state.orderSelection : state.runSelection;
  const id = isOrder ? input.dataset.selectOrder : input.dataset.selectRun;
  if (input.checked) selection.add(id);
  else selection.delete(id);
  renderLists();
});
for (const kind of ["orders", "runs"]) {
  const isOrder = kind === "orders";
  $(kind + "-mode").onclick = () => {
    const key = isOrder ? "orderBulk" : "runBulk";
    state[key] = !state[key];
    (isOrder ? state.orderSelection : state.runSelection).clear();
    renderLists();
  };
  $(kind + "-select-all").onchange = (e) => {
    const selection = isOrder ? state.orderSelection : state.runSelection;
    selection.clear();
    document
      .querySelectorAll(`[data-select-${isOrder ? "order" : "run"}]:not(:disabled)`)
      .forEach((input) => {
        if (e.target.checked) selection.add(isOrder ? input.dataset.selectOrder : input.dataset.selectRun);
      });
    renderLists();
  };
  $(kind + "-trash").onclick = async () => {
    if (state.listBusy) return;
    if (isOrder) {
      state.orderTrash = !state.orderTrash;
      state.orderSelection.clear();
    } else {
      state.runTrash = !state.runTrash;
      state.runSelection.clear();
    }
    try {
      await refreshData();
      renderLists();
    } catch (err) {
      toast(err.message);
    }
  };
  $(kind + "-delete").onclick = async () => {
    if (state.listBusy || state.busy) return;
    const selection = isOrder ? state.orderSelection : state.runSelection;
    const ids = [...selection];
    if (!ids.length) return;
    if (ids.length > 100) return toast("每次最多操作100条记录，请减少选择。");
    const action = (isOrder ? state.orderTrash : state.runTrash) ? "restore" : "delete";
    state.listBusy = true;
    renderLists();
    try {
      const result = await api(`/${kind}/visibility`, {
        method: "POST",
        body: JSON.stringify({ ids, action }),
      });
      if (!isOrder && action === "delete" && ids.includes(state.current?.id)) resetRun(true);
      selection.clear();
      await refreshData();
      toast(`已${action === "delete" ? "移入回收站" : "恢复"} ${result.changed} 条记录`);
    } catch (err) {
      toast(err.message);
      try {
        await refreshData();
      } catch {
        /* Keep the original mutation error visible. */
      }
    } finally {
      state.listBusy = false;
      renderLists();
    }
  };
}
async function renderPolicies() {
  const request = ++policyRequest;
  const category = $("policy-categories").querySelector('[aria-pressed="true"]').dataset.category;
  const params = new URLSearchParams({ q: $("policy-search").value.trim(), category });
  const data = await api("/policies?" + params);
  if (request !== policyRequest) return;
  $("policies-content").innerHTML =
    data.items
      .map((p) => {
        const urls = (p.source_urls || []).map(B.safeURL).filter(Boolean);
        return `<article class="panel policy-card"><div class="record-head">${badge(p.category_label, p.category === "law_reference" ? "slate" : "blue")}<small>${esc(p.id)}</small></div>
      <h2>${esc(p.title)}</h2><p>${esc(p.text)}</p>
      <footer><small>${esc(p.source_label)}</small>
        <span class="policy-source-links">${urls.map((url, index) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${index ? "其他依据" : "官方原文"} ↗</a>`).join("")}</span>
      </footer></article>`;
      })
      .join("") || '<div class="panel empty-content">没有找到匹配的规则。</div>';
}
$("policy-search").oninput = () => {
  policyRequest++;
  clearTimeout(policyTimer);
  policyTimer = setTimeout(() => renderPolicies().catch((e) => toast(e.message)), 180);
};
$("policy-categories").onclick = (event) => {
  const button = event.target.closest("[data-category]");
  if (!button) return;
  clearTimeout(policyTimer);
  for (const filter of $("policy-categories").querySelectorAll("button"))
    filter.setAttribute("aria-pressed", filter === button);
  renderPolicies().catch((e) => toast(e.message));
};
async function setPage(page) {
  state.page = page;
  for (const panel of document.querySelectorAll(".page")) panel.hidden = panel.id !== page + "-page";
  for (const button of document.querySelectorAll("[data-page]")) {
    const active = button.dataset.page === page;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  try {
    if (page === "receipts") await refreshData();
    if (page === "policies") await renderPolicies();
  } catch (e) {
    toast(e.message);
  }
}
$("composer").addEventListener("submit", submit);
$("message").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    submit();
  }
});
$("new-run").addEventListener("click", () => resetRun());
$("simulate-timeout").addEventListener("change", renderTimeoutBanner);
async function manualRefresh() {
  try {
    await refreshCurrent({ refreshLists: true });
  } catch (e) {
    toast(e.message);
  }
}
$("refresh").addEventListener("click", manualRefresh);
$("refresh-run").addEventListener("click", manualRefresh);
let refreshingCurrent = false;
let lastConversationSync = -Infinity;
let conversationSyncTimer;
async function refreshCurrent({ refreshLists = false } = {}) {
  if (state.busy || refreshingCurrent) return;
  refreshingCurrent = true;
  const previous = state.current;
  const request = conversationRequest;
  try {
    if (!previous) {
      if (refreshLists) await refreshData();
      return;
    }
    const current = await api("/runs/" + encodeURIComponent(previous.id));
    if (state.current !== previous || state.busy || request !== conversationRequest) return;
    if (JSON.stringify(current) !== JSON.stringify(previous)) {
      await acceptRun(current);
      if (current.revision > previous.revision && current.status === "awaiting_approval")
        toast(`客服已将原申请更新为 v${current.revision}，请核对后重新确认。`);
    } else if (refreshLists) {
      await refreshData();
    }
  } finally {
    refreshingCurrent = false;
  }
}
function syncConversation() {
  if (document.hidden || state.busy || refreshingCurrent || !state.current ||
      terminalStatuses.includes(state.current.status)) return;
  clearTimeout(conversationSyncTimer);
  const wait = 1500 - (performance.now() - lastConversationSync);
  if (wait > 0) {
    conversationSyncTimer = setTimeout(syncConversation, wait);
    return;
  }
  lastConversationSync = performance.now();
  refreshCurrent().catch(() => {});
}
setInterval(() => {
  if (
    !document.hidden &&
    state.current &&
    (["pending", "claimed"].includes(state.current.review?.status) || state.current.status === "running")
  )
    syncConversation();
}, 4000);
window.addEventListener("focus", syncConversation);
document.addEventListener("visibilitychange", syncConversation);

async function init() {
  $("assistant-icon").innerHTML = icon("spark");
  renderCurrent();
  try {
    const session = await api("/auth/session?workspace=" + encodeURIComponent(workspace));
    if (
      (!session.authenticated && session.auth_required) ||
      (session.authenticated && session.user.role !== "customer")
    ) {
      location.replace("/operations?workspace=" + encodeURIComponent(workspace));
      return;
    }
    state.config = await api("/config");
    if (session.authenticated) {
      state.user = session.user;
      $("profile-name").textContent = state.user.username;
      $("profile-avatar").textContent = Array.from(state.user.username)[0]?.toUpperCase() || "客";
      $("logout-customer").hidden = !session.authenticated;
      $("logout-customer").onclick = async () => {
        try {
          await api("/auth/logout", { method: "POST" });
          sessionStorage.removeItem("aftercare-run");
          location.replace("/operations?workspace=" + encodeURIComponent(workspace));
        } catch (error) {
          toast(error.message);
        }
      };
    }
    $("mode-label").textContent = state.config.mode === "demo" ? "规则演示" : "实时模型";
    $("strategy").value = state.config.default_strategy || "multi";
    await refreshData();
    const previous = sessionStorage.getItem("aftercare-run");
    if (previous && state.runs.some((run) => run.id === previous)) {
      const run = await api("/runs/" + encodeURIComponent(previous));
      await acceptRun(run);
    } else {
      if (previous) sessionStorage.removeItem("aftercare-run");
      renderCurrent();
    }
  } catch (error) {
    $("mode-label").textContent = "连接异常";
    toast("服务连接失败：" + error.message);
  }
}
init();
