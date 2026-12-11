from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EntityType = Literal["host", "service", "endpoint", "credential", "domain", "network"]
CoverageStatus = Literal["untested", "queued", "testing", "vulnerable", "not_vulnerable", "error"]


class Entity(BaseModel):
    id: str
    entity_type: EntityType
    name: str
    attributes: dict[str, Any] = Field(default_factory=dict)
    confidence: float = 1.0
    source_fact_id: str | None = None
    created_at: str
    updated_at: str


class EntityRelation(BaseModel):
    from_entity_id: str
    to_entity_id: str
    relation_type: str
    created_at: str


class CoverageCell(BaseModel):
    target_entity_id: str
    technique: str
    identity_id: str = "anonymous"
    status: CoverageStatus
    priority: float = 0.5
    worker_name: str | None = None
    result_summary: str | None = None
    source_fact_id: str | None = None
    updated_at: str


class Observation(BaseModel):
    id: str
    worker_name: str
    intent_id: str | None = None
    raw_text: str
    structured: dict[str, Any] | None = None
    innovations: list[dict[str, Any]] | None = None
    processed_at: str | None = None
    created_at: str


class SystemState(BaseModel):
    entities: list[Entity]
    relations: list[EntityRelation]
    coverage: list[CoverageCell]


class CoverageSummary(BaseModel):
    total: int
    untested: int
    queued: int
    testing: int
    vulnerable: int
    not_vulnerable: int
    error: int

    @property
    def explored_ratio(self) -> float:
        """Share of cells probed to a conclusive outcome (excluding errored attempts)."""
        if self.total == 0:
            return 0.0
        return (self.vulnerable + self.not_vulnerable) / self.total


class EngagementPolicy(BaseModel):
    """Outer-loop controls the Controller reads before every planning round."""

    model_config = ConfigDict(extra="forbid")

    allowed_categories: list[str] | None = None
    blocked_techniques: list[str] = Field(default_factory=list)
    scope: list[str] = Field(default_factory=list)
    weights: dict[str, Annotated[float, Field(ge=0.0)]] = Field(default_factory=dict)
    coverage_threshold: float | None = Field(default=None, gt=0.0, le=1.0)


class ProjectPolicy(BaseModel):
    policy: EngagementPolicy
    updated_at: str | None = None


class Dashboard(BaseModel):
    state: SystemState
    summary: CoverageSummary
    policy: ProjectPolicy
    recent_observations: list[Observation]


class UpsertEntityRequest(BaseModel):
    entity_type: EntityType
    name: str = Field(min_length=1)
    attributes: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source_fact_id: str | None = None


class UpsertEntityResponse(BaseModel):
    entity: Entity
    created: bool


class SeedCoverageItem(BaseModel):
    target_entity_id: str
    technique: str = Field(min_length=1)
    identity_id: str = Field(default="anonymous", min_length=1)
    priority: float = Field(default=0.5, ge=0.0, le=1.0)


class SeedCoverageRequest(BaseModel):
    cells: list[SeedCoverageItem]


class CreateRelationRequest(BaseModel):
    from_entity_id: str
    to_entity_id: str
    relation_type: str = Field(min_length=1)


class UpdateCoverageRequest(BaseModel):
    status: CoverageStatus
    identity_id: str = Field(default="anonymous", min_length=1)
    priority: float | None = Field(default=None, ge=0.0, le=1.0)
    worker_name: str | None = None
    result_summary: str | None = None
    source_fact_id: str | None = None


class CreateObservationRequest(BaseModel):
    worker_name: str
    intent_id: str | None = None
    raw_text: str


class ProcessObservationRequest(BaseModel):
    structured: dict[str, Any]
    innovations: list[dict[str, Any]]
