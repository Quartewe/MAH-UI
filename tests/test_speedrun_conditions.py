"""Pure speedrun evaluation and selected runner/UI method contracts.

The speedrun package only needs a fixed in-memory logger. Runner/UI classes are
never imported or constructed: AST-selected method bodies run with explicit
memory-only collaborators and reject any unexpected internal import.
"""
import ast
import builtins
import calendar
from copy import deepcopy
from datetime import datetime, timedelta
import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, Optional
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "app/core/runner/task_flow.py"
WIDGET = ROOT / "app/view/task_interface/components/Option_Framework/SpeedrunConfigWidget.py"


class Clock(datetime):
    current = datetime(2026, 10, 20, 12)

    @classmethod
    def now(cls, tz=None):
        return cls.current


@pytest.fixture
def engine(monkeypatch):
    stub = ModuleType("app.utils.logger")
    stub.logger = Mock()
    monkeypatch.setitem(sys.modules, "app.utils.logger", stub)
    module = importlib.import_module("app.core.speedrun.engine")
    monkeypatch.setattr(module, "datetime", Clock)
    Clock.current = datetime(2026, 10, 20, 12)
    return module


def task(state=None):
    options = {} if state is None else {"_speedrun_state": deepcopy(state)}
    return SimpleNamespace(name="Example", task_option=options)


def rule(kind, action="normal_run", **kwargs):
    return {"enabled": True, "condition": {"type": kind, **kwargs}, "action": {"type": action}}


@pytest.mark.parametrize("kind,options,matched", [
    ("always", {}, True),
    ("weekday", {"weekdays": [2, 4]}, True),
    ("weekday", {"weekdays": [1]}, False),
    ("month_day", {"days": [20, 30]}, True),
    ("month_day", {"days": [31]}, False),
    ("after_time", {"hour": 12}, True),
    ("after_time", {"hour": 13}, False),
])
@pytest.mark.parametrize("action", ["normal_run", "skip"])
def test_conditions_choose_run_or_skip(engine, kind, options, matched, action):
    result = engine.evaluate_speedrun(task(), rule(kind, action, **options), Mock())
    assert result.should_run is (matched if action == "normal_run" else not matched)


def test_explicit_always_is_not_reinterpreted_as_legacy_quota(engine):
    config = rule("always")
    config.update(mode="weekly", run={"count": 3, "min_interval_hours": 8})
    result = engine.evaluate_speedrun(task(), config, Mock())
    assert result.should_run is True
    assert config["condition"] == {"type": "always"}


def test_once_per_period_records_completion_and_refreshes(engine):
    item, save = task(), Mock()
    config = rule("run_count", period="daily", count=1, refresh_hour=5)
    assert engine.evaluate_speedrun(item, config, save).should_run
    engine.record_speedrun_runtime(item, config, save)
    assert not engine.evaluate_speedrun(item, config, save).should_run
    Clock.current = datetime(2026, 10, 21, 4, 59)
    assert not engine.evaluate_speedrun(item, config, save).should_run
    Clock.current = datetime(2026, 10, 21, 5)
    assert engine.evaluate_speedrun(item, config, save).should_run
    assert item.task_option["_speedrun_state"]["remaining_count"] == 0


def test_once_per_period_restores_legacy_completion_state(engine):
    item = task({"last_runtime": ["2026-10-20T06:00:00"], "remaining_count": 0})
    assert not engine.evaluate_speedrun(item, rule("run_count", count=1, refresh_hour=5), Mock()).should_run


def test_weekly_window_is_24_hours_and_not_a_quota(engine):
    config = rule("run_count", period="weekly", count=9999, weekdays=[2], refresh_hour=5)
    item = task()
    assert engine.evaluate_speedrun(item, config, Mock()).should_run
    for _ in range(3):
        engine.record_speedrun_runtime(item, config, Mock())
    assert engine.evaluate_speedrun(item, config, Mock()).should_run
    Clock.current = datetime(2026, 10, 21, 5)
    assert not engine.evaluate_speedrun(item, config, Mock()).should_run


def test_monthly_anchor_clamps_to_short_month(engine):
    Clock.current = datetime(2026, 2, 28, 6)
    config = rule("run_count", period="monthly", count=9999, days=[31], refresh_hour=5)
    assert engine.evaluate_speedrun(task(), config, Mock()).should_run
    Clock.current = datetime(2026, 3, 1, 5)
    assert not engine.evaluate_speedrun(task(), config, Mock()).should_run


