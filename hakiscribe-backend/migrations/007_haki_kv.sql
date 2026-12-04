-- 1) Small expiring key-value store shared by every HakiScribe API instance (presence, join
--    codes, the platform-sync outbox). 2) The `platform` session record type (end of file).
-- Used for room-mic presence (status dots) and short room-mic join codes.
-- Server-only: accessed with the service key; no client (anon/authenticated) access.

CREATE TABLE IF NOT EXISTS public.haki_kv (
  key        text PRIMARY KEY,
  value      jsonb NOT NULL DEFAULT '{}'::jsonb,
  expires_at timestamptz NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS haki_kv_expires_at_idx ON public.haki_kv (expires_at);

ALTER TABLE public.haki_kv ENABLE ROW LEVEL SECURITY;
-- No policies: only the service role (which bypasses RLS) can read or write.

-- Optional housekeeping (run from a scheduled job; expired rows are already ignored on read):
--   DELETE FROM public.haki_kv WHERE expires_at < now() - interval '1 day';

-- Platform connector state on sessions (HakiChain filing, Keystone anchoring receipts).
ALTER TABLE public.haki_session_records
  DROP CONSTRAINT IF EXISTS haki_session_records_record_type_check;

ALTER TABLE public.haki_session_records
  ADD CONSTRAINT haki_session_records_record_type_check
  CHECK (record_type IN ('segment','flag','action','result','chat','contact','capture','record_pass','platform'));
