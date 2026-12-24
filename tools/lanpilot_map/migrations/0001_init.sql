CREATE TABLE drives (
  id TEXT PRIMARY KEY,
  start_ms INTEGER NOT NULL,
  duration_s REAL NOT NULL,
  distance_m REAL NOT NULL,
  car_limit_share REAL NOT NULL,
  map_limit_share REAL NOT NULL,
  turns TEXT NOT NULL,
  track TEXT NOT NULL
);
CREATE INDEX drives_by_start ON drives (start_ms DESC);

CREATE TABLE marks (
  id TEXT PRIMARY KEY,
  created_ms INTEGER NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  mark TEXT NOT NULL
);
