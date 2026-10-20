"""MFWCFG1 sharing and MXU import. Share codes contain no device settings."""
from __future__ import annotations

import base64
import json
import re
import zlib
from copy import deepcopy
from dataclasses import dataclass
from urllib.parse import unquote

MAGIC = "MFWCFG1:"
MAX_BYTES = 4 * 1024 * 1024


class ConfigShareError(ValueError):
    pass


@dataclass
class ConfigSharePayload:
    bundle: str
    resource_version: str
    tasks: list[dict]
    name: str = "Imported configuration"
    resource_name: str = ""


def resource_version(interface: dict) -> str:
    metadata = interface.get("metadata") or {}
    return str(metadata.get("resource_version") or interface.get("resource_version") or interface.get("version") or "")


def _inflate(encoded: str, raw=False) -> dict:
    try:
        compressed = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        decoder = zlib.decompressobj(-15 if raw else 15)
        decoded = decoder.decompress(compressed, MAX_BYTES + 1)
        if len(decoded) > MAX_BYTES or not decoder.eof or decoder.unused_data:
            raise ValueError("incomplete or oversized data")
        return json.loads(decoded)
    except (ValueError, zlib.error, UnicodeError) as exc:
        raise ConfigShareError("Invalid or oversized share code") from exc


def _child_names(name, definition):
    for case in definition.get("cases", []):
        children = case.get("option", [])
        if isinstance(children, str):
            children = [children]
        for index, child in enumerate(children):
            yield f"{name}_child_{case['name']}_{child}_{index}", child, case["name"]


def _mapped_children(name, payload, interface):
    """Accept flat children and upstream branches grouped by case, without overwriting."""
    declared = list(_child_names(name, interface.get("option", {}).get(name, {})))
    mapped = {}
    def add(key, value, case=None):
        matches = [(wire, child) for wire, child, owner in declared
                   if (case is None or case == owner) and key in (wire, child)]
        if not matches:
            raise ConfigShareError("Unavailable child option: " + str(key))
        for wire, child in matches:
            if wire in mapped and mapped[wire][1] != value:
                raise ConfigShareError("Conflicting children/branches: " + wire)
            mapped[wire] = (child, value)
    for field in ("children", "branches"):
        branches = payload.get(field, {})
        if not isinstance(branches, dict):
            raise ConfigShareError("Invalid child options: " + name)
        for key, value in branches.items():
            group_keys = {item for wire, child, case in declared if case == key for item in (wire, child)}
            flat_keys = {item for wire, child, _ in declared for item in (wire, child)}
            grouped = group_keys and (key not in flat_keys or isinstance(value, dict) and value and value.keys() <= group_keys)
            if grouped:
                if not isinstance(value, dict):
                    raise ConfigShareError("Invalid case branch: " + key)
                for child, nested in value.items():
                    add(child, nested, key)
            else:
                add(key, value)
    return mapped


def _input_payload(payload, definition):
    fields = {f["name"] for f in definition.get("inputs", [])}
    if fields and "value" not in payload and payload.keys() <= fields | {"hidden"}:
        return {"value": {key: value for key, value in payload.items() if key != "hidden"},
                **({"hidden": payload["hidden"]} if "hidden" in payload else {})}
    return payload


def scrub_options(tree: dict, interface: dict) -> dict:
    """Inspect every branch and binding bucket; remove plaintext and sealed secrets."""
    definitions = interface.get("option", {})
    def option(name, payload):
        if isinstance(payload, list):
            return [option(name, item) for item in payload]
        if not isinstance(payload, dict):
            return deepcopy(payload)
        definition = definitions.get(name, {})
        payload = _input_payload(payload, definition)
        result = deepcopy(payload)
        fields = {f.get("name") for f in definition.get("inputs", [])
                  if f.get("password") or f.get("secret") or f.get("type") == "password"}
        fields.update(payload.get("secretFields", []))
        fields.update(payload.get("secret_fields", []))
        for key in ("sealed", "encryptedValues", "encrypted_values"):
            if isinstance(result.get(key), dict):
                fields.update(result[key])
            result.pop(key, None)
        if isinstance(result.get("value"), dict):
            result["value"] = {k: "" if k in fields or isinstance(v, dict) and any(s in v for s in ("__secret__", "ciphertext", "encrypted")) else v
                               for k, v in result["value"].items()}
            for field in fields & {item.get("name") for item in definition.get("inputs", [])}:
                result["value"][field] = ""
        if "children" in result or "branches" in result:
            result["children"] = {key: option(child, value)
                                  for key, (child, value) in _mapped_children(name, result, interface).items()}
            result.pop("branches", None)
        for key in result.keys() & definitions.keys():
            if key not in ("value", "children", "branches"):
                result[key] = option(key, result[key])
        return result
    result = {name: option(name, value) for name, value in tree.items() if name != "_binding_active"}
    if "_binding_active" in tree:
        result["_binding_active"] = {name: option(name, {"value": value}).get("value")
                                     for name, value in tree["_binding_active"].items()}
    return result


