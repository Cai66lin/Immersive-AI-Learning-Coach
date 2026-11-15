"""可暂停调度核心：线程池只接收已领取且有名额的作业。"""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from app.services.media_health import MediaEnvironmentError
from app.services.runtime_activity import runtime_activity
from app.services.task_control_state import TaskPaused, TaskCancelled, TaskInterrupted


context = threading.local()
logger = logging.getLogger(__name__)


class QueueRuntime:
    def __init__(self, repository, handlers, health, workers=4, activity=None, on_success=None):
        self.repository = repository
        self.handlers = handlers
        self.on_success = on_success
        self.health = health
        self.activity = activity or runtime_activity
        self._condition = threading.Condition(threading.RLock())
        self._active = 0
        self._stopped = False
        self._exit_generation = 0
        self._exit_attempt = None
        self._claiming = False
        self._notification_revision = 0
        self.workers = max(1, min(workers, 16))
        self._pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="note-worker")
        self._unsubscribe = health.subscribe(self._on_health)
        self._on_health(health.snapshot())
        self._dispatcher = threading.Thread(target=self._dispatch, name="note-dispatch", daemon=True)

    def start(self):
        self._dispatcher.start()

    def _on_health(self, snapshot):
        self.repository.apply_environment_health(self.health.snapshot)
        self.notify()

    def notify(self):
        with self._condition:
            self._notification_revision += 1
            self._condition.notify_all()

    def exit_gate(self, attempt, preparing):
        """临时退出门禁不写用户设置，旧确认不能覆盖新尝试或复活已取消门禁。"""
        with self._condition:
            if attempt < self._exit_generation:
                return False
            if preparing and attempt == self._exit_generation and self._exit_attempt != attempt:
                return False
            self._exit_generation = attempt
            self._exit_attempt = attempt if preparing else None
            self._notification_revision += 1
            self._condition.notify_all()
            while preparing and self._claiming and self._exit_generation == attempt and self._exit_attempt == attempt:
                self._condition.wait()
            return self._exit_generation == attempt and self._exit_attempt == (attempt if preparing else None)

    def _dispatch(self):
        while True:
            with self._condition:
                if self._stopped:
                    return
                if self._exit_attempt is not None:
                    self._condition.wait()
                    continue
                if self._active >= self.workers:
                    self._condition.wait()
                    continue
                observed = self._notification_revision
            # 读取／领取账本时不持通知锁，避免提交方持仓库锁后通知发生倒序。
            if not self.repository.has_runnable():
                with self._condition:
                    if not self._stopped and self._notification_revision == observed:
                        self._condition.wait()
                continue
            with self._condition:
                if self._stopped or self._exit_attempt is not None or self._active >= self.workers:
                    continue
                self._claiming = True
            lease, job, submitted, submit_error = None, None, False, None
            try:
                lease = self.activity.try_acquire("生成／补图")
                job = self.repository.claim() if lease else None
                if job:
                    with self._condition:
                        if not self._stopped and self._exit_attempt is None:
                            self._active += 1
                            try:
                                self._pool.submit(self._execute, job, lease)
                                submitted = True
                            except Exception as error:
                                self._active -= 1
                                submit_error = error
                    if not submitted:
                        if submit_error is not None:
                            self.repository.finish(job["id"], "failed", f"无法提交工作线程：{submit_error}")
                        else:
                            # 领取过程中门禁生效：退回未开始作业，不消耗补图预算。
                            self.repository.park(job["id"], "退出准备期间暂不派发")
            finally:
                if lease and not submitted:
                    lease.release()
                with self._condition:
                    self._claiming = False
                    if self._stopped and self._active == 0 and getattr(self, "ownership", None):
                        self.ownership.close()
                    self._condition.notify_all()
            if not submitted:
                with self._condition:
                    if not self._stopped and self._notification_revision == observed:
                        # 仅外部活动租约竞争限时复查，稳定暂停没有空领取。
                        self._condition.wait(timeout=1 if lease is None else None)

    def _execute(self, job, lease):
        try:
            with self.activity.adopt(lease):
                self._execute_leased(job)
        finally:
            lease.release()
            # 名额释放通知可能早于活动租约释放，后者完成后必须再唤醒一次。
            self.notify()

    def _execute_leased(self, job):
        context.job = job
        context.repository = self.repository
        context.runtime = self
        binding = None
        try:
            canonical = getattr(self.repository, "note_repository", None)
            if canonical is not None:
                from contextlib import ExitStack
                from bilinote_runtime.note_repository.binding import bind_run
                from bilinote_runtime.note_repository.contracts import RepositoryError
                run = self.repository.canonical_run(job["task_id"], job["generation"])
                if run is None:
                    raise RepositoryError("run_context_required")
                manager = ExitStack()
                binding = manager
                manager.enter_context(bind_run(canonical, run["id"]))
                if job["kind"] == "repair":
                    manager.enter_context(canonical.activities.operation(job["task_id"]))
            from app.services.task_queue import control_checkpoint
            control_checkpoint(job["task_id"])
            if not self.repository.is_current(job["task_id"], job["generation"]):
                outcome = {"state": "cancelled"}
            else:
                outcome = self.handlers[job["kind"]](job) or {"state": "succeeded"}
            self.repository.finish(job["id"], outcome["state"], outcome.get("message", ""), outcome.get("payload"))
            # 成功提交后才通知可选消费者；通知失败不能反向改变生成终态。
            callback = getattr(self, "on_success", None)
            if outcome["state"] == "succeeded" and callback is not None:
                try:
                    if self.repository.is_current(job["task_id"], job["generation"]):
                        callback(job)
                except Exception as error:
                    logger.warning("成功提交后通知失败，类别=%s", type(error).__name__)
        except TaskPaused as error:
            self.repository.park(job["id"], str(error))
        except TaskCancelled as error:
            self.repository.finish(job["id"], "cancelled", str(error))
        except TaskInterrupted as error:
            self.repository.finish(job["id"], "interrupted", str(error))
        except MediaEnvironmentError as error:
            # 新验证可能已恢复环境，较早的异常回调不能重新盖掉最新健康状态。
            if self.health.snapshot()["status"] != "ok":
                self.repository.pause(error.as_dict())
            self.repository.finish(job["id"], "queued" if job["kind"] == "repair" else "failed", str(error))
        except Exception as error:
            logger.exception("排队作业执行失败：task_id=%s, kind=%s", job["task_id"], job["kind"])
            self.repository.finish(job["id"], "failed", str(error))
        finally:
            if binding is not None:
                binding.__exit__(None, None, None)
            context.job = None
            context.repository = None
            context.runtime = None
            with self._condition:
                self._active -= 1
                self._notification_revision += 1
                if self._stopped and not self._claiming and self._active == 0 and getattr(self, "ownership", None):
                    self.ownership.close()
                self._condition.notify_all()

    def close(self):
        self._unsubscribe()
        with self._condition:
            self._stopped = True
            self._condition.notify_all()
        if self._dispatcher.ident is not None and self._dispatcher.ident != threading.get_ident():
            self._dispatcher.join(timeout=2)
        # 新仓库独占锁不得在生成线程仍可能保存时释放；旧模式退出规则不变。
        canonical = getattr(self.repository, 'note_repository', None)
        self._pool.shutdown(wait=canonical is not None)
        with self._condition:
            if not self._claiming and self._active == 0 and getattr(self, "ownership", None):
                self.ownership.close()
