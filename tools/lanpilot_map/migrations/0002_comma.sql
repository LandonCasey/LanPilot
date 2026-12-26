CREATE TABLE comma (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  seen_ms INTEGER,
  marks_ms INTEGER,
  changed_ms INTEGER
);
INSERT INTO comma (id) VALUES (1);