def extract_shareable_tasks(config, interface: dict) -> list[dict]:
    tasks = []
    definitions = {task["name"]: task for task in interface.get("task", [])}
    for task in config.tasks:
        if task.is_base_task():
            continue
        if task.name not in definitions or getattr(task, "task_source", "resource") != "resource" or getattr(task, "builtin_key", None):
            raise ConfigShareError("Unavailable task: " + task.name)
        tasks.append({"name": task.name, "is_checked": task.is_checked,
                      "task_option": normalize_import_options(task.task_option, definitions[task.name], interface)})
    return tasks


def encode_config_tasks(config, *, bundle: str, resource_version: str, interface: dict) -> str:
    if not bundle.strip():
        raise ConfigShareError("Missing resource identity")
    resource_name = next((t.task_option.get("resource", "") for t in config.tasks if t.name == "Resource"), "")
    payload = {"v": 1, "bundle": bundle, "resource_version": resource_version,
               "name": config.name, "resource_name": resource_name,
               "tasks": extract_shareable_tasks(config, interface)}
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > MAX_BYTES:
        raise ConfigShareError("Configuration exceeds 4 MiB")
    return MAGIC + base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode()


def decode_share_payload(text: str) -> ConfigSharePayload:
    text = text.strip()
    if len(text.encode()) > MAX_BYTES or not text.startswith(MAGIC):
        raise ConfigShareError("Invalid share code")
    payload = _inflate(text[len(MAGIC):])
    if not isinstance(payload, dict) or type(payload.get("v")) is not int or payload["v"] != 1:
        raise ConfigShareError("Unsupported share version")
    if not isinstance(payload.get("bundle"), str) or not payload["bundle"].strip():
        raise ConfigShareError("Missing resource identity")
    tasks = payload.get("tasks")
    if not isinstance(tasks, list):
        raise ConfigShareError("Invalid task list")
    for task in tasks:
        if (not isinstance(task, dict) or not isinstance(task.get("name"), str) or not task["name"].strip()
                or not isinstance(task.get("task_option", {}), dict)
                or not isinstance(task.get("is_checked", True), bool)):
            raise ConfigShareError("Invalid task entry")
    return ConfigSharePayload(payload["bundle"], str(payload.get("resource_version") or ""), tasks,
                              str(payload.get("name") or "Imported configuration"), str(payload.get("resource_name") or ""))


def validate_share_for_import(payload, *, target_bundle, target_resource_version, aliases=(), resource_names=()):
    if payload.bundle not in {target_bundle, *aliases}:
        raise ConfigShareError(f"Resource mismatch: {payload.bundle} / {target_bundle}")
    if payload.resource_name and payload.resource_name not in resource_names:
        raise ConfigShareError(f"Resource selection unavailable: {payload.resource_name}")
    if payload.resource_version != target_resource_version:
        return payload.resource_version, target_resource_version
    return None


def validate_tasks(payload: ConfigSharePayload, interface: dict) -> None:
    known = {task["name"] for task in interface.get("task", [])
             if task.get("task_source", "resource") == "resource" and not task.get("builtin_key")}
    problems = []
    for task in payload.tasks:
        if not isinstance(task.get("is_checked", True), bool) or not isinstance(task.get("task_option", {}), dict):
            raise ConfigShareError("Invalid task entry: " + str(task.get("name", "")))
        if task["name"] not in known or task.get("task_source", "resource") != "resource" or task.get("builtin_key"):
            problems.append(task["name"])
    if problems:
        raise ConfigShareError("Unavailable tasks: " + ", ".join(problems))
    definitions = {task["name"]: task for task in interface.get("task", [])}
    for task in payload.tasks:
        normalize_import_options(task.get("task_option", {}), definitions[task["name"]], interface)


