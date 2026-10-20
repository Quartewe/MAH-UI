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
MFW-ChainFlow Assistant 启动文件
作者:overflow65537
"""

import os
import sys
import atexit
import shutil
from pathlib import Path


def _run(argv=None):
    # Parse and forward before importing application modules or migrating files.
    from mfw_cli import parse_startup_cli
    from app.utils.install_paths import resolve_install_anchor
    from app.utils.single_instance import SingleInstanceGuard, route_existing_instance, startup_request

    args, qt_extra, deprecated = parse_startup_cli(argv)
    initial_request = startup_request(args)
    qt_argv = [sys.argv[0]] + qt_extra
    single_instance = SingleInstanceGuard(str(resolve_install_anchor()))
    if not single_instance.acquire():
        from PySide6.QtCore import QCoreApplication
        ipc_app = QCoreApplication.instance() or QCoreApplication(qt_argv)
        try:
            restarted = route_existing_instance(single_instance, args)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if not restarted:
            return 0
        # Do not retain a QCoreApplication before creating the primary QApplication.
        import shiboken6
        shiboken6.delete(ipc_app)
    atexit.register(single_instance.release)

    # 设置工作目录为运行方式位置
    if getattr(sys, "frozen", False):
        os.chdir(os.path.dirname(sys.executable))
        os.environ["MAAFW_BINARY_PATH"] = os.getcwd()
    else:
        os.chdir(os.path.dirname(os.path.abspath(__file__)))


    def _migrate_ui_plugins_early() -> None:
        """在 MaaFW 初始化前迁移 UI 插件，避免与原生 plugins 混用。"""
        cwd = Path(os.getcwd())
        target_dir = cwd / "app" / "plugins"
        target_dir.mkdir(parents=True, exist_ok=True)

        for legacy_dir in (cwd / "plugins", cwd / "ui_plugins"):
            if not legacy_dir.is_dir():
                continue
            for file_path in legacy_dir.glob("*.py"):
                if not file_path.is_file() or file_path.name.startswith("_"):
                    continue
                target_path = target_dir / file_path.name
                if target_path.exists():
                    continue
                try:
                    shutil.move(str(file_path), str(target_path))
                except Exception:
                    # 启动早期不阻断主流程，失败会在主窗口阶段再次尝试迁移并记录日志。
                    pass


    from pathlib import Path

    _migrate_ui_plugins_early()


    from app.utils.logger import logger
    from qasync import QEventLoop, asyncio

    # 应用qasync Windows平台补丁
    import app.utils.qasync_patch
    from qfluentwidgets import ConfigItem, FluentTranslator
    from PySide6.QtCore import Qt, QTranslator
    from PySide6.QtWidgets import QApplication


    from app.common.__version__ import __version__
    from app.common.config import cfg
    from app.view.main_window.main_window import MainWindow
    from app.common.config import Language
    from app.utils.crypto import crypto_manager
    from app.utils.ts_translator import TsTranslator



    logger.info(f"MFW 版本:{__version__}")
    logger.info(f"当前工作目录: {os.getcwd()}")

    import faulthandler

    log_dir = Path("debug")
    log_dir.mkdir(exist_ok=True)
    crash_log = open(log_dir / "crash.log", "a", encoding="utf-8")
    faulthandler.enable(file=crash_log, all_threads=True)
    # 检查并加载密钥
    crypto_manager.ensure_key_exists()

    # 全局异常钩子
    def global_except_hook(exc_type, exc_value, exc_traceback):
        logger.exception(
            "未捕获的全局异常:", exc_info=(exc_type, exc_value, exc_traceback)
        )
        # 显示异常弹窗
        try:
            from app.utils.startup_dialog import show_uncaught_exception_dialog

            show_uncaught_exception_dialog(exc_type, exc_value, exc_traceback)
        except Exception as dialog_err:
            # 弹窗失败时仅记录日志，避免递归
            logger.error(f"显示异常弹窗失败: {dialog_err}")

    sys.excepthook = global_except_hook

    # DPI缩放配置
    if cfg.get(cfg.dpiScale) != "Auto":
        os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
        os.environ["QT_SCALE_FACTOR"] = str(cfg.get(cfg.dpiScale))

    # 首次启动时自动检测系统语言
    from app.common.config import init_language_on_first_run

    init_language_on_first_run()

    # 创建Qt应用实例
    app = QApplication(qt_argv)
    app.setAttribute(Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings)

    from app.common.theme_manager import apply_theme_from_config

    apply_theme_from_config()

    # 国际化配置
    locale: ConfigItem = cfg.get(cfg.language)
    translator = FluentTranslator(locale.value)
    galleryTranslator = QTranslator()
    fallbackTsTranslator = TsTranslator()

    def _load_gallery_translation(qm_name: str, ts_name: str, log_name: str) -> bool:
        """优先加载 qm，失败时回退加载 ts。"""
        qm_path = os.path.join(".", "app", "i18n", qm_name)
        if galleryTranslator.load(qm_path):
            logger.info(f"加载{log_name}翻译(qm)")
            return True

        ts_path = os.path.join(".", "app", "i18n", ts_name)
        if fallbackTsTranslator.load_ts(ts_path):
            app.installTranslator(fallbackTsTranslator)
            logger.info(f"加载{log_name}翻译(ts回退)")
            return True

        logger.warning(f"未找到可用的{log_name}翻译文件: {qm_path} / {ts_path}")
        return False

    # 确定语言代码
    language_code = "zh_cn"  # 默认中文
    if locale == Language.CHINESE_SIMPLIFIED:
        _load_gallery_translation("i18n.zh_CN.qm", "i18n.zh_CN.ts", "简体中文")
        language_code = "zh_cn"
    elif locale == Language.CHINESE_TRADITIONAL:
        _load_gallery_translation("i18n.zh_TW.qm", "i18n.zh_TW.ts", "繁体中文")
        language_code = "zh_tw"
    elif locale == Language.ENGLISH:
        language_code = "en_us"
        logger.info("加载英文翻译")
    elif locale == Language.JAPANESE:
        _load_gallery_translation("i18n.ja_JP.qm", "i18n.ja_JP.ts", "日语")
        language_code = "ja_jp"
    app.installTranslator(translator)
    app.installTranslator(galleryTranslator)

    # 尝试导入 maa 库，检测是否缺少 VC++ Redistributable
    try:
        import maa
        from maa.context import Context
        from maa.custom_action import CustomAction
        from maa.custom_recognition import CustomRecognition
    except (ImportError, OSError) as e:
        error_msg = str(e).lower()
        # 检测是否是 DLL 加载失败或 VC++ 相关错误
        if any(
            keyword in error_msg
            for keyword in [
                "dll",
                "vcruntime",
                "msvcp",
                "api-ms-win",
                "找不到指定的模块",
                "specified module could not be found",
                "failed to load",
                "cannot load",
            ]
        ):
            from app.utils.startup_dialog import show_vcredist_missing_dialog

            show_vcredist_missing_dialog()
        else:
            # 其他导入错误，正常抛出
            raise

    # 异步事件循环初始化
    loop = QEventLoop(app)

    # 异步异常处理
    def handle_async_exception(loop, context):
        logger.exception("异步任务异常:", exc_info=context.get("exception"))

    loop.set_exception_handler(handle_async_exception)

    asyncio.set_event_loop(loop)

    # 初始化 GPU 信息缓存
    try:
        from app.utils.gpu_cache import gpu_cache

        gpu_cache.initialize()
    except Exception as e:
        logger.warning(f"GPU 信息缓存初始化失败，忽略: {e}")

    from app.core.service.app_command_dispatcher import AppCommandDispatcher
    from app.utils.single_instance import startup_request

    dispatcher = AppCommandDispatcher(loop)

    def submit_startup_run():
        from app.ipc.protocol import IpcCommand, IpcRequest
        request = initial_request if args.direct_run else IpcRequest(IpcCommand.RUN, {"config_id": args.config_id})
        response = dispatcher.submit_startup(request)
        if not response.succeeded:
            logger.warning("Startup command rejected: %s", response.code)

    def startup_ready():
        dispatcher.set_ready()
        if not args.direct_run and args.config_id:
            dispatcher.submit(initial_request)

    # 创建主窗口
    w = MainWindow(
        loop=loop,
        auto_run=args.direct_run,
        switch_config_id=args.config_id,
        startup_schedule_id=args.schedule_id,
        force_enable_test=args.enable_dev,
        startup_command_submitter=submit_startup_run,
        startup_ready_callback=startup_ready,
    )
    dispatcher.attach_window(w, ready=False)
    if not single_instance.start_activation_server(dispatcher.submit, app):
        logger.warning("Single-instance IPC server could not start")
    w.show()

    # 连接应用退出信号到事件循环停止
    app.aboutToQuit.connect(loop.stop)

    # 运行事件循环
    with loop:
        loop.run_forever()
        logger.debug("关闭异步任务完成")

        # Cancel all pending tasks before closing the loop
        try:
            # Get and cancel all pending tasks
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()

            # Wait for all tasks to be cancelled (gather handles empty list safely)
            if pending:
                loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )

            # Double-check for any remaining tasks created during cancellation
            remaining = asyncio.all_tasks(loop)
            if remaining:
                logger.warning(f"发现 {len(remaining)} 个未取消的任务，正在强制取消")
                for task in remaining:
                    task.cancel()
                loop.run_until_complete(
                    asyncio.gather(*remaining, return_exceptions=True)
                )
        except Exception as e:
            logger.warning(f"取消待处理任务时出错: {e}")

    single_instance.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(_run())