@pytest.mark.parametrize("expression,now,expected", [
    ("0 9 * * *", datetime(2026, 10, 20, 8, 59, 59), False),
    ("0 9 * * *", datetime(2026, 10, 20, 9), True),
    ("0 9 * * *", datetime(2026, 10, 21, 0), False),
    ("0 0 * * *", datetime(2026, 10, 20, 0), True),
    ("* * * * * *", datetime(2026, 10, 20, 23, 59, 59), True),
    ("not a cron", datetime(2026, 10, 20, 12), False),
    ("0 0 31 2 *", datetime(2026, 10, 20, 12), False),
])
def test_cron_trigger_boundaries_and_impossible_dates(engine, expression, now, expected):
    from app.core.speedrun.conditions.cron import cron_matches
    assert cron_matches(expression, now) is expected


def test_notifications_only_use_explicit_callbacks_on_match(engine):
    native, external = Mock(), Mock()
    config = rule("weekday", weekdays=[1])
    config["action"].update(notify=True, external_notify=True)
    engine.evaluate_speedrun(task(), config, Mock(), native, external)
    native.assert_not_called()
    external.assert_not_called()
    config["condition"]["weekdays"] = [2]
    engine.evaluate_speedrun(task(), config, Mock(), native, external)
    native.assert_called_once()
    external.assert_called_once()
    assert "Example" in native.call_args.args[0]


def selected_methods(path, owner_name, names, namespace):
    def no_import(name, *args, **kwargs):
        raise AssertionError("Unexpected method import: " + name)

    tree = ast.parse(path.read_text(encoding="utf-8"))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == owner_name)
    methods = [node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {method.name for method in methods} == names
    cls = ast.ClassDef(name=owner_name, bases=[], keywords=[], body=methods, decorator_list=[])
    namespace.update(Any=Any, Dict=Dict, Optional=Optional, TaskItem=object, ComboBox=object,
                     deepcopy=deepcopy, datetime=Clock, timedelta=timedelta, calendar=calendar,
                     __builtins__={**vars(builtins), "__import__": no_import})
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), str(path), "exec"), namespace)
    return namespace[owner_name]


def runner(engine):
    methods = {"_evaluate_speedrun", "_record_speedrun_runtime", "_ensure_speedrun_state",
               "_parse_speedrun_history", "_get_speedrun_next_refresh_time", "_next_daily_refresh_time",
               "_next_weekly_refresh_time", "_next_monthly_refresh_time", "_collect_valid_ints",
               "_normalize_hour_value", "_get_speedrun_count_limit", "_get_speedrun_min_interval",
               "_consume_speedrun_count"}
    namespace = {"logger": Mock(), "evaluate_condition_speedrun": engine.evaluate_speedrun,
                 "record_condition_speedrun": engine.record_speedrun_runtime,
                 "signalBus": SimpleNamespace(focus_notification=SimpleNamespace(emit=Mock())),
                 "send_all_enabled_channels": Mock()}
    flow = selected_methods(FLOW, "TaskFlowRunner", methods, namespace)()
    flow.tr = lambda text: text
    flow.task_service = SimpleNamespace(update_task=Mock())
    flow._resolve_speedrun_config = lambda item: item.task_option.get("_speedrun_config", {})
    return flow, namespace


def legacy_config():
    return {"enabled": True, "force": True, "mode": "daily",
            "trigger": {"daily": {"hour_start": 5}, "weekly": {"weekday": [1], "hour_start": 5},
                        "monthly": {"day": [1], "hour_start": 5}},
            "run": {"count": 3, "min_interval_hours": 2}}


def test_legacy_quota_and_minimum_interval_keep_existing_meaning(engine):
    flow, _ = runner(engine)
    item = task({"last_runtime": ["2026-10-20T09:00:00"], "remaining_count": 2})
    config = legacy_config()
    item.task_option["_speedrun_config"] = config
    assert flow._evaluate_speedrun(item, config)[0] is True
    flow._record_speedrun_runtime(item)
    assert item.task_option["_speedrun_state"]["remaining_count"] == 1
    allowed, reason = flow._evaluate_speedrun(item, config)
    assert allowed is False and "Minimum interval" in reason
    Clock.current = datetime(2026, 10, 20, 14)
    assert flow._evaluate_speedrun(item, config)[0] is True
    flow._record_speedrun_runtime(item)
    Clock.current = datetime(2026, 10, 20, 18)
    assert flow._evaluate_speedrun(item, config)[0] is False
    Clock.current = datetime(2026, 10, 21, 5)
    assert flow._evaluate_speedrun(item, config)[0] is True
    assert item.task_option["_speedrun_state"]["remaining_count"] == 3


def test_runner_routes_only_explicit_conditions_to_new_engine(engine):
    flow, namespace = runner(engine)
    config = rule("always", action="skip")
    config["action"].update(notify=True, external_notify=True)
    item = task()
    assert flow._evaluate_speedrun(item, config)[0] is False
    namespace["signalBus"].focus_notification.emit.assert_called_once()
    namespace["send_all_enabled_channels"].assert_called_once()
    config["enabled"] = False
    assert flow._evaluate_speedrun(item, config)[0] is True


