"""Apply only alternate-discovery fields to a saved report."""
from apps.api.bom_discovery_identity import identity

FIELDS = (
    "Has Alternates", "Alternate Count", "Alternate Search Status", "discovery_status",
    "Alternative Part Numbers", "Alternate Candidates", "alternate_candidates",
)


def apply_patches(report, patches, metadata):
    for part in report.get("parts") or []:
        if not isinstance(part, dict):
            continue
        patch = patches.get(identity(part))
        if patch:
            for field in FIELDS:
                if field in patch:
                    part[field] = patch[field]
            part["alternate_discovery_state"] = "checked"
    report["alternate_discovery"] = dict(metadata)
    if "supplier_pipeline" in metadata:
        report["supplier_pipeline"] = metadata["supplier_pipeline"]
        report["alternate_discovery"].pop("supplier_pipeline", None)
    return report
