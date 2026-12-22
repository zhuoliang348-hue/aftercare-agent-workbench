import { MedusaRequest, MedusaResponse } from "@medusajs/framework/http";
import { Modules } from "@medusajs/framework/utils";
import { Pool } from "pg";
import { timingSafeEqual, createHash } from "crypto";

const pool = new Pool({ connectionString: process.env.DATABASE_URL });
class BridgeError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}
function canonical(v: any): string {
  if (Array.isArray(v)) return `[${v.map(canonical).join(",")}]`;
  if (v && typeof v === "object")
    return `{${Object.keys(v)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonical(v[k])}`)
      .join(",")}}`;
  return JSON.stringify(v);
}
function requestDocument(input: any) {
  return {
    operation: "request_return",
    order_id: input.order_id,
    item_id: input.item_id,
    quantity: input.quantity,
    additional_items: [...(input.additional_items || [])].sort((a, b) =>
      a.item_id.localeCompare(b.item_id),
    ),
    refund_quote: input.refund_quote ?? null,
  };
}
function requestHash(input: any) {
  return createHash("sha256")
    .update(canonical(requestDocument(input)))
    .digest("hex");
}
async function findOrder(service: any, source: string) {
  const rows = (
    await pool.query(
      "SELECT id,metadata,currency_code FROM public.order WHERE deleted_at IS NULL AND metadata->>'aftercare_order_id'=$1",
      [source],
    )
  ).rows;
  if (rows.length > 1)
    throw new BridgeError(409, "duplicate source order; reconcile manually");
  if (!rows.length) return null;
  return {
    ...(await service.retrieveOrder(rows[0].id, { relations: ["items"] })),
    metadata: rows[0].metadata,
    currency_code: rows[0].currency_code,
  };
}
async function findReturn(service: any, key: string) {
  const rows = (
    await pool.query(
      "SELECT id,metadata,canceled_at FROM public.return WHERE deleted_at IS NULL AND metadata->>'aftercare_operation_key'=$1",
      [key],
    )
  ).rows;
  if (rows.length > 1)
    throw new BridgeError(
      409,
      "duplicate legacy return key; reconcile manually",
    );
  if (!rows.length) return null;
  return {
    ...(await service.retrieveReturn(rows[0].id, { relations: ["items"] })),
    metadata: rows[0].metadata,
    canceled_at: rows[0].canceled_at,
  };
}
async function baseline(db: any, source: any, nativeId: string) {
  const quantities = Object.fromEntries(
    source.items.map((i: any) => [i.id, i.historical_serviced || 0]),
  );
  const old = (
    await db.query(
      "SELECT * FROM public.aftercare_order_baselines WHERE source_order_id=$1",
      [source.id],
    )
  ).rows[0];
  if (
    old &&
    (canonical(old.historical_quantities) !== canonical(quantities) ||
      canonical(old.settlement) !== canonical(source.settlement ?? null))
  )
    throw new BridgeError(409, "immutable order baseline mismatch");
  await db.query(
    "INSERT INTO public.aftercare_order_baselines(source_order_id,native_order_id,historical_quantities,settlement) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING",
    [
      source.id,
      nativeId,
      JSON.stringify(quantities),
      source.settlement ? JSON.stringify(source.settlement) : null,
    ],
  );
}
function authorized(req: MedusaRequest) {
  const secret = process.env.COMMERCE_BRIDGE_TOKEN;
  const supplied = req.headers.authorization || "";
  const expected = `Bearer ${secret}`;
  const given = Buffer.from(supplied);
  const wanted = Buffer.from(expected);
  return (
    secret && given.length === wanted.length && timingSafeEqual(given, wanted)
  );
}
async function metadata(rows: any[], kind: "order" | "return") {
  const data = await pool.query(
    kind === "order"
      ? "SELECT id, metadata, currency_code FROM public.order WHERE id=ANY($1::text[])"
      : "SELECT id, metadata FROM public.return WHERE id=ANY($1::text[])",
    [rows.map((r) => r.id)],
  );
  const values = new Map(data.rows.map((row: any) => [row.id, row]));
  return rows.map((row: any) => ({
    ...row,
    metadata: values.get(row.id)?.metadata || {},
    ...(kind === "order"
      ? { currency_code: values.get(row.id)?.currency_code }
      : {}),
  }));
}

export async function GET(req: MedusaRequest, res: MedusaResponse) {
  if (!authorized(req)) return res.status(401).json({ error: "Unauthorized" });
  const service: any = req.scope.resolve(Modules.ORDER);
  try {
    if (req.query.operation_key) {
      const key = String(req.query.operation_key);
      return res.json({
        operation:
          (
            await pool.query(
              "SELECT * FROM public.aftercare_operations WHERE operation_key=$1",
              [key],
            )
          ).rows[0] || null,
        result: await findReturn(service, key),
        exact: true,
      });
    }
    if (req.query.source_order_id)
      return res.json({
        result: await findOrder(service, String(req.query.source_order_id)),
        exact: true,
      });
    const orders = await metadata(
      await service.listOrders({}, { relations: ["items"], take: 1000 }),
      "order",
    );
    const returns = await metadata(
      await service.listReturns({}, { relations: ["items"], take: 1000 }),
      "return",
    );
    return res.json({
      backend: "medusa",
      orders,
      returns,
      page: { take: 1000, presentation_only: true },
      scope: "sandbox; no payment capture or refund",
    });
  } catch (e: any) {
    return res.status(e.status || 503).json({
      error: e.status ? e.message : "exact reconciliation unavailable",
    });
  }
}

export async function POST(req: MedusaRequest, res: MedusaResponse) {
  if (!authorized(req)) return res.status(401).json({ error: "Unauthorized" });
  const input = req.body as any;
  if (!input || typeof input !== "object")
    return res.status(422).json({ error: "object body required" });
  const key = input.key;
  if (typeof key !== "string" || key.length > 160 || !key)
    return res.status(422).json({ error: "key required" });
  if (!["import_order", "request_return"].includes(input.operation))
    return res.status(422).json({ error: "unsupported operation" });
  if (
    input.operation === "import_order" &&
    (!input.order ||
      typeof input.order.id !== "string" ||
      !["CNY", "GBP"].includes(input.order.currency || "CNY") ||
      input.order.id.length > 100 ||
      typeof input.order.customer_id !== "string" ||
      !Array.isArray(input.order.items) ||
      input.order.items.length < 1 ||
      input.order.items.length > 100 ||
      input.order.items.some(
        (i: any) =>
          typeof i.id !== "string" ||
          typeof i.name !== "string" ||
          i.id.length > 100 ||
          i.name.length > 300 ||
          !Number.isSafeInteger(i.quantity) ||
          i.quantity < 1 ||
          i.quantity > 999 ||
          !Number.isSafeInteger(i.price_cents) ||
          i.price_cents < 0 ||
          (i.historical_serviced !== undefined &&
            (!Number.isSafeInteger(i.historical_serviced) ||
              i.historical_serviced < 0 ||
              i.historical_serviced > i.quantity)),
      ))
  )
    return res.status(422).json({ error: "invalid order fields" });
  if (
    input.operation === "request_return" &&
    (typeof input.order_id !== "string" ||
      typeof input.item_id !== "string" ||
      input.order_id.length > 100 ||
      input.item_id.length > 100 ||
      !Number.isInteger(input.quantity) ||
      input.quantity < 1 ||
      input.quantity > 99)
  )
    return res.status(422).json({ error: "invalid return fields" });
  if (
    input.additional_items !== undefined &&
    (!Array.isArray(input.additional_items) ||
      input.additional_items.length > 20 ||
      input.additional_items.some(
        (i: any) =>
          typeof i.item_id !== "string" ||
          !Number.isInteger(i.quantity) ||
          i.quantity < 1 ||
          i.quantity > 999,
      ))
  )
    return res.status(422).json({ error: "invalid additional items" });
  const service: any = req.scope.resolve(Modules.ORDER);
  const lock = await pool.connect();
  const lockNames = [
    "operation:" + key,
    "order:" + (input.order?.id || input.order_id || key),
  ];
  let acquired = 0;
  try {
    for (const name of lockNames) {
      await lock.query("SELECT pg_advisory_lock(hashtext($1))", [name]);
      acquired++;
    }
    const orderFound = await findOrder(
      service,
      input.order?.id || input.order_id,
    );
    const orders = orderFound ? [orderFound] : [];
    if (input.operation === "import_order") {
      const source = input.order;
      if (
        !source ||
        !source.id ||
        !Array.isArray(source.items) ||
        !source.items.length
      )
        return res.status(422).json({ error: "invalid order" });
      const previous = orders.find(
        (o: any) => o.metadata?.aftercare_order_id === source.id,
      );
      if (previous) {
        await baseline(lock, source, previous.id);
        return res.json({ result: previous, reused: true });
      }
      const created = await service.createOrders({
        currency_code: (source.currency || "CNY").toLowerCase(),
        email: `${source.customer_id}@aftercare.invalid`,
        shipping_methods: source.settlement?.shipping_paid_cents
          ? [
              {
                name: "Original checkout shipping (sandbox)",
                amount: source.settlement.shipping_paid_cents / 100,
              },
            ]
          : [],
        metadata: {
          aftercare_order_id: source.id,
          aftercare_customer_id: source.customer_id,
          source_status: source.status,
          source_version: source.version,
          sandbox: true,
          dataset_id: source.source?.dataset_id || null,
          source_invoice: source.source?.invoice_no || null,
          data_mode: source.source?.mode || "synthetic",
          settlement: source.settlement || null,
        },
        items: source.items.map((i: any) => ({
          title: i.name,
          quantity: i.quantity,
          unit_price:
            (source.settlement?.lines.find((line: any) => line.item_id === i.id)
              ?.cash_paid_cents ?? i.price_cents * i.quantity) /
            i.quantity /
            100,
          metadata: {
            aftercare_item_id: i.id,
            gross_unit_price_cents: i.price_cents,
          },
        })),
      });
      await baseline(lock, source, created.id);
      return res.status(201).json({ result: created, reused: false });
    }
    if (input.operation === "request_return") {
      const hash = requestHash(input);
      const operation = (
        await lock.query(
          "SELECT * FROM public.aftercare_operations WHERE operation_key=$1",
          [key],
        )
      ).rows[0];
      if (operation && operation.request_hash !== hash)
        throw new BridgeError(409, "operation key payload mismatch");
      const oldReturn = await findReturn(service, key);
      const returns = oldReturn ? [oldReturn] : [];
      const existing = returns.find(
        (r: any) => r.metadata?.aftercare_operation_key === key,
      );
      const order = orders.find(
        (o: any) => o.metadata?.aftercare_order_id === input.order_id,
      );
      const item = order?.items.find(
        (i: any) => i.metadata?.aftercare_item_id === input.item_id,
      );
      if (!item || !Number.isInteger(input.quantity) || input.quantity < 1)
        return res.status(422).json({ error: "invalid item or quantity" });
      const requested = [
        { item_id: input.item_id, quantity: input.quantity },
        ...(input.additional_items || []),
      ];
      if (
        new Set(requested.map((i: any) => i.item_id)).size !== requested.length
      )
        return res.status(422).json({ error: "duplicate items" });
      const nativeItems = requested.map((entry: any) => ({
        item: order.items.find(
          (i: any) => i.metadata?.aftercare_item_id === entry.item_id,
        ),
        quantity: entry.quantity,
      }));
      if (nativeItems.some((entry: any) => !entry.item))
        return res.status(422).json({ error: "unknown additional item" });
      if (existing) {
        if (
          existing.order_id !== order.id ||
          existing.items.length !== nativeItems.length ||
          !nativeItems.every((entry: any) =>
            existing.items.some(
              (i: any) =>
                i.item_id === entry.item.id &&
                Number(i.quantity) === entry.quantity,
            ),
          )
        )
          return res
            .status(409)
            .json({ error: "operation key payload mismatch" });
        if (
          (existing.metadata?.aftercare_request_hash &&
            existing.metadata.aftercare_request_hash !== hash) ||
          canonical(existing.metadata?.refund_quote ?? null) !==
            canonical(input.refund_quote ?? null)
        )
          throw new BridgeError(409, "operation key settlement mismatch");
        await lock.query(
          "INSERT INTO public.aftercare_operations VALUES($1,$2,$3,$4,'requested',$5,$6,now()) ON CONFLICT(operation_key) DO UPDATE SET state='requested',native_return_id=excluded.native_return_id,updated_at=now()",
          [
            key,
            hash,
            input.order_id,
            order.id,
            existing.id,
            JSON.stringify(requestDocument(input)),
          ],
        );
        return res.json({ result: existing, reused: true });
      }
      if (operation && operation.state !== "confirmed_absent")
        throw new BridgeError(
          409,
          "original operation unresolved or native entity missing; reconcile original key before resubmitting",
        );
      if (
        (
          await lock.query(
            "SELECT 1 FROM public.aftercare_operations WHERE native_order_id=$1 AND operation_key<>$2 AND state IN ('pending','uncertain')",
            [order.id, key],
          )
        ).rowCount
      )
        throw new BridgeError(
          409,
          "another order operation is unresolved; reconcile original key first",
        );
      const sourceBaseline = (
        await lock.query(
          "SELECT * FROM public.aftercare_order_baselines WHERE native_order_id=$1",
          [order.id],
        )
      ).rows[0];
      const usedRows = await lock.query(
        "SELECT i.item_id,sum(i.quantity) AS used FROM public.return_item i JOIN public.return r ON r.id=i.return_id WHERE r.order_id=$1 AND r.deleted_at IS NULL AND r.canceled_at IS NULL AND i.deleted_at IS NULL GROUP BY i.item_id",
        [order.id],
      );
      const usedMap = new Map(
        usedRows.rows.map((r) => [r.item_id, Number(r.used)]),
      );
      for (const entry of nativeItems) {
        const used =
          (usedMap.get(entry.item.id) || 0) +
          (sourceBaseline?.historical_quantities?.[
            entry.item.metadata.aftercare_item_id
          ] || 0);
        if (used + entry.quantity > Number(entry.item.quantity))
          return res.status(409).json({ error: "quantity exceeded" });
      }
      const settlement =
        sourceBaseline?.settlement || order.metadata?.settlement;
      if (settlement) {
        if (
          !Number.isSafeInteger(input.refund_quote?.cash_refund_cents) ||
          input.refund_quote.cash_refund_cents < 0
        )
          throw new BridgeError(422, "settlement quote required");
        const history = (
          await lock.query(
            "SELECT metadata FROM public.return WHERE order_id=$1 AND deleted_at IS NULL AND canceled_at IS NULL",
            [order.id],
          )
        ).rows;
        if (
          history.some(
            (r) =>
              !Number.isSafeInteger(
                r.metadata?.refund_quote?.cash_refund_cents,
              ),
          )
        )
          throw new BridgeError(
            409,
            "legacy cash reservations unknown; reconcile manually",
          );
        const reserved = history.reduce(
          (n, r) => n + r.metadata.refund_quote.cash_refund_cents,
          0,
        );
        const requestedMap = new Map(
          nativeItems.map((e: any) => [e.item.id, e.quantity]),
        );
        const fullPaidReturn = order.items
          .filter((i: any) => Number(i.unit_price) > 0)
          .every(
            (i: any) =>
              (usedMap.get(i.id) || 0) +
                (sourceBaseline?.historical_quantities?.[
                  i.metadata.aftercare_item_id
                ] || 0) +
                (Number(requestedMap.get(i.id)) || 0) >=
              Number(i.quantity),
          );
        const goods = nativeItems.reduce((n: number, e: any) => {
          const line = settlement.lines?.find(
            (l: any) => l.item_id === e.item.metadata.aftercare_item_id,
          );
          if (!line || !Number.isSafeInteger(line.cash_paid_cents))
            throw new BridgeError(409, "settlement line missing");
          const start =
            (usedMap.get(e.item.id) || 0) +
            (sourceBaseline?.historical_quantities?.[
              e.item.metadata.aftercare_item_id
            ] || 0);
          return (
            n +
            Math.floor(
              (line.cash_paid_cents * (start + e.quantity)) / line.quantity,
            ) -
            Math.floor((line.cash_paid_cents * start) / line.quantity)
          );
        }, 0);
        const shippingUsed = history.reduce(
          (n: number, r: any) =>
            n + (r.metadata.refund_quote.shipping_refund_cents || 0),
          0,
        );
        const shipping =
          fullPaidReturn && settlement.shipping_policy === "on_full_return"
            ? Math.max(
                0,
                settlement.shipping_paid_cents -
                  (settlement.prior_shipping_refunded_cents || 0) -
                  shippingUsed,
              )
            : 0;
        if (
          input.refund_quote.cash_refund_cents > goods + shipping ||
          (input.refund_quote.goods_cash_cents !== undefined &&
            input.refund_quote.goods_cash_cents !== goods)
        )
          throw new BridgeError(
            409,
            "quote exceeds allocated item cash or shipping",
          );
        if (
          fullPaidReturn &&
          settlement.gift_policy === "return_with_last_paid_item"
        ) {
          for (const gift of order.items.filter(
            (i: any) => Number(i.unit_price) === 0,
          )) {
            const remaining =
              Number(gift.quantity) -
              (usedMap.get(gift.id) || 0) -
              (sourceBaseline?.historical_quantities?.[
                gift.metadata.aftercare_item_id
              ] || 0);
            if ((Number(requestedMap.get(gift.id)) || 0) < remaining)
              throw new BridgeError(409, "required gift return missing");
          }
        }
        if (
          reserved +
            (settlement.prior_refunded_cents || 0) +
            input.refund_quote.cash_refund_cents >
          settlement.cash_paid_cents
        )
          throw new BridgeError(409, "cash refund capacity exceeded");
      }
      await lock.query(
        "INSERT INTO public.aftercare_operations VALUES($1,$2,$3,$4,'pending',NULL,$5,now()) ON CONFLICT(operation_key) DO UPDATE SET state='pending',updated_at=now()",
        [
          key,
          hash,
          input.order_id,
          order.id,
          JSON.stringify(requestDocument(input)),
        ],
      );
      const result = await service.createReturns({
        order_id: order.id,
        items: nativeItems.map((entry: any) => ({
          item_id: entry.item.id,
          quantity: entry.quantity,
        })),
        metadata: {
          aftercare_operation_key: key,
          aftercare_request_hash: hash,
          source_action: "return",
          sandbox: true,
          refund_quote: input.refund_quote || null,
        },
        requested_at: new Date(),
        no_notification: true,
      });
      await lock.query(
        "UPDATE public.aftercare_operations SET state='requested',native_return_id=$2,updated_at=now() WHERE operation_key=$1",
        [key, result.id],
      );
      return res.status(201).json({ result, reused: false });
    }
    return res.status(422).json({
      error:
        "unsupported operation; only import_order and request_return supported",
    });
  } catch (e: any) {
    if (!e.status)
      try {
        await lock.query(
          "UPDATE public.aftercare_operations SET state='uncertain',updated_at=now() WHERE operation_key=$1 AND state='pending'",
          [key],
        );
      } catch {}
    return res.status(e.status || 503).json({
      error: e.status
        ? e.message
        : "external operation unresolved; query original key",
    });
  } finally {
    try {
      for (let i = acquired - 1; i >= 0; i--)
        await lock.query("SELECT pg_advisory_unlock(hashtext($1))", [
          lockNames[i],
        ]);
    } finally {
      lock.release();
    }
  }
}
