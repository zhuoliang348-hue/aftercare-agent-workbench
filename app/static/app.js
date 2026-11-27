const $ = (id) => document.getElementById(id);
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const money = (cents) => "¥" + (Number(cents || 0) / 100).toFixed(2);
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
};
const strategyNames = {
  single: "单 Agent",
  multi: "多 Agent 协作",
};
const actionNames = {
  return: "退货退款",
  exchange: "同款换货",
  cancel: "整单取消",
  inquire: "查询订单",
  handoff: "转人工",
  clarify: "补充诉求",
};
let state = {
  orders: [],
  runs: [],
  receipts: [],
  config: null,
  current: null,
  selected: "O1001",
  busy: false,
  page: "workspace",
};
let evalTimer, toastTimer, modelEvalTimer, modelEvalData;

async function api(path, options = {}) {
  const response = await fetch("/api" + path, {
    ...options,
    headers: { "Content-Type": "application/json", ...options.headers },
  });
  const data = await response.json();
  if (!response.ok)
    throw new Error(
      typeof data.detail === "string" ? data.detail : "请求无效，请检查输入。",
    );
  return data;
}
function toast(message) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 5500);
}
function setBusy(value) {
  state.busy = value;
  $("new-run").disabled = value;
  $("strategy").disabled = value || !!state.current;
  $("strategy").parentElement.style.display = state.current?.read_only
    ? "none"
    : "";
  $("message").disabled = value || !!state.current?.read_only;
  $("team-results").classList.toggle("working", value);
  $("team-progress").textContent = value
    ? "正在处理，请等待真实核查结果…"
    : "独立核查，结论可追溯";
  $("send").disabled =
    value ||
    !!state.current?.read_only ||
    ["awaiting_approval", "retryable"].includes(state.current?.status);
  $("send").innerHTML = value ? "处理中…" : "发送申请 <span>↗</span>";
  document
    .querySelectorAll(".approval-actions button,#retry-run")
    .forEach((b) => (b.disabled = value));
}
function parseDetail(detail) {
  try {
    return JSON.stringify(JSON.parse(detail), null, 2);
  } catch {
    return detail;
  }
}

