/* Synthetic UI data only. No measured model results or provider requests. */
function makeCase(id, title, plan, amount) {
  const policy = {
    decision: "eligible",
    matches_request: true,
    policy_ids: [plan.reason === "quality" ? "P02" : "P01"],
    summary:
      "测试数据：已读取本次申请引用的店铺规则，并逐项核查用户描述、售后原因、商品属性和适用期限。该报告仅为界面测试构造，用于检查长结论展开、政策编号和角色状态的显示；不代表真实模型输出，也不授予任何业务执行权限。",
  };
  const fulfillment = {
    decision: "eligible",
    matches_request: true,
    order_id: plan.order_id,
    order_version: 0,
    amount_cents: amount,
    summary: "测试数据：数量和金额核对通过。",
  };
  const synthesis = {
    decision: "proceed",
    summary: "测试数据：核查一致，等待确认。",
  };
  const events = [];
  for (const [actor, calls] of [
    ["协调 Agent", 2],
    ["政策核查 Agent", 2],
    ["订单核查 Agent", 2],
    ["协调汇总 Agent", 1],
  ]) {
    for (let i = 0; i < calls; i++) {
      events.push({
        actor,
        kind: "model",
        title: "模拟模型请求",
        detail: "{}",
      });
      events.push({
        actor,
        kind: "usage",
        title: "模拟用量",
        detail: JSON.stringify({ total_tokens: 100 }),
      });
    }
  }
  events.push({
    actor: "业务规则",
    kind: "validation",
    title: "模拟核验",
    detail: JSON.stringify({
      kind: "eligible",
      amount_cents: amount,
      item_name: "测试商品",
      policies: [],
      team_agreed: true,
    }),
  });
  return {
    id,
    title,
    strategy: "multi",
    status: "completed",
    passed: true,
    understanding_passed: true,
    plan,
    team: { policy, fulfillment },
    synthesis,
    response: "测试数据：规则核验通过。",
    failures: [],
    assertions: [
      { check: "plan.quantity", expected: 1, actual: 1, passed: true },
    ],
    turns: [{ message: "测试申请", status: "awaiting_approval" }],
    model_calls: 7,
    usage: { total_tokens: 700 },
    latency_ms: 100,
    events,
  };
}
const fixture = {
  id: "eval_0123456789abcdef",
  status: "completed",
  mode: "llm",
  model: "browser-test-model",
  strategy: "multi",
  prompt_version: "ui-test",
  created_at: new Date().toISOString(),
  scope: "界面测试数据，不代表模型效果。",
  total_runs: 2,
  summary: {
    completed: 2,
    passed: 2,
    tokens: 1400,
    p50_latency_ms: 100,
    p95_latency_ms: 100,
  },
  cases: [
    makeCase(
      "colloquial",
      "口语理解",
      {
        action: "return",
        order_id: "O1001",
        item_id: "I1002",
        quantity: 1,
        reason: "change_mind",
      },
      4900,
    ),
    makeCase(
      "negation",
      "否定理解",
      {
        action: "return",
        order_id: "O1001",
        item_id: "I1002",
        quantity: 1,
        reason: "change_mind",
      },
      4900,
    ),
  ],
};
const teamCase = makeCase(
  "quality_exchange",
  "同款换货",
  {
    action: "exchange",
    order_id: "O1003",
    item_id: "I3001",
    quantity: 1,
    reason: "quality",
  },
  0,
);
module.exports = { fixture, teamCase };
