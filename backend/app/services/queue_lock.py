"""同数据目录的作业账本只允许一个活跃调度器，防止重启恢复误伤其他实例。"""
import os
from pathlib import Path


class QueueLock:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._file = open(path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self._file.seek(0, os.SEEK_END)
                if self._file.tell() == 0:
                    self._file.write(b"0")
                    self._file.flush()
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as cause:
            self._file.close()
            raise RuntimeError("此数据目录的任务队列已被其他后端使用，请先关闭另一实例") from cause

    def close(self):
        if not self._file.closed:
            self._file.close()
