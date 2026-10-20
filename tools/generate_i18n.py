#   This file is part of MFW-ChainFlow Assistant.

#   MFW-ChainFlow Assistant is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published
#   by the Free Software Foundation, either version 3 of the License,
#   or (at your option) any later version.

#   MFW-ChainFlow Assistant is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with MFW-ChainFlow Assistant. If not, see <https://www.gnu.org/licenses/agpl-3.0.html>.

#   Contact: err.overflow@gmail.com
#   Copyright (C) 2024-2025  MFW-ChainFlow Assistant. All rights reserved.

"""
MFW-ChainFlow Assistant
MFW-ChainFlow Assistant i18n生成器
作者:overflow65537
"""

import os
import subprocess
import sys
import shutil
from contextlib import suppress
from pathlib import Path


def find_pyside6_tool(tool_name):
    """查找 PySide6 工具的位置"""
    # 首先尝试在 PATH 中查找
    if tool_path := shutil.which(tool_name):
        return tool_path

    # 尝试查找 PySide6 安装目录
    with suppress(ImportError):
        import PySide6

        pyside6_path = Path(PySide6.__file__).parent
        # Windows
        if os.name == "nt":
            tool_exe = pyside6_path / f"{tool_name}.exe"
            if tool_exe.exists():
                return str(tool_exe)
        # Linux/Mac
        else:
            tool_path = pyside6_path / tool_name
            if tool_path.exists():
                return str(tool_path)

    return None


def run_lupdate(command: list[str], output_ts_file: str) -> None:
    """Fail the caller when the compiler fails, even if an older TS exists."""
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"lupdate failed (exit {result.returncode}): {detail[:500]}")
    if not os.path.isfile(output_ts_file):
        raise RuntimeError(f"lupdate did not generate {output_ts_file}")
    print(f"[成功] 生成 {os.path.basename(output_ts_file)} 文件")


# 优先使用 pylupdate6（PySide6 中专门用于 Python 文件的工具）
pylupdate6_path = find_pyside6_tool("pylupdate6")
if not pylupdate6_path:
    # 如果找不到 pylupdate6，尝试其他可能的名称
    pylupdate6_path = find_pyside6_tool("pyside6-lupdate")

# 如果还是找不到，尝试使用 lupdate（需要配合 -extensions py 选项）
if not pylupdate6_path:
    pylupdate6_path = find_pyside6_tool("lupdate")
    if pylupdate6_path:
        print(
            "提示: 使用 lupdate 工具，将自动添加 -extensions py 选项以支持 Python 文件"
        )
        print()

# 如果自动搜索都找不到，使用默认名称（可能在 PATH 中）
if not pylupdate6_path:
    # 优先尝试 pylupdate6
    pylupdate6_path = "pylupdate6"
    print("警告: 未在 PySide6 安装目录中找到工具")
    print("  将尝试使用 PATH 中的 pylupdate6 工具")
    print("  如果失败，可以手动指定工具路径")
    print()

# 支持命令行参数指定路径
if len(sys.argv) > 1:
    if len(sys.argv) > 2:
        print("错误：参数过多。使用方法：python generate_i18n.py [pylupdate6路径]")
        sys.exit(1)
    pylupdate6_path = sys.argv[1]  # 用户传递的路径
    # 如果是文件夹
    if os.path.isdir(pylupdate6_path):
        if os.name == "nt":  # Windows
            # 优先尝试 pylupdate6.exe
            test_path = os.path.join(pylupdate6_path, "pylupdate6.exe")
            if os.path.exists(test_path):
                pylupdate6_path = test_path
            else:
                # 回退到 lupdate.exe（但会给出警告）
                pylupdate6_path = os.path.join(pylupdate6_path, "lupdate.exe")
                print("警告: 指定的目录中未找到 pylupdate6.exe，使用 lupdate.exe")
                print("  注意: lupdate 可能不支持 Python 文件，请确保使用 pylupdate6")
        else:  # Linux/Mac
            # 优先尝试 pylupdate6
            test_path = os.path.join(pylupdate6_path, "pylupdate6")
            if os.path.exists(test_path):
                pylupdate6_path = test_path
            else:
                # 回退到 lupdate（但会给出警告）
                pylupdate6_path = os.path.join(pylupdate6_path, "lupdate")
                print("警告: 指定的目录中未找到 pylupdate6，使用 lupdate")
                print("  注意: lupdate 可能不支持 Python 文件，请确保使用 pylupdate6")

