-- Destructive to ledger history. Back up conversations.sqlite3 and stop the app first.
BEGIN IMMEDIATE;
DROP TABLE quota_reservations;
DROP TABLE quota_requests;
DROP TABLE quota_windows;
DELETE FROM schema_migrations WHERE version=2;
COMMIT;
