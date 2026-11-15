"""进程环境切换门：工作持共享租约，空闲刷新持独占。"""

import threading
from contextlib import contextmanager
from functools import wraps


class RuntimeBusyError(RuntimeError):
    def __init__(self, status, active):
        self.status = status
        self.active = active
        message = "另一次环境检测正在执行" if status == "checking" else "存在执行中的活动，请空闲后重新检测：" + "、".join(active)
        super().__init__(message)


class RuntimeWaitTimeout(RuntimeError):
    def __init__(self):
        super().__init__("环境检测尚未结束，请稍后重试本次操作")


class ActivityLease:
    def __init__(self, gate, kind):
        self.gate = gate
        self.kind = kind
        self.released = False

    def release(self):
        with self.gate._condition:
            if self.released:
                return
            self.released = True
            self.gate._active[self.kind] -= 1
            if not self.gate._active[self.kind]:
                del self.gate._active[self.kind]
            self.gate._condition.notify_all()


class RuntimeActivity:
    def __init__(self):
        self._condition = threading.Condition(threading.RLock())
        self._active = {}
        self._refreshing = False
        self._local = threading.local()

    def snapshot(self):
        with self._condition:
            return {"refreshing": self._refreshing, "active": dict(self._active)}

    def try_acquire(self, kind):
        with self._condition:
            if self._refreshing:
                return None
            self._active[kind] = self._active.get(kind, 0) + 1
            return ActivityLease(self, kind)

    @contextmanager
    def adopt(self, lease):
        if lease.gate is not self or lease.released:
            raise ValueError("不能借用已释放或其他活动门的租约")
        previous = getattr(self._local, "lease", None)
        self._local.lease = lease
        try:
            yield lease
        finally:
            self._local.lease = previous

    @contextmanager
    def operation(self, kind, timeout=12):
        existing = getattr(self._local, "lease", None)
        if existing and not existing.released:
            yield existing
            return
        with self._condition:
            if not self._condition.wait_for(lambda: not self._refreshing, timeout=timeout):
                raise RuntimeWaitTimeout()
            lease = self.try_acquire(kind)
        try:
            with self.adopt(lease):
                yield lease
        finally:
            lease.release()

    @contextmanager
    def refresh(self):
        with self._condition:
            if self._refreshing or self._active:
                raise RuntimeBusyError("checking" if self._refreshing else "busy", dict(self._active))
            self._refreshing = True
        try:
            yield
        finally:
            with self._condition:
                self._refreshing = False
                self._condition.notify_all()


runtime_activity = RuntimeActivity()


def activity_guard(kind):
    """在业务异常捕获之外准入，避免超时被吞成空结果。"""
    def decorate(fn):
        @wraps(fn)
        def guarded(*args, **kwargs):
            with runtime_activity.operation(kind):
                return fn(*args, **kwargs)
        return guarded
    return decorate
