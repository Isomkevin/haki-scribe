-- Allow two append-only record types on haki_session_records:
--   capture      how a session's audio was recorded (preset, device, applied processing,
--                gaps, per-track hashes and stored file) — written when a firm recording
--                is completed (POST /production/{id}/recording/{track}/complete)
--   record_pass  state of the record pass (full recording → record transcript with
--                speakers) — written by POST /production/{id}/record-pass as it runs

ALTER TABLE public.haki_session_records
  DROP CONSTRAINT IF EXISTS haki_session_records_record_type_check;

ALTER TABLE public.haki_session_records
  ADD CONSTRAINT haki_session_records_record_type_check
  CHECK (record_type IN ('segment','flag','action','result','chat','contact','capture','record_pass'));
