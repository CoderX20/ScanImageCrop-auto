CREATE TABLE IF NOT EXISTS batch_task (
 id TEXT PRIMARY KEY, input_dir TEXT NOT NULL, output_dir TEXT NOT NULL,
 config_json TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT, status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS image_task (
 id TEXT PRIMARY KEY, batch_id TEXT REFERENCES batch_task(id),
 input_path TEXT NOT NULL, output_path TEXT NOT NULL, input_sha256 TEXT,
 output_sha256 TEXT, config_json TEXT NOT NULL, model_identity_json TEXT,
 status TEXT NOT NULL, reason_code TEXT, reason_detail TEXT,
 output_action TEXT, output_committed INTEGER NOT NULL DEFAULT 0,
 temp_path TEXT, expected_sha256 TEXT, started_at TEXT NOT NULL,
 ended_at TEXT, elapsed_ms INTEGER, parent_task_id TEXT REFERENCES image_task(id)
);
CREATE TABLE IF NOT EXISTS vlm_result (
 task_id TEXT PRIMARY KEY REFERENCES image_task(id),
 prompt_sha256 TEXT NOT NULL, raw_text TEXT NOT NULL,
 input_sizes_json TEXT NOT NULL, parsed_json TEXT, box_px_json TEXT,
 validation_code TEXT, inference_ms INTEGER
);
CREATE TABLE IF NOT EXISTS experiment_review (
 id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES image_task(id),
 verdict_json TEXT NOT NULL, reviewed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ocr_result (
 id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES image_task(id),
 stage TEXT NOT NULL, raw_json TEXT NOT NULL, normalized_json TEXT,
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS crop_result (
 task_id TEXT PRIMARY KEY REFERENCES image_task(id), metrics_json TEXT NOT NULL,
 polygon_json TEXT, transform_json TEXT, accepted INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rotation_result (
 task_id TEXT PRIMARY KEY REFERENCES image_task(id), counts_json TEXT NOT NULL,
 valid_count INTEGER NOT NULL, eligible_count INTEGER NOT NULL,
 dominant_deg INTEGER, ratio REAL, threshold REAL NOT NULL,
 correction_cw REAL, accepted INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS manual_edit (
 id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES image_task(id),
 action TEXT NOT NULL, operations_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_event (
 id INTEGER PRIMARY KEY, task_id TEXT REFERENCES image_task(id),
 time_utc TEXT NOT NULL, level TEXT NOT NULL, stage TEXT NOT NULL,
 message TEXT NOT NULL, data_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_task_input ON image_task(input_path, started_at);
CREATE INDEX IF NOT EXISTS ix_ocr_task ON ocr_result(task_id);
CREATE INDEX IF NOT EXISTS ix_event_task ON task_event(task_id, id);

CREATE TABLE IF NOT EXISTS crop_stage_v21 (
  task_id TEXT NOT NULL REFERENCES image_task(id),
  stage INTEGER NOT NULL CHECK(stage IN (1,2)),
  state TEXT NOT NULL,
  model_action TEXT,
  effective_action TEXT NOT NULL,
  adjacent_side TEXT,
  input_width INTEGER,
  input_height INTEGER,
  prompt_id TEXT,
  prompt_hash TEXT,
  raw_response TEXT,
  normalized_bbox_json TEXT,
  original_bbox_json TEXT,
  reason_code TEXT,
  detail TEXT,
  elapsed_ms INTEGER NOT NULL,
  PRIMARY KEY(task_id,stage)
);
