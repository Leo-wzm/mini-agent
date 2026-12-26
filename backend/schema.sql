PRAGMA foreign_keys=ON;
PRAGMA journal_mode=WAL;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    title TEXT NOT NULL,
    created TEXT NOT NULL, updated TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT '{}',
    summary TEXT NOT NULL DEFAULT '',
    compacted_until INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS session_owner ON sessions(owner,updated);

CREATE TABLE IF NOT EXISTS runs (
    seq INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    sid TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    request_id TEXT NOT NULL,
    question TEXT NOT NULL, answer TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL, error TEXT,
    created TEXT NOT NULL, finished TEXT,
    steps INTEGER NOT NULL DEFAULT 0, usage TEXT NOT NULL DEFAULT '{}',
    context TEXT NOT NULL DEFAULT '{}',
    UNIQUE(sid, request_id)
);
CREATE INDEX IF NOT EXISTS session_runs ON runs(sid,seq);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY,
    run TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, body TEXT NOT NULL, at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS run_events ON events(run,seq);
CREATE TABLE IF NOT EXISTS receipts (
    run TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    operation TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY (run,operation)
);
CREATE TABLE IF NOT EXISTS todos (
    id TEXT PRIMARY KEY, sid TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    title TEXT NOT NULL, due TEXT, done INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS session_todos ON todos(sid,created);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sid TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    source TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('episode','fact')),
    label TEXT NOT NULL,
    body TEXT NOT NULL,
    created TEXT NOT NULL,
    vec BLOB, active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS memory_source ON memories(source,active);
CREATE INDEX IF NOT EXISTS session_mem ON memories(sid,active,id);
CREATE UNIQUE INDEX IF NOT EXISTS fact_key ON memories(sid,label) WHERE kind='fact' AND active=1;
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(words, scope UNINDEXED);
CREATE TRIGGER IF NOT EXISTS purge_fts AFTER DELETE ON memories BEGIN
    DELETE FROM memory_fts WHERE rowid=old.id;
END;
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    tool TEXT NOT NULL, body TEXT NOT NULL
);
