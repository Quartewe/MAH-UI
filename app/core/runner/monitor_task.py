import asyncio

from app.core.runner.task_flow import TaskFlowRunner
from app.core.service.Task_Service import TaskService
from app.core.service.Config_Service import ConfigService


class MonitorTask(TaskFlowRunner):
    """监控任务"""

    def __init__(
        self,
        task_service: TaskService,
        config_service: ConfigService,
    ):
        super().__init__(task_service, config_service, None)
        self.screen_pixmap = None

    async def _connect(self):
        from app.common.constants import _CONTROLLER_

        if self._shutdown_requested or self._execution_task is not None:
            return False
        controller_cfg = self.task_service.get_task(_CONTROLLER_)
        if not controller_cfg:
            raise ValueError("未找到基础预配置任务")
        self._execution_task = asyncio.current_task()
        self.need_stop = False
        self._stop_future = None
        try:
            return await self.connect_device(controller_cfg.task_option)
        finally:
            self._execution_task = None
