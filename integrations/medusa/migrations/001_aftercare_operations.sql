-- Incremental, transactional migration. Refuses legacy duplicates; never deletes business entities.
BEGIN;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM public.return WHERE deleted_at IS NULL AND metadata->>'aftercare_operation_key' IS NOT NULL
    GROUP BY metadata->>'aftercare_operation_key' HAVING count(*)>1) THEN
    RAISE EXCEPTION 'Duplicate aftercare return keys: reconcile manually before migration';
  END IF;
  IF EXISTS (SELECT 1 FROM public.order WHERE deleted_at IS NULL AND metadata->>'aftercare_order_id' IS NOT NULL
    GROUP BY metadata->>'aftercare_order_id' HAVING count(*)>1) THEN
    RAISE EXCEPTION 'Duplicate aftercare source orders: reconcile manually before migration';
  END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS aftercare_return_operation_key_uq ON public.return
  ((metadata->>'aftercare_operation_key')) WHERE deleted_at IS NULL AND metadata->>'aftercare_operation_key' IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS aftercare_source_order_id_uq ON public.order
  ((metadata->>'aftercare_order_id')) WHERE deleted_at IS NULL AND metadata->>'aftercare_order_id' IS NOT NULL;
CREATE INDEX IF NOT EXISTS aftercare_return_order_active_idx ON public.return(order_id)
  WHERE deleted_at IS NULL AND canceled_at IS NULL;
CREATE TABLE IF NOT EXISTS public.aftercare_operations (
  operation_key text PRIMARY KEY, request_hash text NOT NULL, source_order_id text NOT NULL,
  native_order_id text NOT NULL, state text NOT NULL CHECK(state IN ('pending','requested','uncertain','confirmed_absent')),
  native_return_id text, request_json jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS aftercare_operation_order_state_idx ON public.aftercare_operations(native_order_id,state);
ALTER TABLE public.aftercare_operations DROP CONSTRAINT IF EXISTS aftercare_operations_state_check;
ALTER TABLE public.aftercare_operations ADD CONSTRAINT aftercare_operations_state_check
  CHECK(state IN ('pending','requested','uncertain','confirmed_absent'));
CREATE TABLE IF NOT EXISTS public.aftercare_order_baselines (
  source_order_id text PRIMARY KEY, native_order_id text NOT NULL UNIQUE,
  historical_quantities jsonb NOT NULL, settlement jsonb, created_at timestamptz NOT NULL DEFAULT now()
);
COMMIT;
