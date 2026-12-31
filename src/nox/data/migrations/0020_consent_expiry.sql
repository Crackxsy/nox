-- 0020_consent_expiry: a consent to be recorded is no longer valid for ever. A consent stored
-- before this column runs from the day it was granted, one whose date cannot be read stays empty
-- and counts as expired.

ALTER TABLE consents ADD COLUMN expires_at TEXT NOT NULL DEFAULT '';

UPDATE consents
SET expires_at = COALESCE(strftime('%Y-%m-%dT%H:%M:%S+00:00', granted_at, '+30 days'), '')
WHERE expires_at = '';
