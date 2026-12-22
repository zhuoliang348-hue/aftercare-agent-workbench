-- REVIEWABLE PROPOSAL ONLY. NOT EXECUTED.
-- Requires user confirmation and a maintenance window with all original bridge writers stopped.
-- Retains both native orders, items, amounts and IDs; changes only the second sandbox source alias.
BEGIN;
SELECT pg_advisory_xact_lock(hashtext('operation:order:SANDBOX-SMOKE-ORDER'));
SELECT pg_advisory_xact_lock(hashtext('order:SANDBOX-SMOKE-ORDER'));
DO $$
DECLARE affected integer;
BEGIN
  IF (SELECT count(*) FROM public."order" WHERE deleted_at IS NULL
      AND metadata->>'aftercare_order_id'='SANDBOX-SMOKE-ORDER') <> 2 THEN
    RAISE EXCEPTION 'Expected exactly the two reviewed sandbox duplicates; stop and re-audit';
  END IF;
  IF NOT EXISTS(SELECT 1 FROM public."order" WHERE id='order_01M8S0GEA4G88GWR1F7K2PBXAP'
      AND deleted_at IS NULL AND metadata->>'aftercare_order_id'='SANDBOX-SMOKE-ORDER'
      AND metadata->>'sandbox'='true') THEN
    RAISE EXCEPTION 'Reviewed canonical sandbox order changed';
  END IF;
  IF EXISTS(SELECT 1 FROM public.return WHERE order_id IN (
      'order_01M8S0GEA4G88GWR1F7K2PBXAP','order_01M8S0GFMTE8QHP6EWXKEHMY8P')) THEN
    RAISE EXCEPTION 'New returns linked to reviewed orders; stop and reconcile';
  END IF;
  IF EXISTS(SELECT 1 FROM public."order" WHERE deleted_at IS NULL
      AND metadata->>'aftercare_order_id'='SANDBOX-SMOKE-ORDER-ARCHIVE-20261201') THEN
    RAISE EXCEPTION 'Archive alias already exists';
  END IF;
  UPDATE public."order"
  SET metadata=metadata || jsonb_build_object(
      'aftercare_order_id','SANDBOX-SMOKE-ORDER-ARCHIVE-20261201',
      'aftercare_reconciliation',jsonb_build_object(
        'previous_source_id','SANDBOX-SMOKE-ORDER',
        'reason','Duplicate legacy sandbox smoke source alias; preserve both native entities',
        'method','manually reviewed source alias',
        'at',now())), updated_at=now()
  WHERE id='order_01M8S0GFMTE8QHP6EWXKEHMY8P' AND deleted_at IS NULL
    AND metadata->>'aftercare_order_id'='SANDBOX-SMOKE-ORDER'
    AND metadata->>'sandbox'='true';
  GET DIAGNOSTICS affected = ROW_COUNT;
  IF affected <> 1 THEN RAISE EXCEPTION 'Reviewed target changed'; END IF;
END $$;
SELECT id,metadata FROM public."order" WHERE id IN (
  'order_01M8S0GEA4G88GWR1F7K2PBXAP','order_01M8S0GFMTE8QHP6EWXKEHMY8P');
COMMIT;
