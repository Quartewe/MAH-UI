"""Bounded Qt/pure-text checks. No application, browser, or translation API."""
import ast
from collections import Counter
import json
from pathlib import Path
import re
import sys
from string import Formatter
from types import SimpleNamespace
from unittest.mock import Mock
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[1]


def functions(path, names, **scope):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    body = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
    assert len(body) == len(names)
    namespace = {"__builtins__": __builtins__, **scope}
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), *body], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), path, "exec"), namespace)
    return namespace


def ui_module(path, **scope):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    allowed = ("__future__", "typing", "collections.abc", "re", "PySide6.", "qfluentwidgets")
    body = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            if (node.module or "").startswith("app."):
                continue
            assert any((node.module or "").startswith(prefix) for prefix in allowed)
        if isinstance(node, ast.Import):
            assert all(alias.name == "re" for alias in node.names)
        body.append(node)
    namespace = {"__builtins__": __builtins__, **scope}
    exec(compile(ast.Module(body=body, type_ignores=[]), path, "exec"), namespace)
    return namespace


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def test_tooltip_updates_without_duplicate_filters_and_wraps_long_content(qapp):
    from PySide6.QtWidgets import QLabel
    scope = ui_module("app/common/fluent_tooltip.py")
    widget = QLabel()
    apply = scope["apply_fluent_tooltip"]
    first = apply(widget, "initial")
    assert apply(widget, "changed") is first
    assert widget.toolTip() == "changed"
    tooltip = first._createToolTip()
    tooltip.setText("长说明" * 100 + "X" * 160)
    assert tooltip.label.width() <= 300
    assert tooltip.label.height() > tooltip.label.fontMetrics().height() * 2
    assert "\n" in tooltip.label.text()
    assert apply(widget, "") is first
    assert widget.toolTip() == ""
    tooltip.close()
    widget.close()


def test_borderless_install_is_idempotent_and_styles_actual_qt_controls(qapp):
    from qfluentwidgets import ToolTip, RoundMenu, ComboBox
    scope = ui_module("app/common/fluent_borderless_patch.py")
    scope["install_borderless_fluent_styles"]()
    init = ComboBox.__init__
    scope["install_borderless_fluent_styles"]()
    assert ComboBox.__init__ is init
    widgets = [ToolTip("test"), RoundMenu("test"), ComboBox()]
    assert widgets[0].layout().contentsMargins().left() == 0
    assert widgets[0].container.graphicsEffect() is None
    assert widgets[1].view.graphicsEffect() is None
    for widget in widgets:
        widget.close()


def test_startup_theme_and_settings_use_same_values():
    values = {"mode": "dark", "color": "#00aa99"}
    cfg = SimpleNamespace(themeMode="mode", themeColor="color", get=values.get, themeChanged=Mock())
    mode = Mock(); color = Mock(); install = Mock()
    scope = functions(
        "app/common/theme_manager.py",
        {"apply_theme_from_config", "bind_setting_interface_theme"},
        cfg=cfg, setTheme=mode, setThemeColor=color,
        install_borderless_fluent_styles=install, logger=Mock(),
    )
    scope["apply_theme_from_config"]()
    mode.assert_called_once_with("dark")
    color.assert_called_once_with("#00aa99")
    install.assert_called_once_with()
    setting = SimpleNamespace(themeColorCard=SimpleNamespace(colorChanged=Mock()))
    scope["bind_setting_interface_theme"](setting)
    cfg.themeChanged.connect.assert_called_once_with(mode)
    setting.themeColorCard.colorChanged.connect.assert_called_once_with(color)


def test_richtext_image_and_external_links_have_distinct_single_handlers(qapp):
    from PySide6.QtWidgets import QLabel
    scope = ui_module("app/utils/rich_text_helper.py", logger=Mock())
    external = Mock(return_value=True)
    scope["open_external_link"] = external
    image = Mock()
    label = QLabel()
    scope["apply_rich_text_html"](label, '<font color="red">test</font>', on_image_link=image)
    first = label._rich_text_link_filter
    scope["apply_rich_text_html"](label, '<a href="https://example.invalid/">test</a>', on_image_link=image)
    current = label._rich_text_link_filter
    assert current is not first
    assert not label.openExternalLinks()
    assert current._handle_link("image:/temporary/image.png")
    image.assert_called_once_with("image:/temporary/image.png")
    external.assert_not_called()
    assert current._handle_link("https://example.invalid/")
    external.assert_called_once_with("https://example.invalid/")
    label.close()


