"""Check the newly integrated UI messages without importing the application."""
import ast
from collections import Counter
import json
from pathlib import Path
import re
from string import Formatter
from types import MethodType, SimpleNamespace
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[1]
MESSAGE_KEYS = json.loads((ROOT / "tests/fixtures/new_feature_translation_keys.json").read_text(encoding="utf-8"))


def placeholders(text):
    result = Counter(("python", name, spec, conversion) for _, name, spec, conversion in Formatter().parse(text) if name is not None)
    result.update(("qt", value) for value in re.findall(r"(?<!%)%(?:L?(?:[1-9][0-9]*|n))", text))
    return result


@pytest.mark.parametrize("language", ["zh_CN", "zh_TW", "ja_JP"])
def test_new_messages_are_translated_in_their_actual_qt_context(language):
    tree = ET.parse(ROOT / f"app/i18n/i18n.{language}.ts")
    messages = {}
    for context in tree.getroot().findall("context"):
        for message in context.findall("message"):
            key = (context.findtext("name", ""), message.findtext("source", ""))
            if list(key) in MESSAGE_KEYS:
                assert key not in messages, key
                messages[key] = message.find("translation")
    for context, source in MESSAGE_KEYS:
        translation = messages[context, source]
        assert translation is not None and translation.text
        assert translation.get("type") not in ("unfinished", "vanished", "obsolete")
        assert placeholders(source) == placeholders(translation.text), (language, context, source)


@pytest.mark.parametrize("language", ["zh_CN", "zh_TW", "ja_JP"])
def test_existing_ts_fallback_loads_new_contexts_and_schedule_placeholders(language):
    # This module imports only pathlib, typing, defusedxml and QTranslator.
    source = ROOT / "app/utils/ts_translator.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    namespace = {}
    exec(compile(tree, str(source), "exec"), namespace)
    translator = namespace["TsTranslator"]()
    assert translator.load_ts(ROOT / f"app/i18n/i18n.{language}.ts")
    for context, source_text in MESSAGE_KEYS:
        assert translator.translate(context, source_text)
    schedule = translator.translate("ScheduleInterface", "Single at {time}")
    assert "23:45" in schedule.format(time="23:45")
    assert schedule == translator.translate("", "Single at {time}")


@pytest.mark.parametrize("language", ["zh_CN", "zh_TW", "ja_JP"])
def test_reviewed_messages_keep_argument_roles_paths_and_dynamic_schedule_words(language):
    messages = {
        (context.findtext("name", ""), message.findtext("source", "")): message.findtext("translation", "")
        for context in ET.parse(ROOT / f"app/i18n/i18n.{language}.ts").getroot().findall("context")
        for message in context.findall("message")
    }
    one = messages["TaskFlowRunner", 'Pipeline check failed: duplicate node "{}" in {}']
    across = messages["TaskFlowRunner", 'Pipeline check failed: duplicate node "{}" in {} (already defined in {})']
    text = one.format("NamedNode", "current.json")
    assert '"NamedNode"' in text and '"current.json"' not in text
    text = across.format("NamedNode", "current.json", "original.json")
    assert '"NamedNode"' in text
    assert text.index("current.json") < text.index("original.json")
    for kind in ("on_error", "screenshot", "vision"):
        assert f"debug/{kind}" in messages["LogZipDialog", f"{kind} (debug/{kind})"]
    if language == "zh_TW":
        assert messages["TaskListItem", "PreTask"] == "前置任務"

    # Read the full description method and literal constants, never the service.
    path = ROOT / "app/core/service/Schedule_Service.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    entry = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ScheduleEntry")
    methods = [node for node in entry.body if isinstance(node, ast.FunctionDef) and node.name in {"describe", "_format_time"}]
    assert {node.name for node in methods} == {"describe", "_format_time"}
    namespace = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in {"SCHEDULE_SINGLE", "SCHEDULE_DAILY", "SCHEDULE_WEEKLY", "SCHEDULE_MONTHLY", "WEEKDAY_NAMES", "MONTH_NAMES"}
    }
    future = ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)
    code = ast.fix_missing_locations(ast.Module(body=[future, *methods], type_ignores=[]))
    exec(compile(code, str(path), "exec"), namespace)
    state = SimpleNamespace(schedule_type=namespace["SCHEDULE_MONTHLY"])
    state._format_time = MethodType(namespace["_format_time"], state)
    translate = lambda source: messages["ScheduleInterface", source]
    # Every dynamic token must be localized, including the last-week variant.
    for month in range(1, 13):
        for ordinal in range(5):
            for weekday in range(7):
                state.params = {"month": month, "ordinal": ordinal, "weekday": weekday, "hour": 23, "minute": 45}
                result = namespace["describe"](state, translate)
                ordinal_text = (
                    ("最后一个" if language == "zh_CN" else "最後一個") if ordinal == 4
                    else f"第{'一二三四'[ordinal]}{'个' if language == 'zh_CN' else '個'}"
                )
                weekday_text = f"星期{'一二三四五六日'[weekday]}"
                if language == "ja_JP":
                    ordinal_text = "最終" if ordinal == 4 else f"第{ordinal + 1}"
                    weekday_text = f"{'月火水木金土日'[weekday]}曜日"
                assert f"{month}月" in result
                assert ordinal_text + weekday_text in result
                assert "23:45" in result