def normalize_import_options(tree: dict, task: dict, interface: dict) -> dict:
    definitions = interface.get("option", {})
    roots = task.get("option", [])
    targets = {}
    for source in roots:
        declared = definitions.get(source, {}).get("binding", [])
        declared = [declared] if isinstance(declared, str) else declared
        matched = [target for target in declared if target in roots]
        if len(matched) > 1:
            raise ConfigShareError("Ambiguous binding: " + source)
        if matched:
            targets[source] = matched[0]
    def normalize(name, payload, allow_array=False, path=()):
        if name in path:
            raise ConfigShareError("Cyclic option: " + name)
        if isinstance(payload, list):
            if not allow_array or not payload:
                raise ConfigShareError("Unsupported option array: " + name)
            entries = [normalize(name, entry, path=path) for entry in payload]
            fields = definitions.get(name, {}).get("inputs", [])
            if any(field.get("password") or field.get("secret") or field.get("type") == "password" for field in fields) or any(
                entry.get(key) for entry in entries for key in ("secretFields", "secret_fields", "sealed", "encryptedValues", "encrypted_values")
            ) or any(isinstance(value, dict) and any(key in value for key in ("__secret__", "ciphertext", "encrypted"))
                     for entry in entries if isinstance(entry.get("value"), dict) for value in entry["value"].values()):
                raise ConfigShareError("Password cannot be a binding key: " + name)
            keys = [json.dumps(entry.get("value"), sort_keys=True) for entry in entries]
            if len(keys) != len(set(keys)):
                raise ConfigShareError("Duplicate binding key: " + name)
            return entries
        if name not in definitions:
            raise ConfigShareError("Unavailable option: " + name)
        if not isinstance(payload, dict):
            raise ConfigShareError("Invalid option: " + name)
        definition = definitions[name]
        kind = definition.get("type", "input" if definition.get("inputs") else "select")
        if kind not in ("input", "select", "switch", "checkbox", "show"):
            raise ConfigShareError("Unsupported option type: " + name + " (" + kind + ")")
        result = deepcopy(_input_payload(payload, definition))
        if "children" in result or "branches" in result:
            result["children"] = {key: normalize(child, value, path=(*path, name))
                                  for key, (child, value) in _mapped_children(name, result, interface).items()}
            result.pop("branches", None)
        for key in result.keys() - {"value", "children", "hidden", "secretFields", "secret_fields", "sealed", "encryptedValues", "encrypted_values"}:
            if targets.get(key) != name:
                raise ConfigShareError("Unsupported option data: " + key)
            result[key] = normalize(key, result[key], path=(*path, name))
        value = result.get("value")
        if value is not None:
            if definition.get("inputs"):
                fields = {field["name"] for field in definition["inputs"]}
                if not isinstance(value, dict) or not value.keys() <= fields:
                    raise ConfigShareError("Invalid input fields: " + name)
                if any(isinstance(v, (list, dict)) and not (isinstance(v, dict) and any(k in v for k in ("__secret__", "ciphertext", "encrypted"))) for v in value.values()):
                    raise ConfigShareError("Invalid input value: " + name)
            elif kind == "checkbox":
                choices = {case["name"] for case in definition.get("cases", [])}
                if not isinstance(value, list) or any(not isinstance(v, str) or v not in choices for v in value) or len(value) != len(set(value)):
                    raise ConfigShareError("Invalid checkbox cases: " + name)
            elif kind in ("select", "switch") and value not in [case["name"] for case in definition.get("cases", [])]:
                raise ConfigShareError("Unavailable case: " + name)
        return result
    result = {}
    for name, payload in tree.items():
        if name in ("_speedrun_config", "_binding_active"):
            if not isinstance(payload, dict):
                raise ConfigShareError("Invalid task metadata: " + name)
            result[name] = deepcopy(payload)
        elif name not in roots:
            raise ConfigShareError("Unavailable root option: " + name)
        else:
            result[name] = normalize(name, payload, allow_array=name in targets.values())
    for name, value in result.get("_binding_active", {}).items():
        if name not in targets.values() or not isinstance(result.get(name), list):
            raise ConfigShareError("Unavailable active binding: " + name)
        if not any(entry.get("value") == value for entry in result[name]):
            raise ConfigShareError("Active binding value is missing: " + name)
    return scrub_options(result, interface)


def build_option_tree(names, values, interface):
    definitions = interface.get("option", {})
    visited = set()
    def build(name, stack=()):
        if name in stack:
            raise ConfigShareError("Cyclic option: " + name)
        definition = definitions.get(name)
        if not definition:
            raise ConfigShareError("Unavailable option: " + name)
        visited.add(name)
        kind = definition.get("type", "select")
        value = values.get(name)
        if value is None:
            if definition.get("inputs"):
                value = {f["name"]: f.get("default", "") for f in definition["inputs"]}
            elif kind == "checkbox":
                value = definition.get("default_case", [])
            elif definition.get("cases"):
                value = definition.get("default_case") or definition["cases"][0]["name"]
        result = {} if kind == "show" else {"value": value}
        children = {}
        for key, child, case in _child_names(name, definition):
            nested = build(child, (*stack, name))
            if case not in (value if isinstance(value, list) else [value]):
                nested["hidden"] = True
            children[key] = nested
        if children:
            result["children"] = children
        return result
    result = {name: build(name) for name in names}
    outside = values.keys() - visited
    if outside:
        raise ConfigShareError("Option outside task: " + ", ".join(sorted(outside)))
    return result


