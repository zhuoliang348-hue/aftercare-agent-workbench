/* Shared, escaped presentation of authoritative settlement facts and plan versions. */
window.AftercareBusiness = (() => {
  const esc = (v) =>
    String(v ?? "").replace(
      /[&<>"']/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[c],
    );
  const money = (n, c) => (c === "GBP" ? "£" : "¥") + (Number(n || 0) / 100).toFixed(2);
  const paths = {
    spark: "M12 2l2.2 7.8L22 12l-7.8 2.2L12 22l-2.2-7.8L2 12l7.8-2.2L12 2zM19 3v4m-2-2h4",
    digital:
      "M4 7h16a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2zM6 10h.01m4 0h.01m4 0h.01m4 0h.01M7 14h10",
    accessory: "M7 3v5m-2-5h4v4H5zM7 8v7a4 4 0 0 0 8 0v-3m-2-4h4v4h-4zM15 5v3",
    custom: "M4 6h12v8a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5V6zm12 2h2a3 3 0 0 1 0 6h-2M8 10l3 4m0-4-3 4",
    home: "M8 4h8l4 9H4l4-9zm4 9v6m-5 1h10",
    hygiene: "M8 10h8a2 2 0 0 1 2 2v7H6v-7a2 2 0 0 1 2-2zm2 0V6h4v4m-2-4V4h5",
    general: "M3 8l9-5 9 5v9l-9 5-9-5V8zm0 0l9 5 9-5m-9 5v9M8 5l9 5",
    return: "M7 7h8a5 5 0 0 1 0 10h-3M7 3 3 7l4 4",
    cancel: "M6 6l12 12M18 6 6 18M4 3h16a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z",
    shield: "M12 22s7-3 7-10V5l-7-3-7 3v7c0 7 7 10 7 10zm-3-10 2 2 4-4",
    book: "M5 4h14v16H6a2 2 0 0 1 0-4h13M5 4v13m4-9h6m-6 4h6",
    clip: "M8 12l7-7a3 3 0 0 1 4 4l-9 9a4 4 0 0 1-6-6l8-8m4 4-8 8",
    send: "M22 2 9 15m13-13-7 20-6-7-7-6 20-7z",
    file: "M6 3h8l4 4v14H6V3zm8 0v5h4m-9 4h6m-6 4h6",
  };
  function icon(name) {
    const path = Object.hasOwn(paths, name) ? paths[name] : paths.general;
    return (
      '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' +
      path +
      '"/></svg>'
    );
  }
  const number = (value) => Number(value || 0).toLocaleString("zh-CN");
  const date = (value) =>
    value
      ? new Intl.DateTimeFormat("zh-CN", {
          month: "2-digit",
          day: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        })
          .format(new Date(value))
          .replace("/", "-")
      : "时间未知";
  function safeURL(value) {
    try {
      const url = new URL(value);
      return ["https:", "http:"].includes(url.protocol) ? url.href : "";
    } catch {
      return "";
    }
  }
  const badge = (label, tone = "muted") => '<span class="badge ' + esc(tone) + '">' + esc(label) + "</span>";
  const risk = (level) =>
    level === "high"
      ? badge("高风险", "danger")
      : level === "medium"
        ? badge("中风险", "warning")
        : level === "low"
          ? badge("低风险")
          : "";
  const status = (key, label) =>
    badge(
      label || key,
      {
        delivered: "success",
        completed: "success",
        approved: "success",
        rejected: "danger",
        stale: "danger",
        pending: "warning",
        needs_input: "warning",
        awaiting_approval: "warning",
        retryable: "warning",
        handoff: "warning",
        claimed: "blue",
        running: "blue",
        shipped: "blue",
        revised: "blue",
      }[key] || "muted",
    );
  const actions = {
    return: "退货退款",
    exchange: "同款换货",
    cancel: "整单取消",
    inquire: "咨询",
    handoff: "转人工",
    clarify: "补充诉求",
  };
  const strategies = {
    single: "单 Agent",
    multi: "多 Agent 协作",
    self_check: "单 Agent 自检",
    adaptive: "风险自适应",
  };
  function route(run) {
    const r = run?.route_decision;
    if (!r?.path) return "";
    const action = r.path === "handoff" ? "转人工" : strategies[r.path] || r.path;
    return (
      '<div class="route-card"><strong>' +
      esc(strategies[run.strategy] || run.strategy) +
      " → " +
      esc(action) +
      "</strong><p>" +
      esc((r.reasons || []).join("；")) +
      "</p></div>"
    );
  }
  function attachments(rows, workspace, { lightbox = false, compact = false } = {}) {
    return (
      '<div class="attachment-gallery' +
      (compact ? " evidence-compact" : "") +
      '">' +
      rows
        .map((a) => {
          const url =
            "/api/attachments/" + encodeURIComponent(a.id) + "?workspace=" + encodeURIComponent(workspace);
          const preview = url + "&amp;inline=1";
          const photo = ["image/png", "image/jpeg"].includes(a.media_type);
          const image = '<img src="' + preview + '" alt="' + esc(a.filename) + '">';
          const thumbnail = !photo
            ? icon("file")
            : lightbox
              ? '<button type="button" class="attachment-preview" data-preview="' +
                preview +
                '" aria-label="放大 ' +
                esc(a.filename) +
                '">' +
                image +
                "</button>"
              : '<a class="attachment-preview" href="' +
                preview +
                '" target="_blank" rel="noopener" aria-label="预览 ' +
                esc(a.filename) +
                '">' +
                image +
                "</a>";
          return (
            '<article class="attachment-tile">' +
            thumbnail +
            "<strong>" +
            esc(a.filename) +
            '</strong><a href="' +
            url +
            '" download>' +
            (photo ? "下载原图" : "下载文档") +
            "</a></article>"
          );
        })
        .join("") +
      "</div>"
    );
  }
  const policyChips = (items) =>
    items?.length
      ? '<div class="policy-chips">' +
        items
          .map((p) => '<span title="' + esc(p.text) + '">' + esc(p.id) + " " + esc(p.title) + "</span>")
          .join("") +
        "</div>"
      : "";
  function policyReferences(items) {
    if (!items?.length) return "";
    return (
      '<details class="business-details"><summary>查看政策依据</summary>' +
      items
        .map((p) => {
          const urls = (p.source_urls || []).map(safeURL).filter(Boolean);
          return (
            "<article><strong>" +
            esc(p.id) +
            " · " +
            esc(p.title) +
            "</strong><p>" +
            esc(p.text) +
            "</p>" +
            urls
              .map(
                (url, index) =>
                  '<a href="' +
                  esc(url) +
                  '" target="_blank" rel="noopener noreferrer">' +
                  (index === 0 ? "官方来源" : "其他依据") +
                  " ↗</a> ",
              )
              .join("") +
            "</article>"
          );
        })
        .join("") +
      "</details>"
    );
  }
  function message(body, { who, kind = "", createdAt, label } = {}) {
    return (
      '<article class="chat-message ' +
      esc(kind) +
      '"><div class="chat-meta">' +
      (label ? badge(label, kind === "staff" ? "slate" : "blue") : "<strong>" + esc(who) + "</strong>") +
      (createdAt ? '<time datetime="' + esc(createdAt) + '">' + esc(date(createdAt)) + "</time>" : "") +
      '</div><div class="chat-body">' +
      esc(body) +
      "</div></article>"
    );
  }
  function details(q, currency = "CNY") {
    if (!q) return "";
    const rows = [
      ["商品原价", q.gross_cents],
      ["分摊优惠券", q.coupon_cents],
      ["分摊满减", q.promotion_cents],
      ["分摊积分抵扣", q.points_discount_cents],
      ["商品实付可退现金", q.goods_cash_cents],
      ["本次原运费退款", q.shipping_refund_cents],
      ["本次现金合计", q.cash_refund_cents],
      ["历史已退款（源记录）", q.historical_refunded_cents],
      ["已退及申请占用", q.historical_refunded_cents === undefined ? q.already_refunded_cents : undefined],
      ["已批准申请占用额度", q.approved_request_reserved_cents],
      ["本次办理后现金可退余额", q.remaining_cash_after_cents],
    ].filter(([, v]) => v !== undefined);
    return `<details class="business-details"><summary>退款计算明细 · 程序核算</summary><dl class="plan-details">${rows.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${money(v, currency)}</dd></div>`).join("")}</dl><p>待返积分：<strong>${Number(q.points_to_return || 0)}</strong> · ${esc(q.points_status || "不涉及")}（不折算现金）</p>${q.gift_returns?.length ? `<p>一并申请退回赠品：${q.gift_returns.map((g) => `${esc(g.name)} × ${g.quantity}`).join("、")}。尚未寄回验收。</p>` : ""}<p>${esc(q.basis)}</p>${q.coupon_note ? `<p>返券：${esc(q.coupon_note)}</p>` : ""}${q.shipping_note ? `<p>${esc(q.shipping_note)}</p>` : ""}</details>`;
  }
  function versions(run) {
    let html = `<div class="version-banner"><strong>申请 ${esc(run.id)} · 当前方案 v${run.revision || 1}</strong>${(run.revision || 1) > 1 ? `<p>${run.status === "completed" ? "当前版本已执行，历史方案保留供查看。" : run.review?.customer_confirmed ? "当前版本客户已确认，等待客服复核。" : "客服已在原申请中修订；原确认已失效，请核对当前方案重新确认。"}</p>` : ""}</div>`;
    if (run.versions?.length && run.plan) {
      const old = run.versions[run.versions.length - 1].snapshot.plan || {};
      const fields = {
        action: "动作",
        item_id: "商品",
        quantity: "数量",
        reason: "原因",
      };
      const names = {
        change_mind: "个人原因",
        quality: "质量问题",
        unknown: "待明确",
        return: "退货",
        exchange: "换货",
        cancel: "取消",
      };
      const diffs = Object.entries(fields)
        .filter(([k]) => old[k] !== run.plan[k])
        .map(
          ([k, label]) =>
            `${label}：${esc(k === "item_id" ? run.versions.at(-1).snapshot.assessment?.item_name || "此前商品" : names[old[k]] || old[k] || "未明确")} → ${esc(k === "item_id" ? run.assessment?.item_name || "当前商品" : names[run.plan[k]] || run.plan[k] || "未明确")}`,
        );
      if (diffs.length) html += `<p class="version-banner">本次变更：${diffs.join("；")}</p>`;
    }
    if (run.versions?.length)
      html += `<details class="business-details"><summary>查看修订记录与历史方案（${run.versions.length}）</summary>${run.versions.map((v) => `<article><strong>v${v.revision} → v${v.revision + 1} · ${esc(v.actor)}</strong><p>修订依据：${esc(v.note || "未填写备注")}</p><p>此前诉求：${esc(v.snapshot.message)}</p><p>此前方案：${esc(v.snapshot.plan?.summary || v.snapshot.response)}</p><p>此前原因：${esc(v.snapshot.plan?.reason)} · 数量 ${esc(v.snapshot.plan?.quantity)} · 状态 ${esc(v.snapshot.status)}</p></article>`).join("")}</details>`;
    return html;
  }
  function order(order) {
    const s = order?.settlement;
    if (!s) return "";
    const used = s.prior_refunded_cents + (order.refund_totals?.approved_cash_reserved_cents || 0);
    return `<details class="business-details"><summary>订单实付与优惠分摊</summary><p>${esc(s.source)}</p><p>现金实付 ${money(s.cash_paid_cents, order.currency)} · 历史已退 ${money(s.prior_refunded_cents, order.currency)} · 已批准申请占用 ${money(order.refund_totals?.approved_cash_reserved_cents || 0, order.currency)} · 可申请余额 ${money(s.cash_paid_cents - used, order.currency)}</p><p>原运费 ${money(s.shipping_paid_cents, order.currency)} · 使用积分 ${s.points_used}；积分不是现金退款。</p>${s.lines.map((l) => `<p>${esc(order.items.find((i) => i.id === l.item_id)?.name || l.item_id)}：${l.is_gift ? "赠品，不折现" : `商品现金实付 ${money(l.cash_paid_cents, order.currency)}；优惠券 ${money(l.coupon_cents, order.currency)}，满减 ${money(l.promotion_cents, order.currency)}，积分抵扣 ${money(l.points_discount_cents, order.currency)}`}</p>`).join("")}<p>${esc(s.allocation)}</p><p>当前演示约定：优惠按原分摊锁定；退完全部付费商品时退原运费、附赠品申请退回；返券和积分到账需对应系统处理。</p></details>`;
  }
  function execution(r, recoveryAction = "") {
    const e = r.execution;
    if (!e) return "";
    const labels = {
      approved: "客服已批准",
      rejected: "客服已拒绝",
      pending: "待客服复核",
      claimed: "客服已接单",
      not_reviewed: "尚无客服审批",
      registered: "本地回执已登记",
      not_registered: "本地回执未登记",
      requested: "Medusa 退货申请已创建",
      uncertain: "外部结果待核实，请恢复原任务回查",
      not_submitted: "外部申请尚未提交",
      disabled: "未启用 Medusa 沙箱",
      unsupported: "外部不支持此操作",
    };
    const tones = {
      approved: "success",
      registered: "success",
      requested: "success",
      rejected: "danger",
      uncertain: "warning",
      pending: "warning",
      claimed: "blue",
    };
    const steps = [e.approval, e.local, e.external]
      .map((value) => badge(labels[value] || value, tones[value]))
      .join("");
    return `<section class="execution-card"><h3>审批与执行进度</h3><div class="execution-steps">${steps}</div>${e.recovery_required ? "<p>审批决定已保留。请继续在原工单恢复执行。</p>" : ""}${recoveryAction}${e.external === "requested" ? "<small>外部退货申请已登记，退款到账以支付结果为准。</small>" : ""}</section>`;
  }
  return {
    esc,
    money,
    number,
    date,
    safeURL,
    icon,
    badge,
    risk,
    status,
    actions,
    strategies,
    route,
    attachments,
    policyChips,
    policyReferences,
    message,
    details,
    versions,
    order,
    execution,
  };
})();
