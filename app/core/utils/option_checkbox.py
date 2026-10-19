"""Checkbox limits shared by UI, presets and pipeline evaluation."""


def get_checkbox_limits(option_def):
    def number(value, fallback):
        try:
            parsed = int(value)
            return parsed if parsed >= 0 else fallback
        except (TypeError, ValueError):
            return fallback

    cases = option_def.get("cases", option_def.get("options", []))
    count = len(cases)
    minimum = min(number(option_def.get("min_count"), 0), count)
    raw_max = option_def.get("max_count")
    maximum = None if raw_max is None or raw_max == "" else min(number(raw_max, count), count)
    if maximum is not None:
        minimum = min(minimum, maximum)
    return minimum, maximum


def clamp_checkbox_selection(selected, option_def):
    if isinstance(selected, str):
        selected = [selected]
    selected = set(str(item) for item in (selected or []))
    cases = option_def.get("cases", option_def.get("options", []))
    names = [str(case.get("name", case.get("label", ""))) if isinstance(case, dict)
             else str(case) for case in cases]
    ordered = list(dict.fromkeys(name for name in names if name in selected))
    _, maximum = get_checkbox_limits(option_def)
    return ordered if maximum is None else ordered[:maximum]


def validate_checkbox_selection(selected, option_def):
    # Do not clamp a persisted/preset value at execution time: reject it.
    names = set(str(item) for item in (selected or []))
    cases = option_def.get("cases", option_def.get("options", []))
    available = {str(case.get("name", "")) if isinstance(case, dict) else str(case) for case in cases}
    count = len(names & available)
    minimum, maximum = get_checkbox_limits(option_def)
    if count < minimum or (maximum is not None and count > maximum):
        raise ValueError("Checkbox selection count is outside min_count/max_count")
