"""Read explicit supplier lifecycle labels from scalar or enum payloads."""


def lifecycle_label(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("StatusName", "Status", "Name", "Label", "Description", "Text", "Value"):
            label = lifecycle_label(value.get(key))
            if label:
                return label
    if isinstance(value, (list, tuple)):
        for item in value:
            label = lifecycle_label(item)
            if label:
                return label
    return ""
