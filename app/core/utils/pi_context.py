"""Pure PI child-process context, shared by pretasks and the single agent."""

import json
from pathlib import Path


def selected_name(options, key):
    value = options.get(key, "") if isinstance(options, dict) else ""
    if isinstance(value, dict):
        value = value.get("value", "")
    return str(value or "").strip()


def build_pi_environment(interface, controller, resource, *, client_version,
                         language="", maafw_version=""):
    def selected(section, name):
        for entry in interface.get(section, []):
            if isinstance(entry, dict) and entry.get("name") == name:
                return json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        return "{}"

    return {
        "PI_INTERFACE_VERSION": "v2.10.1",
        "PI_CLIENT_NAME": "MAH",
        "PI_CLIENT_VERSION": str(client_version),
        "PI_CLIENT_LANGUAGE": str(language or ""),
        "PI_CLIENT_MAAFW_VERSION": str(maafw_version or ""),
        "PI_VERSION": str(interface.get("version", "")),
        "PI_CONTROLLER": selected("controller", selected_name(controller, "controller_type")),
        "PI_RESOURCE": selected("resource", selected_name(resource, "resource")),
    }


def resolve_process_executable(executable, project_dir, *, relative_to_project=False):
    """Expand PROJECT_DIR; preserve bare agent commands for PATH lookup."""
    raw = str(executable).replace("{PROJECT_DIR}", str(project_dir))
    path = Path(raw)
    if not path.is_absolute() and (relative_to_project or "/" in raw or "\\" in raw):
        path = Path(project_dir) / path
        return str(path.resolve())
    return str(path)