# 项目根目录（与 tools/lrelease.py 一致，避免在子目录执行时路径错误）
_script_dir = Path(__file__).resolve().parent
_project_root_path = _script_dir.parent
if not (_project_root_path / "main.py").exists():
    _project_root_path = Path.cwd()
project_root = str(_project_root_path)

# 输出的 .ts 文件路径（繁体仅 zh_TW；繁体译文风格见 llm_translate_ts）
output_ts_files = [
    os.path.join(project_root, "app", "i18n", "i18n.zh_CN.ts"),
    os.path.join(project_root, "app", "i18n", "i18n.zh_TW.ts"),
    os.path.join(project_root, "app", "i18n", "i18n.ja_JP.ts"),
]

# 查找项目内所有的 Python 文件（每个语言 .ts 共用同一份源文件列表，只扫描一次）
app_dir = os.path.join(project_root, "app")
exclude_dirs = [
    "__pycache__",
    "i18n",  # 排除翻译文件目录
]
python_files: list[str] = []
if os.path.exists(app_dir):
    for root, dirs, files in os.walk(app_dir):
        rel_path = os.path.relpath(root, app_dir)
        if any(exclude_dir in rel_path.split(os.sep) for exclude_dir in exclude_dirs):
            dirs[:] = []
            continue
        for file in files:
            if file.endswith(".py"):
                python_files.append(os.path.join(root, file))
else:
    print(f"警告: 未找到 app 目录: {app_dir}")
    print("  将扫描整个项目目录...")
    exclude_dirs_full = [
        "dist",
        "build",
        "__pycache__",
        ".git",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "backup",
        "hotfix",
        "runtime",
        "tests",
    ]
    exclude_files = [
        "build.py",
        "generate_i18n.py",
        "generate_custom_json.py",
        "lrelease.py",
        "find_i18n_tools.py",
        "main.py",
    ]
    for root, dirs, files in os.walk(project_root):
        rel_path = os.path.relpath(root, project_root)
        if any(
            exclude_dir in rel_path.split(os.sep) for exclude_dir in exclude_dirs_full
        ):
            dirs[:] = []
            continue
        for file in files:
            if file.endswith(".py"):
                file_path = os.path.join(root, file)
                if os.path.dirname(file_path) == project_root and file in exclude_files:
                    continue
                python_files.append(file_path)

for output_ts_file in output_ts_files:
    translations_dir = os.path.dirname(output_ts_file)
    if not os.path.exists(translations_dir):
        os.makedirs(translations_dir)

    # 构建命令
    # 对于 lupdate，需要使用目录方式并添加 -extensions py 选项
    # 对于 pylupdate6，可以直接传递文件列表
    tool_name = os.path.basename(pylupdate6_path).lower()

    if "pylupdate" in tool_name:
        # pylupdate6 支持直接传递 Python 文件列表
        command = [pylupdate6_path, "-ts", output_ts_file] + python_files
        print(f"使用工具: {pylupdate6_path}")
        print(f"扫描 {len(python_files)} 个 Python 文件...")
    else:
        # lupdate 需要使用目录方式，并添加 -extensions py 选项
        # 根据帮助信息，格式应该是: lupdate [options] [source-file|path]... -ts ts-files
        # -extensions 选项使用逗号分隔，且 -ts 应该在源路径之后
        if os.path.exists(app_dir):
            scan_target = app_dir
        else:
            scan_target = project_root

        # 正确的命令格式: lupdate -extensions py directory -ts file.ts
        command = [
            pylupdate6_path,
            "-extensions",
            "py",
            scan_target,
            "-ts",
            output_ts_file,
        ]

        print(f"使用工具: {pylupdate6_path}")
        print(f"扫描目录: {scan_target}")
        print(f"  找到 {len(python_files)} 个 Python 文件")
        print("  使用 -extensions py 选项以支持 Python 文件")

    run_lupdate(command, output_ts_file)
