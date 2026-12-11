from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Technique:
    id: str
    name: str
    category: str
    entity_types: frozenset[str]
    weight: float
    guidance: str


def _t(
    technique_id: str, name: str, entity_types: set[str], weight: float, guidance: str
) -> Technique:
    category = technique_id.split("/", 1)[0]
    return Technique(technique_id, name, category, frozenset(entity_types), weight, guidance)


TECHNIQUES: tuple[Technique, ...] = (
    _t("recon/host_discovery", "Host discovery", {"network"}, 0.9,
       "Identify live hosts in the range."),
    _t("recon/port_scan", "Port scan", {"host"}, 0.9,
       "Enumerate open TCP ports and report each as a service entity."),
    _t("recon/subdomain_enum", "Subdomain enumeration", {"domain"}, 0.8,
       "Enumerate subdomains and report each resolvable one as a domain or host entity."),
    _t("recon/service_version", "Service fingerprint", {"service"}, 0.8,
       "Identify product and version of the service."),
    _t("web/content_discovery", "Content discovery", {"service", "endpoint"}, 0.7,
       "Discover reachable paths and report each as an endpoint entity."),
    _t("vuln/known_cve", "Known vulnerability check", {"service"}, 0.7,
       "Check the fingerprinted version against known vulnerabilities."),
    _t("auth/default_credentials", "Default credentials", {"service", "endpoint"}, 0.6,
       "Check for vendor default or trivially weak credentials."),
    _t("web/authz_bypass", "Authorization bypass", {"endpoint"}, 0.7,
       "Test access control under each known identity, not only anonymous."),
    _t("web/sqli", "SQL injection", {"endpoint"}, 0.6,
       "Test each parameter for SQL injection."),
    _t("web/command_injection", "Command injection", {"endpoint"}, 0.6,
       "Test parameters for OS command injection."),
    _t("web/path_traversal", "Path traversal", {"endpoint"}, 0.5,
       "Test file-path parameters for traversal."),
    _t("web/ssrf", "Server-side request forgery", {"endpoint"}, 0.5,
       "Test URL-taking parameters for SSRF."),
    _t("web/xss", "Cross-site scripting", {"endpoint"}, 0.4,
       "Test reflected and stored input for script injection."),
    _t("auth/credential_reuse", "Credential reuse", {"credential"}, 0.8,
       "Try the credential against other known services."),
    _t("exploit/verify_and_extract", "Verify and escalate finding", {"endpoint", "service"}, 0.95,
       "Verify exploitability of the confirmed vulnerability and extract any accessible credentials, data, or follow-on pivot targets."),
)

TECHNIQUE_REGISTRY: dict[str, Technique] = {technique.id: technique for technique in TECHNIQUES}

# Techniques seeded automatically on newly discovered entities (exploit/* is seeded dynamically on findings).
INITIAL_TECHNIQUES: tuple[Technique, ...] = tuple(
    t for t in TECHNIQUES if t.category != "exploit"
)

# Endpoint techniques whose results are conditional on the active identity/role.
IDENTITY_SCOPED_TECHNIQUES: frozenset[str] = frozenset({
    "web/authz_bypass",
    "web/content_discovery",
    "web/sqli",
    "web/command_injection",
    "web/path_traversal",
    "web/ssrf",
    "web/xss",
})

# Confirmed vulnerability techniques that trigger a high-priority follow-on verification/chaining cell.
CHAINING_TRIGGERS: dict[str, tuple[str, ...]] = {
    "web/sqli": ("exploit/verify_and_extract",),
    "web/command_injection": ("exploit/verify_and_extract",),
    "web/path_traversal": ("exploit/verify_and_extract",),
    "web/ssrf": ("exploit/verify_and_extract",),
    "web/authz_bypass": ("exploit/verify_and_extract",),
    "vuln/known_cve": ("exploit/verify_and_extract",),
    "auth/default_credentials": ("exploit/verify_and_extract",),
}


def applicable_techniques(entity_type: str) -> list[Technique]:
    return [technique for technique in INITIAL_TECHNIQUES if entity_type in technique.entity_types]


def coverage_seed(
    entity_id: str,
    entity_type: str,
    confidence: float,
    *,
    identity_id: str = "anonymous",
) -> list[dict[str, object]]:
    """Untested coverage cells for a newly discovered entity, weighted by entity confidence."""
    return [
        {
            "target_entity_id": entity_id,
            "technique": technique.id,
            "identity_id": identity_id,
            "priority": round(technique.weight * confidence, 4),
        }
        for technique in applicable_techniques(entity_type)
    ]


def authenticated_coverage_seed(
    endpoint_entity_id: str,
    identity_id: str,
    confidence: float = 1.0,
) -> list[dict[str, object]]:
    """Untested identity-scoped endpoint cells to probe under a newly discovered credential."""
    return [
        {
            "target_entity_id": endpoint_entity_id,
            "technique": technique.id,
            "identity_id": identity_id,
            "priority": round(technique.weight * confidence, 4),
        }
        for technique in INITIAL_TECHNIQUES
        if technique.id in IDENTITY_SCOPED_TECHNIQUES
    ]


def chaining_seed(
    entity_id: str,
    technique_id: str,
    *,
    identity_id: str = "anonymous",
) -> list[dict[str, object]]:
    """Follow-on verification/escalation cells triggered when a vulnerability is confirmed."""
    follow_ons = CHAINING_TRIGGERS.get(technique_id, ())
    cells: list[dict[str, object]] = []
    for next_id in follow_ons:
        technique = TECHNIQUE_REGISTRY.get(next_id)
        if technique is None:
            continue
        cells.append(
            {
                "target_entity_id": entity_id,
                "technique": technique.id,
                "identity_id": identity_id,
                "priority": round(technique.weight, 4),
            }
        )
    return cells
