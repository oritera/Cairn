from fastapi import APIRouter, Query

from cairn.server.db import get_conn
from cairn.server.services import get_project_or_404
from cairn.server.state_models import (
    CoverageCell,
    CoverageSummary,
    CreateObservationRequest,
    CreateRelationRequest,
    Dashboard,
    EngagementPolicy,
    EntityRelation,
    Observation,
    ProcessObservationRequest,
    ProjectPolicy,
    SeedCoverageRequest,
    SystemState,
    UpdateCoverageRequest,
    UpsertEntityRequest,
    UpsertEntityResponse,
)
from cairn.server.state_services import (
    create_relation,
    get_coverage_gaps,
    get_coverage_summary,
    get_policy,
    get_system_state,
    mark_observation_processed,
    put_policy,
    recent_observations,
    seed_coverage,
    store_observation,
    update_coverage,
    upsert_entity,
)

router = APIRouter(prefix="/projects/{project_id}/state", tags=["state"])


@router.get("", response_model=SystemState)
def read_state(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        return get_system_state(conn, project_id)


@router.get("/dashboard", response_model=Dashboard)
def read_dashboard(project_id: str, observations: int = Query(default=10, ge=0, le=100)):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        return Dashboard(
            state=get_system_state(conn, project_id),
            summary=get_coverage_summary(conn, project_id),
            policy=get_policy(conn, project_id),
            recent_observations=recent_observations(conn, project_id, observations),
        )


@router.get("/policy", response_model=ProjectPolicy)
def read_policy(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        return get_policy(conn, project_id)


@router.put("/policy", response_model=ProjectPolicy)
def write_policy(project_id: str, body: EngagementPolicy):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        return put_policy(conn, project_id, body)


@router.post("/entities", response_model=UpsertEntityResponse)
def write_entity(project_id: str, body: UpsertEntityRequest):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        entity, created = upsert_entity(conn, project_id, body)
        return UpsertEntityResponse(entity=entity, created=created)


@router.post("/relations", response_model=EntityRelation, status_code=201)
def write_relation(project_id: str, body: CreateRelationRequest):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        return create_relation(
            conn, project_id, body.from_entity_id, body.to_entity_id, body.relation_type
        )


@router.get("/coverage", response_model=CoverageSummary)
def read_coverage_summary(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        return get_coverage_summary(conn, project_id)


@router.get("/coverage/gaps", response_model=list[CoverageCell])
def read_coverage_gaps(project_id: str, limit: int = Query(default=20, ge=1, le=500)):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        return get_coverage_gaps(conn, project_id, limit)


@router.post("/coverage/seed", response_model=list[CoverageCell])
def write_coverage_seed(project_id: str, body: SeedCoverageRequest):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        return seed_coverage(conn, project_id, body.cells)


@router.put("/coverage/{target_entity_id}/{technique:path}", response_model=CoverageCell)
def write_coverage(
    project_id: str, target_entity_id: str, technique: str, body: UpdateCoverageRequest
):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        return update_coverage(conn, project_id, target_entity_id, technique, body)


@router.post("/observations", response_model=Observation, status_code=201)
def write_observation(project_id: str, body: CreateObservationRequest):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        return store_observation(
            conn, project_id, body.worker_name, body.intent_id, body.raw_text
        )


@router.post("/observations/{observation_id}/processed", response_model=Observation)
def write_observation_processed(
    project_id: str, observation_id: str, body: ProcessObservationRequest
):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        return mark_observation_processed(
            conn, project_id, observation_id, body.structured, body.innovations
        )
