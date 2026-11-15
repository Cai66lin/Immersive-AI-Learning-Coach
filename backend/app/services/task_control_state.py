"""任务控制是正常流程信号，不作为生成或补图失败处理。"""


class TaskControlSignal(Exception):
    pass


class TaskPaused(TaskControlSignal):
    pass


class TaskCancelled(TaskControlSignal):
    pass


class TaskInterrupted(TaskControlSignal):
    pass


class CheckpointInvalid(RuntimeError):
    pass