def decode_import(text: str, interface: dict, file_name="") -> list[ConfigSharePayload]:
    """Accept MFW and MXU's public file/share formats; preserve task order."""
    text = text.strip().lstrip("\ufeff")
    if len(text.encode()) > MAX_BYTES:
        raise ConfigShareError("Configuration exceeds 4 MiB")
    if text.startswith(MAGIC):
        return [decode_share_payload(text)]
    marker = "://tab-sharing/"
    line = next((line.strip() for line in text.splitlines() if marker in line), None)
    bundle = str(interface.get("name") or "")
    global_values = {}
    if line:
        bundle, data = line.split(marker, 1)
        parts = data.split("/", 2)
        if len(parts) != 3 or parts[0] != "v1":
            raise ConfigShareError("Unsupported MXU share version")
        root = _inflate(parts[2], raw=True)
        def expand(value):
            kind = value.get("t")
            return {"type": {"s": "select", "cb": "checkbox", "sw": "switch", "in": "input", "hk": "hotkey"}.get(kind, kind),
                    "caseName": value.get("c"), "caseNames": value.get("c"), "value": value.get("v"),
                    "values": value.get("v"), "encryptedValues": value.get("ev", {})}
        instances = [{"name": unquote(parts[1]), "controllerName": root.get("cn"), "resourceName": root.get("rn"), "preActions": root.get("pa"),
                      "tasks": [{"taskName": t.get("tn"), "enabled": t.get("e", False), "enabledByController": t.get("ec"),
                                 "optionValues": {k: expand(v) for k, v in t.get("ov", {}).items()}} for t in root.get("t", [])]}]
    else:
        try:
            root = json.loads(text)
            instances = root["instances"]
            global_values = root.get("globalOptionValues", {})
        except (ValueError, KeyError, TypeError) as exc:
            raise ConfigShareError("Expected MFW share code or MXU configuration") from exc
        match = re.fullmatch(r"mxu-(.+)\.json", file_name, re.IGNORECASE)
        if match:
            expected = re.sub(r"[/\\.:]", "_", bundle)
            if not re.fullmatch(re.escape(expected) + r"(?:-\d{8}-\d{6}| \(\d+\))?", match[1], re.IGNORECASE):
                raise ConfigShareError("Resource mismatch: " + match[1])
    if global_values:
        raise ConfigShareError("MXU global settings require manual setup")
    result = []
    definitions = {task["name"]: task for task in interface.get("task", [])}
    for instance in instances:
        if instance.get("schedulePolicies") or instance.get("preActions") or instance.get("preAction"):
            raise ConfigShareError("MXU schedules and pre-actions require manual setup")
        tasks = []
        for task in instance.get("tasks", []):
            name = task.get("taskName", "")
            if name not in definitions:
                raise ConfigShareError("Unavailable task: " + name)
            values = {}
            for key, item in task.get("optionValues", {}).items():
                definition = interface.get("option", {}).get(key)
                if not definition:
                    raise ConfigShareError("Unavailable option: " + key)
                kind = item.get("type")
                if kind == "select": values[key] = item.get("caseName")
                elif kind == "checkbox": values[key] = item.get("caseNames", [])
                elif kind == "input":
                    values[key] = {**(item.get("values") or {}), **{k: "" for k in item.get("encryptedValues", {})}}
                elif kind == "switch":
                    cases = definition.get("cases", [])
                    if len(cases) != 2: raise ConfigShareError("Invalid switch: " + key)
                    values[key] = cases[0 if item.get("value") else 1]["name"]
                else: raise ConfigShareError("Unsupported MXU option: " + key)
            enabled = task.get("enabledByController", {}).get(instance.get("controllerName"), task.get("enabled", False)) if task.get("enabledByController") else task.get("enabled", False)
            tasks.append({"name": name, "is_checked": enabled,
                          "task_option": scrub_options(build_option_tree(definitions[name].get("option", []), values, interface), interface)})
        payload = ConfigSharePayload(bundle, "", tasks, instance.get("name") or "Imported configuration", instance.get("resourceName") or "")
        validate_tasks(payload, interface)
        result.append(payload)
    if not result: raise ConfigShareError("No configurations found")
    return result
