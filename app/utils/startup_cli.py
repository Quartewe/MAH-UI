"""MFW 启动命令行解析（实现见根目录 ``mfw_cli``）。"""

from mfw_cli import (
    DEPRECATED_CLI_ALIASES,
    FLAG_CONFIG_ID,
    FLAG_DEV,
    FLAG_DIRECT_RUN,
    FLAG_FORCE_RESTART,
    FLAG_REUSE_EXISTING,
    FLAG_SCHEDULE_ID,
    MFW_FLAGS,
    StartupOptions,
    build_startup_argv,
    collect_passthrough_flags,
    normalize_mfw_argv,
    parse_startup_cli,
    split_mfw_and_qt_argv,
)

__all__ = [
    "DEPRECATED_CLI_ALIASES",
    "FLAG_CONFIG_ID",
    "FLAG_DEV",
    "FLAG_DIRECT_RUN",
    "FLAG_FORCE_RESTART",
    "FLAG_REUSE_EXISTING",
    "FLAG_SCHEDULE_ID",
    "MFW_FLAGS",
    "StartupOptions",
    "build_startup_argv",
    "collect_passthrough_flags",
    "normalize_mfw_argv",
    "parse_startup_cli",
    "split_mfw_and_qt_argv",
]
