"""活动准入与 Path 独占的隔离回归，不运行真实任务。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from app.services.runtime_activity import RuntimeActivity, RuntimeBusyError, RuntimeWaitTimeout


def test_busy_refresh_is_rejected_without_closing_work_admission():
    gate = RuntimeActivity()
    lease = gate.try_acquire("生成")
    with pytest.raises(RuntimeBusyError) as caught:
        with gate.refresh():
            pytest.fail("繁忙时不应取得独占")
    assert caught.value.status == "busy"
    assert caught.value.active == {"生成": 1}
    assert gate.try_acquire("查询") is not None
    lease.release()


def test_refresh_blocks_new_work_but_not_snapshot_and_releases_after_error():
    gate = RuntimeActivity()
    entered, requested = Event(), Event()

    def work():
        requested.set()
        with gate.operation("查询"):
            entered.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(ValueError):
            with gate.refresh():
                future = pool.submit(work)
                assert requested.wait(1)
                assert not entered.wait(0.05)
                assert gate.snapshot()["refreshing"]
                assert gate.try_acquire("生成") is None
                with pytest.raises(RuntimeWaitTimeout):
                    with gate.operation("查询", timeout=0.01):
                        pass
                raise ValueError("模拟检测失败")
        future.result(timeout=1)
    assert entered.is_set()
    assert gate.snapshot() == {"refreshing": False, "active": {}}


def test_cross_thread_handoff_nested_operation_and_duplicate_release():
    gate = RuntimeActivity()
    lease = gate.try_acquire("生成")
    assert lease is not None

    def work():
        with gate.adopt(lease):
            with gate.operation("查询"):
                assert gate.snapshot()["active"] == {"生成": 1}
                with pytest.raises(RuntimeBusyError):
                    with gate.refresh():
                        pass
        lease.release()
        lease.release()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(work).result(timeout=1)
    assert not gate.snapshot()["active"]
    with gate.refresh():
        with pytest.raises(RuntimeBusyError) as caught:
            with gate.refresh():
                pass
        assert caught.value.status == "checking"