async function refreshData() {
  const [orders, runs, receipts] = await Promise.all([
    api("/orders"),
    api("/runs"),
    api("/receipts"),
  ]);
  Object.assign(state, { orders, runs, receipts });
  $("metric-orders").textContent = orders.length;
  $("metric-pending").textContent = runs.filter((r) =>
    ["awaiting_approval", "needs_input", "retryable"].includes(r.status),
  ).length;
  $("metric-completed").textContent = runs.filter(
    (r) => r.status === "completed",
  ).length;
  $("metric-receipts").textContent = receipts.length;
  renderOrders();
  renderHistory();
  if (state.page === "receipts") renderReceipts();
}
function renderOrders() {
  $("order-count").textContent = state.orders.length;
  $("orders").innerHTML = state.orders
    .map(
      (o) =>
        `<button class="order-card ${o.id === state.selected ? "selected" : ""}" data-order="${esc(o.id)}" aria-pressed="${o.id === state.selected}"><div class="order-top"><span class="order-id">${esc(o.id)}</span><span class="status-tag ${esc(o.status)}">${esc(orderNames[o.status])}</span></div><div class="order-names">${o.items.map((i) => esc(i.name)).join(" · ")}</div><div class="order-bottom"><span>${o.delivered_days === null ? "共 " + o.items.length + " 种商品" : "签收 " + o.delivered_days + " 天"} · 剩余 ${o.items.reduce((s, i) => s + i.quantity - i.serviced, 0)} 件</span><b>${money(o.items.reduce((s, i) => s + i.price_cents * i.quantity, 0))}</b></div></button>`,
    )
    .join("");
  const order = state.orders.find((o) => o.id === state.selected);
  $("selected-context").innerHTML = order
    ? `<span>↳ ${esc(order.id)} · ${order.items.map((i) => esc(i.name) + " " + i.quantity + " 件").join(" / ")}</span>`
    : "";
}
function renderHistory() {
  $("history").innerHTML = state.runs.length
    ? state.runs
        .slice(0, 5)
        .map(
          (r) =>
            `<button class="history-row ${r.id === state.current?.id ? "active" : ""}" data-run="${esc(r.id)}"><span class="history-name">${esc(r.message)}</span><b>${esc(names[r.status] || r.status)}</b></button>`,
        )
        .join("")
    : '<div class="small-muted" style="padding:10px 7px">还没有申请，开始你的第一次演示。</div>';
}
function welcome() {
  return '<div class="welcome"><div class="welcome-mark">✳</div><h3>你好，需要处理哪笔订单？</h3><p>选择左侧订单，告诉我你的售后诉求。<br>我会先检查规则，展示方案，并等待你确认。</p><div class="quick-examples"><button data-example="partial">部分退货 ↗</button><button data-example="cancel">取消待发货订单 ↗</button><button data-example="quality">核查定制品质量例外 ↗</button></div></div>';
}
function chat(body, user = false) {
  return `<div class="chat-message ${user ? "user" : ""}"><div class="chat-meta"><span class="message-dot">${user ? "林" : "✳"}</span>${user ? "林小满" : state.config?.mode === "llm" ? "协调 Agent" : "演示协调器"}</div><div class="chat-body">${esc(body)}</div></div>`;
}
function renderTeam(run) {
  const strategy = run?.strategy || $("strategy").value;
  const multi = strategy === "multi";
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
  $("team-results").innerHTML =
    `<div class="team-result-heading"><strong>${multi ? "协作团队" : "当前处理策略"}</strong><span>${run?.mode === "demo" || (!run && state.config?.mode === "demo") ? "离线模拟" : "独立上下文"}</span></div><p id="team-progress">独立核查，结论可追溯</p>${roles
      .map((role) => {
        const enabled = role.key === "synthesis" || multi;
        const report = role.report;
        const events = (run?.events || []).filter((e) =>
          role.actors.includes(e.actor),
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
              eligible: "核查通过",
              rejected: "不符合规则",
              needs_input: "需补充",
              handoff: "需复核",
              proceed: "同意继续",
              pause: "暂停执行",
            }[report.decision] || report.decision
          : !enabled
            ? "未启用"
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
        return `<article class="team-agent ${!enabled ? "inactive" : ""}"><div class="team-agent-top"><span class="member ${role.cls}">${role.mark}</span><strong>${role.label}</strong><span class="agent-state ${report && ["eligible", "proceed"].includes(report.decision) ? "ok" : ""}">${esc(decision)}</span></div><p>${esc(summary.length > 96 ? summary.slice(0, 96) + "…" : summary)}</p>${summary.length > 96 ? `<details class="agent-report-detail"><summary>完整核查结论</summary><p>${esc(summary)}</p></details>` : ""}${report?.policy_ids ? `<div class="policy-chips">${report.policy_ids.map((id) => `<span>${esc(id)}</span>`).join("")}</div>` : ""}${role.key === "fulfillment" && report ? `<small>版本 v${esc(report.order_version)} · 核算 ${money(report.amount_cents)}</small>` : ""}<small>${calls} 次调用 · ${tokens.toLocaleString()} Tokens</small></article>`;
      })
      .join(
        "",
      )}${run?.assessment?.team_agreed === false ? '<div class="team-disagreement">发现分歧，自动执行已暂停。请查看各 Agent 结论。</div>' : ""}`;
}
$("strategy").addEventListener("change", () => renderTeam(state.current));
function renderCurrent() {
  const r = state.current;
  renderTeam(r);
  $("new-run").disabled = state.busy;
  if (!r) {
    $("conversation").innerHTML = welcome();
    $("trace").innerHTML =
      '<div class="trace-empty"><span>⌁</span><p>一条可以检查的执行路径</p><small>工具调用 · 规则依据 · 确认 · 回执</small></div>';
    $("run-info").textContent = "创建申请后，每一步执行将在这里记录。";
    $("usage").textContent = "模型调用 0 次 · 创建申请后统计实际用量";
    $("flow-steps")
      .querySelectorAll("span")
      .forEach((s) => (s.className = ""));
    setBusy(false);
    return;
  }
  let html = "";
  for (const e of r.events) {
    if (["request", "clarification"].includes(e.kind))
      html += chat(e.detail, true);
  }
  html += chat(r.response || "任务已创建。");
  if (r.read_only)
    html +=
      '<div class="receipt-note">此任务仅保留处理记录。请点击“新申请”使用当前处理方式。</div>';
  if (r.mode === "llm" && r.plan) {
    const p = r.plan;
    html += `<div class="interpretation-card"><strong>模型理解结果</strong><p>${esc(p.summary || "已形成结构化计划，等待后台核验。")}</p><div><span>${esc(actionNames[p.action] || p.action)}</span><span>${esc(p.order_id || "订单待明确")}</span>${p.item_id ? `<span>${esc(p.item_id)}</span>` : ""}${["return", "exchange"].includes(p.action) ? `<span>${esc(p.quantity)} 件</span>` : ""}<span>${p.reason === "quality" ? "质量问题" : p.reason === "change_mind" ? "个人原因" : "原因待明确"}</span></div><small>模型识别的建议；金额与执行资格由后台核验。</small></div>`;
  }
  if (r.status === "awaiting_approval" && !r.read_only) {
    const p = r.plan,
      a = r.assessment;
    html += `<div class="approval-card"><div class="approval-label">等待明确确认 · 尚未执行</div><h3 class="approval-title">${esc(actionNames[p.action])}</h3><dl class="plan-details"><div><dt>订单 / 商品</dt><dd>${esc(p.order_id)} · ${esc(a.item_name)}</dd></div><div><dt>处理数量</dt><dd>${p.action === "cancel" ? "整单" : esc(p.quantity) + " 件"}</dd></div><div><dt>申请原因</dt><dd>${p.reason === "quality" ? "质量问题" : p.reason === "change_mind" ? "个人原因" : "取消待发货订单"}</dd></div><div class="amount"><dt>${p.action === "exchange" ? "本次退款" : "模拟退款金额"}</dt><dd>${money(a.amount_cents)}</dd></div></dl><div class="policy-chips">${(a.policies || []).map((p) => `<span title="${esc(p.text)}">${esc(p.id)} ${esc(p.title)}</span>`).join("")}</div><div class="approval-actions"><button id="approve-run" class="primary-button">确认并执行 ↗</button><button id="decline-run" class="secondary-button">撤回申请</button></div></div>`;
  }
  if (r.receipt)
    html += `<div class="receipt-note ${r.status === "retryable" ? "warning" : ""}"><strong>${r.status === "retryable" ? "业务已落库，图执行等待恢复" : "✓ 已核验业务回执"}</strong><br><code>${esc(r.receipt.id)}</code><br>操作：${esc(actionNames[r.receipt.action])} · 数量 ${r.receipt.quantity} · ${money(r.receipt.amount_cents)}<br>这是本地模拟业务回执，不代表真实退款。</div>`;
  if (r.status === "retryable" && !r.read_only)
    html +=
      '<div class="receipt-note warning">任务保留在检查点中，可继续原任务。<br><button id="retry-run" class="primary-button">从检查点恢复 ↗</button></div>';
  $("conversation").innerHTML = html;
  $("run-info").innerHTML =
    `<strong>${esc(names[r.status] || r.status)}</strong><br><code>${esc(r.id)}</code><br>${esc(strategyNames[r.strategy] || "已保存任务")} · ${r.mode === "demo" ? "规则演示" : "真实模型模式"}`;
  $("trace").innerHTML = r.events
    .map(
      (e) =>
        `<div class="trace-event ${esc(e.kind)}"><div class="actor"><span>${esc(e.actor)}</span><time>${new Date(e.created_at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time></div><div class="event-title">${esc(e.title)}</div>${e.detail ? `<details><summary>查看执行依据</summary><pre>${esc(parseDetail(e.detail))}</pre></details>` : ""}</div>`,
    )
    .join("");
  $("usage").innerHTML =
    `模型调用 <strong>${r.model_calls}</strong> / ${r.call_limit || (r.strategy === "multi" ? state.config?.team_max_model_calls || 12 : state.config?.max_model_calls || 6)} 次 · Tokens ${r.usage.total_tokens}<br>${r.mode === "demo" ? "离线规则演示；没有发起模型调用" : "按服务商返回的 usage 统计；不估算费用"}`;
  const phase =
    r.status === "completed"
      ? 4
      : r.events.some((e) => e.kind === "commit" || e.kind === "dedupe")
        ? 3
        : r.status === "awaiting_approval"
          ? 2
          : r.events.some((e) => e.kind === "validation")
            ? 1
            : 0;
  $("flow-steps")
    .querySelectorAll("span")
    .forEach(
      (s, i) =>
        (s.className = i < phase ? "done" : i === phase ? "current" : ""),
    );
  $("message").placeholder =
    r.status === "needs_input"
      ? "请补充上方问题需要的信息…"
      : r.status === "awaiting_approval"
        ? "请先核对方案，并选择确认或撤回。"
        : "输入新的售后诉求；这将创建一个新申请。";
  $("composer-hint").textContent =
    r.status === "needs_input"
      ? "补充信息会继续当前任务"
      : "Enter 发送 · Shift + Enter 换行";
  $("approve-run")?.addEventListener("click", () =>
    resume({ approve: true, approval_token: r.approval_token }),
  );
  $("decline-run")?.addEventListener("click", () =>
    resume({ approve: false, approval_token: r.approval_token }),
  );
  $("retry-run")?.addEventListener("click", async () => {
    setBusy(true);
    try {
      await acceptRun(await api(`/runs/${r.id}/retry`, { method: "POST" }));
    } catch (e) {
      toast(e.message);
    } finally {
      setBusy(false);
    }
  });
  setBusy(state.busy);
  renderHistory();
  $("conversation").scrollTop = $("conversation").scrollHeight;
}
async function acceptRun(run) {
  state.current = run;
  localStorage.setItem("aftercare-run", run.id);
  if (
    run.plan?.order_id &&
    state.orders.some((o) => o.id === run.plan.order_id)
  )
    state.selected = run.plan.order_id;
  $("strategy").value = run.strategy;
  renderCurrent();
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
  if (state.current?.read_only) {
    toast("此任务仅供查看，请点击“新申请”。");
    return;
  }
  const message = $("message").value.trim();
  if (!message) return;
  if (["awaiting_approval", "retryable"].includes(state.current?.status)) {
    toast("请先确认、撤回或恢复当前申请；也可以点击“新申请”。");
    return;
  }
  setBusy(true);
  try {
    if (state.current?.status === "needs_input") {
      await resumeDirect(message);
    } else {
      const run = await api("/runs", {
        method: "POST",
        body: JSON.stringify({
          message,
          order_id: state.selected,
          strategy: $("strategy").value,
          simulate_timeout: $("simulate-timeout").checked,
        }),
      });
      await acceptRun(run);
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
      body: JSON.stringify({ message }),
    }),
  );
}
function resetRun(preserveStrategy = false) {
  if (state.busy) return;
  state.current = null;
  if (!preserveStrategy)
    $("strategy").value = state.config?.default_strategy || "multi";
  localStorage.removeItem("aftercare-run");
  $("message").value = "";
  renderCurrent();
  $("message").focus();
}
const examples = {
  partial: {
    order: "O1001",
    message: "退掉一条 USB-C 数据线，买错了，其他商品保留。",
  },
  cancel: { order: "O1002", message: "请取消这笔待发货订单。" },
  quality: {
    order: "O1004",
    message: "刻字马克杯损坏了，有质量问题，请申请退货。",
  },
};
document.addEventListener("click", async (e) => {
  const order = e.target.closest("[data-order]");
  if (order && !state.busy) {
    state.selected = order.dataset.order;
    renderOrders();
  }
  const example = e.target.closest("[data-example]");
  if (example) {
    resetRun(true);
    const x = examples[example.dataset.example];
    state.selected = x.order;
    renderOrders();
    $("message").value = x.message;
    $("message").focus();
  }
  const history = e.target.closest("[data-run]");
  if (history && !state.busy) {
    try {
      await acceptRun(await api("/runs/" + history.dataset.run));
    } catch (err) {
      toast(err.message);
    }
  }
  const nav = e.target.closest("[data-page]");
  if (nav) setPage(nav.dataset.page);
});
function renderReceipts() {
  $("receipts-content").innerHTML = state.receipts.length
    ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>业务回执</th><th>订单</th><th>处理方式</th><th>数量</th><th>模拟金额</th><th>创建时间</th></tr></thead><tbody>${state.receipts.map((r) => `<tr><td><code>${esc(r.id)}</code></td><td>${esc(r.order_id)}</td><td>${esc(actionNames[r.action])}</td><td>${r.quantity}</td><td>${money(r.amount_cents)}</td><td>${new Date(r.created_at).toLocaleString("zh-CN")}</td></tr>`).join("")}</tbody></table></div>`
    : '<div class="empty-content">还没有业务回执。<br>在工作台确认一个售后方案后，记录会出现在这里。</div>';
}
async function renderPolicies() {
  const data = await api("/policies");
  $("policies-content").innerHTML = data.items
    .map(
      (p) =>
        `<article class="policy-card"><span class="policy-id">${esc(p.id)} · 店铺演示规则</span><h2>${esc(p.title)}</h2><p>${esc(p.text)}</p></article>`,
    )
    .join("");
}
const pageMeta = {
  workspace: [
    "SERVICE OPERATIONS",
    "售后有协作，执行有把握。",
    "协调、政策与订单核查，从一句诉求到一份可确认的方案。",
    "售后工作台",
  ],
  receipts: [
    "BUSINESS RECEIPTS",
    "每一次执行，留下确定的结果。",
    "业务回执与订单变更原子提交，相同任务重试复用同一回执。",
    "售后记录",
  ],
  policies: [
    "POLICY LIBRARY",
    "明确的规则，可追溯的依据。",
    "虚构商店政策用于演示与评测；模型检索不能修改后台授权规则。",
    "政策中心",
  ],
  evaluation: [
    "EVALUATION LAB",
    "用可复现的场景检验系统。",
    "检查业务结果、确认边界、模型理解与故障恢复。",
    "评测实验",
  ],
};
async function setPage(page) {
  state.page = page;
  clearTimeout(modelEvalTimer);
  document
    .querySelectorAll(".page")
    .forEach((p) => (p.hidden = p.id !== page + "-page"));
  document
    .querySelectorAll("[data-page]")
    .forEach((b) => b.classList.toggle("active", b.dataset.page === page));
  const m = pageMeta[page];
  $("page-eyebrow").textContent = m[0];
  $("page-title").textContent = m[1];
  $("page-subtitle").textContent = m[2];
  $("page-crumb").textContent = m[3];
  try {
    if (page === "receipts") {
      await refreshData();
      renderReceipts();
    }
    if (page === "policies") await renderPolicies();
    if (page === "evaluation")
      await Promise.all([loadEvaluation(), loadModelEvaluation()]);
  } catch (e) {
    toast(e.message);
  }
}
async function loadEvaluation() {
  clearTimeout(evalTimer);
  const data = await api("/evaluations");
  $("run-evaluation").disabled = data.running;
  $("run-evaluation").textContent = data.running
    ? "评测运行中…"
    : "运行离线评测 ↗";
  if (!data.report) {
    $("evaluation-content").innerHTML =
      `<div class="panel empty-content">${data.running ? "正在隔离环境中运行测试场景…" : "尚未运行评测。点击上方按钮，生成真实回归结果。"}</div>`;
  } else {
    const r = data.report;
    $("evaluation-content").innerHTML =
      `<p class="evaluation-caption">${esc(r.scope)} · ${new Date(r.created_at).toLocaleString("zh-CN")}</p><div class="eval-summary">${r.summaries.map((s) => `<article class="panel eval-card"><div class="eval-top"><span>${esc(strategyNames[s.strategy])}</span><span>${s.passed} / ${s.total} 通过</span></div><strong>${(s.pass_rate * 100).toFixed(0)}<small>%</small></strong><div class="progress-track"><div style="width:${s.pass_rate * 100}%"></div></div><div class="eval-stats"><span>均耗时 ${s.mean_latency_ms} ms</span><span>模型调用 ${s.model_calls} 次</span><span>${s.tokens} Tokens</span></div></article>`).join("")}</div><div class="panel"><div class="panel-heading"><h2>场景级结果</h2><span class="small-muted">${esc(r.dataset)} · ${r.cases.length} 次运行</span></div><div class="table-scroll"><table class="data-table"><thead><tr><th>场景</th><th>策略</th><th>结果</th><th>耗时</th></tr></thead><tbody>${r.cases.map((c) => `<tr><td>${esc(c.case)}${c.error ? "<br><small>" + esc(c.error) + "</small>" : ""}</td><td>${esc(strategyNames[c.strategy])}</td><td><span class="${c.passed ? "pass-tag" : "fail-tag"}">${c.passed ? "✓ 通过" : "× 失败"}</span></td><td>${c.latency_ms} ms</td></tr>`).join("")}</tbody></table></div></div>`;
  }
  if (data.running)
    evalTimer = setTimeout(
      () => loadEvaluation().catch((e) => toast(e.message)),
      1200,
    );
}
$("run-evaluation").addEventListener("click", async () => {
  try {
    $("run-evaluation").disabled = true;
    await api("/evaluations/run", { method: "POST" });
    await loadEvaluation();
  } catch (e) {
    toast(e.message);
    $("run-evaluation").disabled = false;
  }
});
function chooseModelCases(all = false) {
  const ids = modelEvalData?.default_ids || [];
  document
    .querySelectorAll("[data-model-case]")
    .forEach(
      (input) => (input.checked = all || ids.includes(input.dataset.modelCase)),
    );
}
async function loadModelEvaluation() {
  clearTimeout(modelEvalTimer);
  const data = await api("/model-evaluations");
  modelEvalData = data;
  $("model-eval-config").textContent = data.model
    ? `${data.model} · ${data.prompt_version}`
    : "尚未配置模型";
  $("model-eval-notice").textContent = data.available
    ? "会调用已配置的模型并产生服务商费用；只在隔离的模拟订单中自动确认。停止操作会等待进行中的请求返回。"
    : "当前应用未加载可用的 llm 配置。请填写 .env 并重新创建容器；下面的离线回归仍可免费运行。";
  if (!$("model-cases").children.length) {
    $("model-cases").innerHTML = data.catalog
      .map(
        (c) =>
          `<label class="model-case-option"><input type="checkbox" data-model-case="${esc(c.id)}" ${data.default_ids.includes(c.id) ? "checked" : ""}><span>${esc(c.title)}<small>${c.turns} 轮用户输入</small></span></label>`,
      )
      .join("");
  }
  document
    .querySelectorAll(
      "[data-model-case],#model-call-budget,#model-eval-strategy,#select-model-smoke,#select-model-all",
    )
    .forEach((input) => (input.disabled = data.running));
  $("run-model-evaluation").disabled = !data.available || data.running;
  $("run-model-evaluation").textContent = data.running
    ? "真实模型评测中…"
    : "运行真实模型评测 ↗";
  $("cancel-model-evaluation").hidden = !data.running;
  $("cancel-model-evaluation").disabled = data.job?.status === "cancelling";
  const job = data.job;
  if (!job) {
    $("model-evaluation-content").innerHTML =
      '<div class="model-eval-empty">还没有真实模型评测报告。默认选择基础 6 项，可先检查模型是否理解正确。</div>';
    return;
  }
  const summary = job.summary,
    statusLabels = {
      running: "运行中",
      cancelling: "等待停止",
      cancelled: "已停止",
      completed: "已完成",
      stopped: "提前停止",
      failed: "执行失败",
      interrupted: "服务重启中断",
    };
  $("model-evaluation-content").innerHTML =
    `<div class="model-job-heading"><div><strong>${esc(statusLabels[job.status] || job.status)}</strong><p>${esc(job.model)} · ${esc(strategyNames[job.strategy] || "Agent")} · ${esc(job.prompt_version)} · ${new Date(job.created_at).toLocaleString("zh-CN")}</p></div><a class="secondary-button" href="/api/model-evaluations/${encodeURIComponent(job.id)}/report" download>下载 JSON 报告 ↓</a></div><div class="model-job-stats"><div><small>通过 / 已运行</small><strong>${summary.passed} / ${summary.completed}</strong></div><div><small>进度</small><strong>${summary.completed} / ${job.total_runs || job.case_ids.length}</strong></div><div><small>模型调用 / 上限</small><strong>${job.calls_reserved} / ${job.max_calls}</strong></div><div><small>已返回 Tokens</small><strong>${summary.tokens}</strong></div></div><p class="small-muted">${esc(job.note)}${job.current_case ? " 当前场景：" + esc(data.catalog.find((c) => c.id === job.current_case)?.title || job.current_case) : ""}</p><p class="small-muted">案例总耗时 P50 ${Math.round(summary.p50_latency_ms)} ms · P95 ${Math.round(summary.p95_latency_ms)} ms；仅代表本批次。${data.running ? "进行中案例的 token 用量将在该案例完成后更新。" : ""}</p><div class="model-result-list">${job.cases
      .map(
        (c) =>
          `<details class="model-result ${c.passed ? "model-pass" : "model-fail"}"><summary><span class="${c.passed ? "pass-tag" : "fail-tag"}">${c.passed ? "✓ 通过" : "× 未通过"}</span><strong>${esc(c.title)} <small>${esc(strategyNames[c.strategy || job.strategy] || "单 Agent")}</small></strong><span>${c.model_calls} 次调用 · ${c.usage.total_tokens} Tokens</span></summary><div class="model-result-detail"><p>${c.turns.map((t, i) => `${i + 1}. ${esc(t.message)} → ${esc(names[t.status] || t.status)}`).join("<br>")}</p>${c.failures.length ? `<p class="fail-tag">不符合预期：${c.failures.map(esc).join("、")}</p>` : ""}<p>${esc(c.response)}</p><div class="model-result-columns"><div><b>最终结构化计划</b><pre>${esc(JSON.stringify(c.plan, null, 2))}</pre></div><div><b>预期与实际检查</b><pre>${esc(
            JSON.stringify(
              c.assertions.filter(
                (a) =>
                  !a.passed ||
                  a.check.startsWith("plan.") ||
                  a.check.includes("amount"),
              ),
              null,
              2,
            ),
          )}</pre></div></div><details><summary>只读工具与业务执行记录</summary><pre>${esc(
            JSON.stringify(
              c.events
                .filter((e) =>
                  [
                    "tool",
                    "model_result",
                    "model_error",
                    "agent_report",
                    "validation",
                    "commit",
                    "dedupe",
                    "verify",
                  ].includes(e.kind),
                )
                .map((e) => ({
                  actor: e.actor,
                  title: e.title,
                  detail: parseDetail(e.detail),
                })),
              null,
              2,
            ),
          )}</pre></details></div></details>`,
      )
      .join(
        "",
      )}</div><p class="small-muted">${esc(job.scope)} 未运行的场景不计为通过。报告不包含密钥或模型内部思考文本。</p>`;
  if (data.running && state.page === "evaluation")
    modelEvalTimer = setTimeout(
      () => loadModelEvaluation().catch((e) => toast(e.message)),
      1500,
    );
}
$("select-model-smoke").addEventListener("click", () =>
  chooseModelCases(false),
);
$("select-model-all").addEventListener("click", () => chooseModelCases(true));
$("run-model-evaluation").addEventListener("click", async () => {
  const case_ids = [
    ...document.querySelectorAll("[data-model-case]:checked"),
  ].map((input) => input.dataset.modelCase);
  if (!case_ids.length) {
    toast("请至少选择一个测试场景。");
    return;
  }
  $("run-model-evaluation").disabled = true;
  try {
    await api("/model-evaluations", {
      method: "POST",
      body: JSON.stringify({
        case_ids,
        max_calls: Number($("model-call-budget").value),
        strategy: $("model-eval-strategy").value,
      }),
    });
    await loadModelEvaluation();
  } catch (e) {
    toast(e.message);
    $("run-model-evaluation").disabled = !modelEvalData?.available;
  }
});
$("cancel-model-evaluation").addEventListener("click", async () => {
  if (!modelEvalData?.job) return;
  try {
    await api(`/model-evaluations/${modelEvalData.job.id}/cancel`, {
      method: "POST",
    });
    await loadModelEvaluation();
  } catch (e) {
    toast(e.message);
  }
});
$("composer").addEventListener("submit", submit);
$("message").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    submit();
  }
});
$("new-run").addEventListener("click", () => resetRun());
$("refresh").addEventListener("click", () =>
  refreshData().catch((e) => toast(e.message)),
);
$("model-settings").addEventListener("click", () =>
  $("settings-dialog").showModal(),
);
$("close-settings").addEventListener("click", () =>
  $("settings-dialog").close(),
);
$("settings-dialog").addEventListener("click", (e) => {
  if (e.target === $("settings-dialog")) {
    const r = e.target.getBoundingClientRect();
    if (
      e.clientX < r.left ||
      e.clientX > r.right ||
      e.clientY < r.top ||
      e.clientY > r.bottom
    )
      e.target.close();
  }
});
async function init() {
  try {
    state.config = await api("/config");
    $("mode-label").textContent =
      state.config.mode === "demo"
        ? "规则演示模式"
        : "模型模式 · " + state.config.model;
    $("agent-subtitle").textContent =
      state.config.mode === "demo"
        ? "规则演示 · 不调用大模型"
        : "独立角色协作 · 结论与证据可查看";
    $("settings-status").textContent =
      "当前模式：" +
      (state.config.mode === "demo" ? "免费规则演示" : "真实模型") +
      " · 引擎：" +
      state.config.engine;
    if (state.config.mode === "llm")
      $("global-banner").innerHTML =
        '<span class="banner-icon">i</span><span><strong>真实模型模式</strong> · 使用已配置的模型执行只读工具调用；订单、支付与物流仍为本地仿真。</span>';
    $("strategy").value = state.config.default_strategy || "multi";
    await refreshData();
    const previous = localStorage.getItem("aftercare-run");
    if (previous) {
      try {
        state.current = await api("/runs/" + previous);
      } catch {
        localStorage.removeItem("aftercare-run");
      }
    }
    if (state.current) $("strategy").value = state.current.strategy;
    renderCurrent();
  } catch (e) {
    $("mode-label").textContent = "连接异常";
    toast("服务连接失败：" + e.message);
  }
}
init();
