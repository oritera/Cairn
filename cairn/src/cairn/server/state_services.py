from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import HTTPException

from cairn.server.services import _next_scoped_id, utcnow
from cairn.server.state_models import (
    CoverageCell,
    CoverageSummary,
    Entity,
    EngagementPolicy,
    EntityRelation,
    Observation,
    ProjectPolicy,
    SeedCoverageItem,
    SystemState,
    UpdateCoverageRequest,
    UpsertEntityRequest,
)

COVERAGE_STATUSES = ("untested", "queued", "testing", "vulnerable", "not_vulnerable", "error")


def _entity_from_row(row: sqlite3.Row) -> Entity:
    return Entity(
        id=row["id"],
        entity_type=row["entity_type"],
        name=row["name"],
        attributes=json.loads(row["attributes"]),
        confidence=row["confidence"],
        source_fact_id=row["source_fact_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _coverage_from_row(row: sqlite3.Row) -> CoverageCell:
    return CoverageCell(
        target_entity_id=row["target_entity_id"],
        technique=row["technique"],
        identity_id=row["identity_id"],
        status=row["status"],
        priority=row["priority"],
        worker_name=row["worker_name"],
        result_summary=row["result_summary"],
        source_fact_id=row["source_fact_id"],
        updated_at=row["updated_at"],
    )


def _observation_from_row(row: sqlite3.Row) -> Observation:
    return Observation(
        id=row["id"],
        worker_name=row["worker_name"],
        intent_id=row["intent_id"],
        raw_text=row["raw_text"],
        structured=json.loads(row["structured"]) if row["structured"] else None,
        innovations=json.loads(row["innovations"]) if row["innovations"] else None,
        processed_at=row["processed_at"],
        created_at=row["created_at"],
    )


def get_entity_or_404(conn: sqlite3.Connection, project_id: str, entity_id: str) -> Entity:
    row = conn.execute(
        "SELECT * FROM entities WHERE project_id = ? AND id = ?", (project_id, entity_id)
    ).fetchone()
    if row is None:
        raise HTTPException(404, f"Entity {entity_id} not found")
    return _entity_from_row(row)


def upsert_entity(
    conn: sqlite3.Connection, project_id: str, body: UpsertEntityRequest
) -> tuple[Entity, bool]:
    """Insert an entity or merge attributes into the existing one with the same type and name.

    Returns:
        The stored entity and whether it was newly created.
    """
    now = utcnow()
    row = conn.execute(
        "SELECT * FROM entities WHERE project_id = ? AND entity_type = ? AND name = ?",
        (project_id, body.entity_type, body.name),
    ).fetchone()
    if row is None:
        entity_id = _next_scoped_id(conn, "entity", "e", project_id)
        try:
            conn.execute(
                "INSERT INTO entities (id, project_id, entity_type, name, attributes, confidence,"
                " source_fact_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    entity_id,
                    project_id,
                    body.entity_type,
                    body.name,
                    json.dumps(body.attributes, sort_keys=True),
                    body.confidence,
                    body.source_fact_id,
                    now,
                    now,
                ),
            )
            return get_entity_or_404(conn, project_id, entity_id), True
        except sqlite3.IntegrityError:
            row = conn.execute(
                "SELECT * FROM entities WHERE project_id = ? AND entity_type = ? AND name = ?",
                (project_id, body.entity_type, body.name),
            ).fetchone()
            if row is None:
                raise

    merged: dict[str, Any] = json.loads(row["attributes"])
    merged.update(body.attributes)
    confidence = max(float(row["confidence"]), float(body.confidence))
    conn.execute(
        "UPDATE entities SET attributes = ?, confidence = ?,"
        " source_fact_id = COALESCE(?, source_fact_id), updated_at = ?"
        " WHERE project_id = ? AND id = ?",
        (
            json.dumps(merged, sort_keys=True),
            confidence,
            body.source_fact_id,
            now,
            project_id,
            row["id"],
        ),
    )
    return get_entity_or_404(conn, project_id, row["id"]), False


def create_relation(
    conn: sqlite3.Connection,
    project_id: str,
    from_entity_id: str,
    to_entity_id: str,
    relation_type: str,
) -> EntityRelation:
    get_entity_or_404(conn, project_id, from_entity_id)
    get_entity_or_404(conn, project_id, to_entity_id)
    conn.execute(
        "INSERT OR IGNORE INTO entity_relations"
        " (project_id, from_entity_id, to_entity_id, relation_type, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (project_id, from_entity_id, to_entity_id, relation_type, utcnow()),
    )
    row = conn.execute(
        "SELECT * FROM entity_relations WHERE project_id = ? AND from_entity_id = ?"
        " AND to_entity_id = ? AND relation_type = ?",
        (project_id, from_entity_id, to_entity_id, relation_type),
    ).fetchone()
    return EntityRelation(
        from_entity_id=row["from_entity_id"],
        to_entity_id=row["to_entity_id"],
        relation_type=row["relation_type"],
        created_at=row["created_at"],
    )


def seed_coverage(
    conn: sqlite3.Connection, project_id: str, cells: list[SeedCoverageItem]
) -> list[CoverageCell]:
    """Add untested cells; cells that already exist keep their status."""
    now = utcnow()
    for cell in cells:
        get_entity_or_404(conn, project_id, cell.target_entity_id)
        conn.execute(
            "INSERT OR IGNORE INTO coverage_cells"
            " (project_id, target_entity_id, technique, identity_id, status, priority, updated_at)"
            " VALUES (?, ?, ?, ?, 'untested', ?, ?)",
            (project_id, cell.target_entity_id, cell.technique, cell.identity_id, cell.priority, now),
        )
    return [
        get_coverage_cell(conn, project_id, c.target_entity_id, c.technique, c.identity_id)
        for c in cells
    ]


def get_coverage_cell(
    conn: sqlite3.Connection,
    project_id: str,
    target_entity_id: str,
    technique: str,
    identity_id: str = "anonymous",
) -> CoverageCell:
    row = conn.execute(
        "SELECT * FROM coverage_cells WHERE project_id = ? AND target_entity_id = ?"
        " AND technique = ? AND identity_id = ?",
        (project_id, target_entity_id, technique, identity_id),
    ).fetchone()
    if row is None:
        raise HTTPException(
            404, f"Coverage cell {target_entity_id}/{technique}/{identity_id} not found"
        )
    return _coverage_from_row(row)


def _is_monotonic_downgrade(previous: str, incoming: str) -> bool:
    """Prevent conclusive coverage verdicts from being downgraded by concurrent/stale writes."""
    if previous == "vulnerable" and incoming != "vulnerable":
        return True
    if previous == "not_vulnerable" and incoming not in ("vulnerable", "not_vulnerable"):
        return True
    return False


def update_coverage(
    conn: sqlite3.Connection,
    project_id: str,
    target_entity_id: str,
    technique: str,
    body: UpdateCoverageRequest,
) -> CoverageCell:
    get_entity_or_404(conn, project_id, target_entity_id)
    now = utcnow()
    existing = conn.execute(
        "SELECT * FROM coverage_cells WHERE project_id = ? AND target_entity_id = ?"
        " AND technique = ? AND identity_id = ?",
        (project_id, target_entity_id, technique, body.identity_id),
    ).fetchone()
    if existing is not None and _is_monotonic_downgrade(existing["status"], body.status):
        return _coverage_from_row(existing)
    conn.execute(
        "INSERT INTO coverage_cells (project_id, target_entity_id, technique, identity_id, status,"
        " priority, worker_name, result_summary, source_fact_id, updated_at)"
        " VALUES (?, ?, ?, ?, ?, COALESCE(?, 0.5), ?, ?, ?, ?)"
        " ON CONFLICT (project_id, target_entity_id, technique, identity_id) DO UPDATE SET"
        " status = excluded.status,"
        " priority = COALESCE(?, coverage_cells.priority),"
        " worker_name = COALESCE(excluded.worker_name, coverage_cells.worker_name),"
        " result_summary = COALESCE(excluded.result_summary, coverage_cells.result_summary),"
        " source_fact_id = COALESCE(excluded.source_fact_id, coverage_cells.source_fact_id),"
        " updated_at = excluded.updated_at"
        " WHERE NOT ("
        "   (coverage_cells.status = 'vulnerable' AND excluded.status != 'vulnerable')"
        "   OR (coverage_cells.status = 'not_vulnerable' AND excluded.status NOT IN ('vulnerable', 'not_vulnerable'))"
        " )",
        (
            project_id,
            target_entity_id,
            technique,
            body.identity_id,
            body.status,
            body.priority,
            body.worker_name,
            body.result_summary,
            body.source_fact_id,
            now,
            body.priority,
        ),
    )
    return get_coverage_cell(conn, project_id, target_entity_id, technique, body.identity_id)


def get_system_state(conn: sqlite3.Connection, project_id: str) -> SystemState:
    entities = conn.execute(
        "SELECT * FROM entities WHERE project_id = ? ORDER BY created_at, id", (project_id,)
    ).fetchall()
    relations = conn.execute(
        "SELECT * FROM entity_relations WHERE project_id = ? ORDER BY created_at", (project_id,)
    ).fetchall()
    coverage = conn.execute(
        "SELECT * FROM coverage_cells WHERE project_id = ? ORDER BY target_entity_id, technique, identity_id",
        (project_id,),
    ).fetchall()
    return SystemState(
        entities=[_entity_from_row(row) for row in entities],
        relations=[
            EntityRelation(
                from_entity_id=row["from_entity_id"],
                to_entity_id=row["to_entity_id"],
                relation_type=row["relation_type"],
                created_at=row["created_at"],
            )
            for row in relations
        ],
        coverage=[_coverage_from_row(row) for row in coverage],
    )


def get_coverage_summary(conn: sqlite3.Connection, project_id: str) -> CoverageSummary:
    counts = dict.fromkeys(COVERAGE_STATUSES, 0)
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM coverage_cells WHERE project_id = ? GROUP BY status",
        (project_id,),
    ).fetchall()
    for row in rows:
        counts[row["status"]] = row["n"]
    return CoverageSummary(total=sum(counts.values()), **counts)


