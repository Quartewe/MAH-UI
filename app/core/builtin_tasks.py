"""Fixed builtin catalog. Resource definitions and the MAH pipeline API stay separate."""

from copy import deepcopy
from types import SimpleNamespace

from app.builtin_tasks.basic_tasks import get_builtin_tasks, _switch_enabled
from app.core.builtin_i18n_defaults import DEFAULT_BUILTIN_TRANSLATIONS


GROUP_NAME = "__mah_builtin_tasks__"


def translate_builtin(value, language="zh_cn"):
    translations = DEFAULT_BUILTIN_TRANSLATIONS.get(language, DEFAULT_BUILTIN_TRANSLATIONS["en_us"])
    if isinstance(value, str) and value.startswith("$builtin_"):
        return translations.get(value[1:], value)
    if isinstance(value, dict):
        return {key: translate_builtin(item, language) for key, item in value.items()}
    if isinstance(value, list):
        return [translate_builtin(item, language) for item in value]
    return deepcopy(value)


def definition_for(key):
    return next((item for item in get_builtin_tasks() if item["key"] == key), None)


def option_key(key, name):
    return f"__mah_builtin_{key}_{name}"


def builtin_options(key, tree):
    definition = definition_for(key)
    if not definition:
        return {}
    return {name: deepcopy(tree[option_key(key, name)]) for name in definition["options"]
            if option_key(key, name) in tree}


def extend_interface(interface, language="zh_cn"):
    result = deepcopy(interface)
    tasks = result.setdefault("task", [])
    options = result.setdefault("option", {})
    groups = result.setdefault("group", [])
    names = {item.get("name") for item in tasks if isinstance(item, dict)}
    if not any(isinstance(group, dict) and group.get("name") == GROUP_NAME for group in groups):
        groups.append({"name": GROUP_NAME, "label": translate_builtin("$builtin_group_label", language)})
    for definition in get_builtin_tasks():
        key = definition["key"]
        keys = [option_key(key, name) for name in definition["options"]]
        # A resource owns its declared names; never replace a resource task or option.
        if definition["name"] in names or any(name in options for name in keys):
            continue
        tasks.append({"name": definition["name"], "label": translate_builtin(definition["label"], language),
                      "description": translate_builtin(definition["description"], language),
                      "group": GROUP_NAME, "task_source": "builtin", "builtin_key": key,
                      "option": keys, "default_check": True})
        for name, schema in definition["option_defs"].items():
            options[option_key(key, name)] = translate_builtin(schema, language)
    return result


def requires_device(task):
    if not task.is_builtin_task():
        return True
    return task.builtin_key == "external_notification" and _switch_enabled(
        builtin_options(task.builtin_key, task.task_option), "include_screenshot"
    )


async def execute_builtin(key, tree, **capabilities):
    definition = definition_for(key)
    if definition is None:
        return False
    context = SimpleNamespace(**capabilities)
    if context.is_stopping():
        return False
    result = await definition["execute"](context, builtin_options(key, tree))
    if context.is_stopping():
        return False
    if isinstance(result, dict):
        message = str(result.get("message") or "")
        if message:
            context.log("INFO" if result.get("success", True) else "ERROR", message)
        return bool(result.get("success", True))
    return result is None or bool(result)
