BEGIN IMMEDIATE;
CREATE TABLE quota_windows(
  owner_id TEXT NOT NULL,
  window_start TEXT NOT NULL,
  requests_used INTEGER NOT NULL DEFAULT 0 CHECK(requests_used >= 0),
  tokens_consumed INTEGER NOT NULL DEFAULT 0 CHECK(tokens_consumed >= 0),
  tokens_reserved INTEGER NOT NULL DEFAULT 0 CHECK(tokens_reserved >= 0),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(owner_id, window_start)
);
CREATE TABLE quota_requests(
  owner_id TEXT NOT NULL,
  request_id TEXT NOT NULL,
  window_start TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('admitted','completed','cancelled','failed','interrupted')),
  admitted_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  terminal_at TEXT,
  PRIMARY KEY(owner_id, request_id),
  FOREIGN KEY(owner_id, window_start) REFERENCES quota_windows(owner_id, window_start) ON DELETE RESTRICT
);
CREATE INDEX quota_requests_window ON quota_requests(owner_id, window_start, status);
CREATE TABLE quota_reservations(
  reservation_id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  request_id TEXT NOT NULL,
  window_start TEXT NOT NULL,
  estimated_input_tokens INTEGER NOT NULL CHECK(estimated_input_tokens >= 0),
  reserved_output_tokens INTEGER NOT NULL CHECK(reserved_output_tokens >= 0),
  reserved_tokens INTEGER NOT NULL CHECK(reserved_tokens >= 0),
  actual_input_tokens INTEGER CHECK(actual_input_tokens IS NULL OR actual_input_tokens >= 0),
  actual_output_tokens INTEGER CHECK(actual_output_tokens IS NULL OR actual_output_tokens >= 0),
  charged_tokens INTEGER CHECK(charged_tokens IS NULL OR charged_tokens >= 0),
  status TEXT NOT NULL CHECK(status IN ('reserved','reconciled','interrupted')),
  created_at TEXT NOT NULL,
  reconciled_at TEXT,
  FOREIGN KEY(owner_id, request_id) REFERENCES quota_requests(owner_id, request_id) ON DELETE RESTRICT,
  FOREIGN KEY(owner_id, window_start) REFERENCES quota_windows(owner_id, window_start) ON DELETE RESTRICT
);
CREATE INDEX quota_reservations_pending ON quota_reservations(owner_id, window_start, status);
INSERT INTO schema_migrations(version,applied_at) VALUES(2,strftime('%Y-%m-%dT%H:%M:%SZ','now'));
COMMIT;