@pytest.mark.parametrize("text,expected", [
    ('```json\n{"translations":["甲","乙"]}\n```', ["甲", "乙"]),
    ('["甲","乙"]', ["甲", "乙"]),
])
def test_translation_response_order_and_shape(text, expected):
    scope = functions("tools/llm_translate_ts.py", {"strip_code_fence", "parse_translations_json"}, re=re, json=json)
    assert scope["parse_translations_json"](text, 2) == expected
    with pytest.raises(ValueError):
        scope["parse_translations_json"](text, 1)
    with pytest.raises(ValueError):
        scope["parse_translations_json"]('["a", 3]', 2)


def translation_scope():
    return functions(
        "tools/llm_translate_ts.py",
        {"element_plain_text", "should_translate", "split_translation_entries_into_batches", "process_file"},
        ET=ET, sys=sys,
        deepseek_translate_batch=Mock(side_effect=AssertionError("No API allowed")),
        save_ts=Mock(side_effect=AssertionError("Dry run must not write")),
    )


def test_translation_dry_run_preserves_existing_catalog_and_skips_vanished(tmp_path):
    path = tmp_path / "test.ts"
    original = '<TS language="zh_CN"><context><name>T</name><message><source>Done</source><translation>完成</translation></message><message><source>Missing {count}</source><translation type="unfinished" /></message><message><source>Old</source><translation type="vanished" /></message><message numerus="yes"><source>%n items</source><translation><numerusform>%n 項</numerusform></translation></message></context></TS>'
    path.write_text(original, encoding="utf-8")
    scope = translation_scope()
    assert scope["process_file"](path, "", "unused", "both", True, 20, 500, True, 1, 0, 1) == (1, 0)
    assert path.read_text(encoding="utf-8") == original
    scope["deepseek_translate_batch"].assert_not_called()
    scope["save_ts"].assert_not_called()


def test_translation_batch_limits_preserve_every_entry():
    scope = translation_scope()
    entries = [(ET.Element("translation"), s) for s in ["aa", "bbb", "c", "long" * 10, "z"]]
    batches = scope["split_translation_entries_into_batches"](entries, 2, 5)
    assert [item for batch in batches for item in batch] == entries
    assert all(len(batch) <= 2 for batch in batches)
    assert batches[2] == [entries[3]]


@pytest.mark.parametrize("source,translated", [
    ("Failed {error}", "失敗 {错误}"),
    ("Remove '{}'?", "削除 {name}?"),
    ("%1 items (%n)", "%2 項目 (%n)"),
    ("Value {value:.2f}", "値 {value}"),
    ("Text", ""),
])
def test_translation_api_response_rejects_changed_placeholders(source, translated):
    response = SimpleNamespace(status_code=200, json=lambda: {"choices": [{"message": {"content": json.dumps([translated])}}]})
    requests = SimpleNamespace(post=Mock(return_value=response))
    scope = functions(
        "tools/llm_translate_ts.py",
        {"strip_code_fence", "parse_translations_json", "placeholder_signature", "validate_translations", "deepseek_translate_batch"},
        re=re, json=json, Counter=Counter, Formatter=Formatter, requests=requests,
        DEEPSEEK_API_URL="https://example.invalid/translation",
        target_language_prompt=lambda lang: lang,
    )
    with pytest.raises(ValueError):
        scope["deepseek_translate_batch"]("fixed-test-token", "fake", [source], "ja_JP", 1)
    requests.post.assert_called_once()


def test_translation_allows_reordered_named_fields_and_escaped_braces():
    scope = functions(
        "tools/llm_translate_ts.py", {"placeholder_signature", "validate_translations"},
        re=re, Counter=Counter, Formatter=Formatter,
    )
    scope["validate_translations"](
        ["{name} has {count} / %1 {{literal}}"],
        ["%1：{count}、{name} {{literal}}"],
    )


@pytest.mark.parametrize("returncode,exists,raises", [(1, True, True), (0, False, True), (0, True, False)])
def test_lupdate_propagates_failure_with_existing_or_missing_ts(returncode, exists, raises):
    process = SimpleNamespace(run=Mock(return_value=SimpleNamespace(returncode=returncode, stderr="fixed failure", stdout="")))
    os = SimpleNamespace(path=SimpleNamespace(isfile=lambda _: exists, basename=lambda _: "test.ts"))
    fn = functions("tools/generate_i18n.py", {"run_lupdate"}, subprocess=process, os=os)["run_lupdate"]
    if raises:
        with pytest.raises(RuntimeError):
            fn(["fixed-compiler"], "test.ts")
    else:
        fn(["fixed-compiler"], "test.ts")
    process.run.assert_called_once_with(["fixed-compiler"], check=False, capture_output=True, text=True)
