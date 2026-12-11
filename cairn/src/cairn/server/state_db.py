from __future__ import annotations

import sqlite3

STATE_SCHEMA = """\
CREATE TABLE IF NOT EXISTS entities (
    id TEXT NOT NULL,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    entity_type TEXT NOT NULL,
    name TEXT NOT NULL,
    attributes TEXT NOT NULL DEFAULT '{}',
    confidence REAL NOT NULL DEFAULT 1.0,
    source_fact_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (id, project_id),
    UNIQUE (project_id, entity_type, name)
);

CREATE TABLE IF NOT EXISTS entity_relations (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    from_entity_id TEXT NOT NULL,
    to_entity_id TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, from_entity_id, to_entity_id, relation_type)
);

CREATE TABLE IF NOT EXISTS coverage_cells (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    target_entity_id TEXT NOT NULL,
    technique TEXT NOT NULL,
    identity_id TEXT NOT NULL DEFAULT 'anonymous',
    status TEXT NOT NULL DEFAULT 'untested',
    priority REAL NOT NULL DEFAULT 0.5,
    worker_name TEXT,
    result_summary TEXT,
    source_fact_id TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, target_entity_id, technique, identity_id)
);

CREATE TABLE IF NOT EXISTS project_policies (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    policy TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS observations (
    id TEXT NOT NULL,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    worker_name TEXT NOT NULL,
    intent_id TEXT,
    raw_text TEXT NOT NULL,
    structured TEXT,
    innovations TEXT,
    processed_at TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (id, project_id)
);
"""


def ensure_state_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(STATE_SCHEMA)
    columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(coverage_cells)").fetchall()
    }
    if "identity_id" not in columns:
        conn.executescript(
            """
            BEGIN;
            CREATE TABLE coverage_cells_new (
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                target_entity_id TEXT NOT NULL,
                technique TEXT NOT NULL,
                identity_id TEXT NOT NULL DEFAULT 'anonymous',
                status TEXT NOT NULL DEFAULT 'untested',
                priority REAL NOT NULL DEFAULT 0.5,
                worker_name TEXT,
                result_summary TEXT,
                source_fact_id TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (project_id, target_entity_id, technique, identity_id)
            );
            INSERT INTO coverage_cells_new (
                project_id, target_entity_id, technique, identity_id, status,
                priority, worker_name, result_summary, source_fact_id, updated_at
            )
            SELECT
                project_id, target_entity_id, technique, 'anonymous', status,
                priority, worker_name, result_summary, source_fact_id, updated_at
            FROM coverage_cells;
            DROP TABLE coverage_cells;
            ALTER TABLE coverage_cells_new RENAME TO coverage_cells;
            COMMIT;
            """
        )