class Combo:
    def __init__(self, values):
        self.values, self.index = list(values), 0

    def addItem(self, label, userData=None):
        self.values.append(userData)

    def count(self):
        return len(self.values)

    def itemData(self, index):
        return self.values[index]

    def currentIndex(self):
        return self.index

    def setCurrentIndex(self, index):
        self.index = index


class Field:
    def __init__(self, value=None):
        self.data = value

    def setValue(self, value): self.data = value
    def value(self): return self.data
    def setChecked(self, value): self.data = value
    def isChecked(self): return self.data
    def setText(self, value): self.data = value
    def text(self): return self.data


def editor():
    defaults = legacy_config()
    defaults.update(enabled=False, force=False)
    cls = selected_methods(WIDGET, "SpeedrunConfigWidget", {
        "set_config", "get_config", "_collect_config", "_deep_merge", "_set_combo_value", "_get_combo_value"
    }, {"DEFAULT_SPEEDRUN_CONFIG": defaults, "DEFAULT_CRON_EXPRESSION": "0 9 * * *"})
    widget = cls()
    widget._update_condition_visibility = Mock()
    widget._emit_change = Mock()
    widget._config = deepcopy(defaults)
    widget.condition_combo = Combo(["legacy", "always", "run_count", "weekday", "month_day", "after_time", "cron"])
    widget.mode_combo = Combo(["daily", "weekly", "monthly"])
    widget.action_combo = Combo(["normal_run", "skip"])
    widget.daily_hour_combo, widget.week_hour_combo, widget.month_hour_combo = (Combo(range(24)) for _ in range(3))
    widget.weekday_combo, widget.month_day_combo = Combo(range(1, 8)), Combo(range(1, 32))
    for name in ("count_spin", "interval_spin", "enabled_switch", "run_once_switch", "cron_input",
                 "notify_switch", "external_notify_switch"):
        setattr(widget, name, Field())
    return widget


def test_editor_roundtrip_keeps_legacy_count_interval_and_force():
    widget = editor()
    config = legacy_config()
    widget.set_config(config, emit=False)
    result = widget._collect_config()
    assert result["run"] == config["run"] and result["force"] is True
    assert "condition" not in result


def test_editor_roundtrip_keeps_explicit_condition_multi_days_and_notification():
    widget = editor()
    config = rule("weekday", weekdays=[2, 4])
    config["action"].update(notify=True)
    widget.set_config(config, emit=False)
    result = widget._collect_config()
    assert result["condition"]["type"] == "weekday"
    assert result["condition"]["weekdays"] == [2, 4]
    assert result["action"]["notify"] is True


def test_editor_new_cron_and_disabled_state_survive_roundtrip():
    widget = editor()
    config = rule("cron", expression="15 6 * * 2")
    config["enabled"] = False
    widget.set_config(config, emit=False)
    result = widget._collect_config()
    assert result["enabled"] is False
    assert result["condition"]["expression"] == "15 6 * * 2"


def test_editor_does_not_replace_unknown_condition_on_other_setting_change():
    widget = editor()
    widget.set_config(rule("future_condition", threshold=3), emit=False)
    assert widget._collect_config()["condition"] == {"type": "future_condition", "threshold": 3}


def test_switch_to_quota_overrides_interface_condition_after_service_reload(engine):
    source = ROOT / "app/core/service/Task_Service.py"
    service_cls = selected_methods(source, "TaskService", {
        "build_speedrun_config", "_get_interface_speedrun", "_deep_merge_dict"
    }, {"DEFAULT_SPEEDRUN_CONFIG": legacy_config()})
    service = service_cls()
    service.interface = {"task": [{"name": "Example", "speedrun": rule("always", "skip")}]}
    widget = editor()
    widget.set_config(service.build_speedrun_config("Example"), emit=False)
    widget.condition_combo.setCurrentIndex(0)
    widget.count_spin.setValue(3)
    widget.interval_spin.setValue(2)
    saved = widget._collect_config()
    assert saved["condition"] is None
    loaded = service.build_speedrun_config("Example", saved)
    widget.set_config(loaded, emit=False)
    assert widget.condition_combo.itemData(widget.condition_combo.currentIndex()) == "legacy"
    assert loaded["run"] == {"count": 3, "min_interval_hours": 2}
    flow, namespace = runner(engine)
    item = task({"last_runtime": ["2026-10-20T09:00:00"], "remaining_count": 2})
    assert flow._evaluate_speedrun(item, loaded)[0] is True
    namespace["signalBus"].focus_notification.emit.assert_not_called()
