from __future__ import annotations

import logging
from dataclasses import dataclass, field

from cairn.dispatcher.controller.techniques import (
    authenticated_coverage_seed,
    chaining_seed,
    coverage_seed,
)
from cairn.dispatcher.observer.extractor import EntityKey, ExtractedObservation, extract_observation
from cairn.dispatcher.observer.innovator import Innovation, detect_innovations
from cairn.dispatcher.protocol.client import CairnClient

LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class ObservationResult:
    observation_id: str
    extracted: ExtractedObservation
    innovations: list[Innovation]
    suppressed: list[str]
    new_entity_ids: list[str] = field(default_factory=list)


def process_worker_output(
    client: CairnClient,
    project_id: str,
    worker_name: str,
    raw_text: str,
    *,
    intent_id: str | None = None,
    fact_id: str | None = None,
    default_target_id: str | None = None,
    default_identity_id: str = "anonymous",
) -> ObservationResult:
    """Run the Observer: store raw output, extract, keep innovations, update System State."""
    observation = client.store_observation(project_id, worker_name, intent_id, raw_text)
    extracted = extract_observation(raw_text)
    state = client.get_system_state(project_id)
    report = detect_innovations(
        extracted,
        state,
        default_target_id=default_target_id,
        default_identity_id=default_identity_id,
    )
    ids_by_key: dict[EntityKey, str] = {(e.entity_type, e.name): e.id for e in state.entities}

    result = ObservationResult(observation.id, extracted, report.innovations, report.suppressed)
    for innovation in report.innovations:
        _apply(
            client,
            project_id,
            worker_name,
            fact_id,
            innovation,
            ids_by_key,
            result,
        )

    structured = extracted.to_dict()
    structured["suppressed"] = report.suppressed
    client.mark_observation_processed(
        project_id, observation.id, structured, [i.to_dict() for i in report.innovations]
    )
    LOG.info(
        "observer processed project=%s observation=%s innovations=%s suppressed=%s new_entities=%s",
        project_id,
        observation.id,
        len(report.innovations),
        len(report.suppressed),
        len(result.new_entity_ids),
    )
    return result


def _apply(
    client: CairnClient,
    project_id: str,
    worker_name: str,
    fact_id: str | None,
    innovation: Innovation,
    ids_by_key: dict[EntityKey, str],
    result: ObservationResult,
) -> None:
    if innovation.kind in ("new_entity", "attribute_update"):
        assert innovation.entity_key is not None
        entity_type, name = innovation.entity_key
        confidence = float(innovation.details["confidence"])
        entity, created = client.upsert_entity(
            project_id,
            entity_type,
            name,
            innovation.details["attributes"],
            confidence=confidence,
            source_fact_id=fact_id,
        )
        ids_by_key[innovation.entity_key] = entity.id
        innovation.entity_id = entity.id
        if created:
            result.new_entity_ids.append(entity.id)
            seed = coverage_seed(entity.id, entity_type, confidence)
            if entity_type in ("endpoint", "credential"):
                latest = client.get_system_state(project_id)
                if entity_type == "endpoint":
                    for other in latest.entities:
                        if other.entity_type == "credential":
                            seed.extend(authenticated_coverage_seed(entity.id, other.id, confidence))
                else:
                    for other in latest.entities:
                        if other.entity_type == "endpoint":
                            seed.extend(authenticated_coverage_seed(other.id, entity.id, confidence))
            if seed:
                client.seed_coverage(project_id, seed)
        return
    if innovation.kind == "new_relation":
        source = ids_by_key[tuple(innovation.details["from"])]
        target = ids_by_key[tuple(innovation.details["to"])]
        client.create_relation(project_id, source, target, innovation.details["relation_type"])
        return
    entity_id = innovation.entity_id
    if entity_id is None:
        assert innovation.entity_key is not None
        entity_id = ids_by_key[innovation.entity_key]
        innovation.entity_id = entity_id
    identity_id = str(innovation.details.get("identity_id") or "anonymous")
    client.update_coverage(
        project_id,
        entity_id,
        innovation.details["technique"],
        innovation.details["status"],
        identity_id=identity_id,
        worker_name=worker_name,
        result_summary=innovation.details["details"] or None,
        source_fact_id=fact_id,
    )
    if innovation.kind == "new_vulnerability":
        follow_ons = chaining_seed(entity_id, innovation.details["technique"], identity_id=identity_id)
        if follow_ons:
            client.seed_coverage(project_id, follow_ons)
