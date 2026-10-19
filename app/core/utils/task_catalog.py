"""Pure catalog metadata for task selection and preset initialization."""

from copy import deepcopy


DEFAULT_GROUP = "__default_group__"


def task_groups(task_definition):
    raw = task_definition.get("group", [])
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raw = []
    groups = list(dict.fromkeys(value.strip() for value in raw if isinstance(value, str) and value.strip()))
    return groups or [DEFAULT_GROUP]


def grouped_task_catalog(interface, task_names):
    """Return ordered (group metadata, task metadata) pairs without mutating PI."""
    available = dict.fromkeys(task_names)
    definitions = {}
    for task in interface.get("task", []):
        if isinstance(task, dict) and task.get("name") in available:
            definitions.setdefault(task["name"], task)
    for name in available:
        definitions.setdefault(name, {"name": name})
    groups = {}
    for group in interface.get("group", []):
        if isinstance(group, dict) and isinstance(group.get("name"), str) and group["name"].strip():
            groups.setdefault(group["name"].strip(), group)
    grouped = {}
    for task in definitions.values():
        for name in task_groups(task):
            groups.setdefault(name, {"name": name})
            grouped.setdefault(name, []).append(task)
    ordered = [name for name in groups if name != DEFAULT_GROUP]
    if DEFAULT_GROUP in grouped:
        ordered.append(DEFAULT_GROUP)
    return [(deepcopy(groups[name]), deepcopy(grouped[name])) for name in ordered if name in grouped]


def usable_presets(interface, *, include_default=False):
    raw = interface.get("preset", [])
    if not isinstance(raw, list):
        return []
    result = []
    for preset in raw:
        if not isinstance(preset, dict):
            continue
        name = preset.get("name")
        if not isinstance(name, str) or not name.strip() or not isinstance(preset.get("task"), list):
            continue
        if not include_default and name.strip().lower() == "default":
            continue
        result.append(preset)
    return result


def unique_config_name(base, used):
    base = str(base).strip() or "Config"
    if base not in used:
        return base
    index = 2
    while f"{base} ({index})" in used:
        index += 1
    return f"{base} ({index})"


def read_bundle_presets(interface_path):
    """Read another bundle's preset catalog without changing the active interface."""
    from pathlib import Path
    import jsonc

    path = Path(interface_path)
    with path.open("r", encoding="utf-8") as handle:
        interface = jsonc.load(handle)
    presets = list(usable_presets(interface, include_default=True))
    imports = interface.get("import", [])
    for item in imports if isinstance(imports, list) else []:
        if not isinstance(item, str) or not item.strip():
            continue
        imported_path = Path(item)
        if not imported_path.is_absolute():
            imported_path = path.parent / imported_path
        try:
            with imported_path.open("r", encoding="utf-8") as handle:
                imported = jsonc.load(handle)
        except (OSError, UnicodeDecodeError, jsonc.JSONDecodeError):
            # Match InterfaceManager: one unreadable import does not hide the main catalog.
            continue
        presets.extend(usable_presets(imported, include_default=True))
    return presets
