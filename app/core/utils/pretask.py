"""Pretask definitions and option envelopes retain original interface indices."""

from copy import deepcopy


def normalize_pretasks(value):
    values = [value] if isinstance(value, dict) else value
    return [deepcopy(entry) for entry in values if isinstance(entry, dict)] if isinstance(values, list) else []


def visible_pretasks(interface, controller="", resource=""):
    def allowed(entry, key, selected):
        values = entry.get(key)
        if not selected or not values:
            return True
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            return True
        names = {item.strip().casefold() for item in values if isinstance(item, str) and item.strip()}
        return not names or selected.strip().casefold() in names

    return [(index, entry) for index, entry in enumerate(normalize_pretasks(interface.get("pretask")))
            if allowed(entry, "controller", controller) and allowed(entry, "resource", resource)]


def entry_options(saved, index):
    entries = saved.get("pretask_entries", []) if isinstance(saved, dict) else []
    if isinstance(entries, list) and index < len(entries) and isinstance(entries[index], dict):
        options = entries[index].get("options", {})
        if isinstance(options, dict):
            return deepcopy(options)
    return {}


def replace_entry_options(saved, index, options):
    """A form submits its complete tree; replacing removes old global binding sources."""
    result = deepcopy(saved)
    entries = result.get("pretask_entries")
    if not isinstance(entries, list):
        entries = []
    while len(entries) <= index:
        entries.append({"options": {}})
    envelope = deepcopy(entries[index]) if isinstance(entries[index], dict) else {}
    envelope["options"] = deepcopy(options)
    entries[index] = envelope
    result["pretask_entries"] = entries
    return result