def get_coverage_gaps(conn: sqlite3.Connection, project_id: str, limit: int) -> list[CoverageCell]:
    rows = conn.execute(
        "SELECT * FROM coverage_cells WHERE project_id = ? AND status = 'untested'"
        " ORDER BY priority DESC, updated_at, target_entity_id, technique, identity_id LIMIT ?",
        (project_id, limit),
    ).fetchall()
    return [_coverage_from_row(row) for row in rows]


def store_observation(
    conn: sqlite3.Connection,
    project_id: str,
    worker_name: str,
    intent_id: str | None,
    raw_text: str,
) -> Observation:
    observation_id = _next_scoped_id(conn, "observation", "o", project_id)
    conn.execute(
        "INSERT INTO observations (id, project_id, worker_name, intent_id, raw_text, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (observation_id, project_id, worker_name, intent_id, raw_text, utcnow()),
    )
    return get_observation_or_404(conn, project_id, observation_id)


def get_observation_or_404(
    conn: sqlite3.Connection, project_id: str, observation_id: str
) -> Observation:
    row = conn.execute(
        "SELECT * FROM observations WHERE project_id = ? AND id = ?",
        (project_id, observation_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, f"Observation {observation_id} not found")
    return _observation_from_row(row)


def mark_observation_processed(
    conn: sqlite3.Connection,
    project_id: str,
    observation_id: str,
    structured: dict[str, Any],
    innovations: list[dict[str, Any]],
) -> Observation:
    get_observation_or_404(conn, project_id, observation_id)
    conn.execute(
        "UPDATE observations SET structured = ?, innovations = ?, processed_at = ?"
        " WHERE project_id = ? AND id = ?",
        (json.dumps(structured), json.dumps(innovations), utcnow(), project_id, observation_id),
    )
    return get_observation_or_404(conn, project_id, observation_id)


def get_policy(conn: sqlite3.Connection, project_id: str) -> ProjectPolicy:
    row = conn.execute(
        "SELECT policy, updated_at FROM project_policies WHERE project_id = ?", (project_id,)
    ).fetchone()
    if row is None:
        return ProjectPolicy(policy=EngagementPolicy())
    return ProjectPolicy(
        policy=EngagementPolicy.model_validate_json(row["policy"]), updated_at=row["updated_at"]
    )


def put_policy(
    conn: sqlite3.Connection, project_id: str, policy: EngagementPolicy
) -> ProjectPolicy:
    conn.execute(
        "INSERT INTO project_policies (project_id, policy, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT (project_id) DO UPDATE SET policy = excluded.policy,"
        " updated_at = excluded.updated_at",
        (project_id, policy.model_dump_json(), utcnow()),
    )
    return get_policy(conn, project_id)


def recent_observations(conn: sqlite3.Connection, project_id: str, limit: int) -> list[Observation]:
    rows = conn.execute(
        "SELECT * FROM observations WHERE project_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
        (project_id, limit),
    ).fetchall()
    return [_observation_from_row(row) for row in rows]
