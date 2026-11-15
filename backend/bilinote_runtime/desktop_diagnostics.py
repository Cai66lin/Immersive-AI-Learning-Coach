"""项目桌面诊断只发固定事件与类别；不接收日志原文或业务内容。"""

import json
import os
import sys
import threading

PREFIX = 'BILINOTE_DIAG_V1 '
EVENTS = frozenset(('starting', 'ready', 'request_failed', 'stopping', 'close_failed'))
CATEGORIES = frozenset(('none', 'operation_failed', 'storage_unavailable', 'request_rejected',
                        'activity_not_settled', 'timeout', 'diagnostic_unavailable'))
_lock = threading.Lock()


def emit(event, category='none', *, stream=None, environ=None):
    values = os.environ if environ is None else environ
    if values.get('BILINOTE_PROFILE') != 'development' or values.get('BILINOTE_DESKTOP_DIAGNOSTICS') != '1':
        return False
    if event not in EVENTS or category not in CATEGORIES:
        return False
    try:
        with _lock:
            target = sys.stderr if stream is None else stream
            target.write(PREFIX + json.dumps({'event': event, 'category': category}, separators=(',', ':')) + '\n')
            target.flush()
        return True
    except (OSError, ValueError):
        return False


def failure(error):
    """只看受限异常类型与固定类别，不读取异常文本、请求或响应。"""
    if isinstance(error, TimeoutError):
        return 'timeout'
    code = getattr(error, 'code', None)
    if code in ('activity_not_settled', 'save_not_settled', 'repository_closing'):
        return 'activity_not_settled'
    if code in ('disk_space', 'resource_missing', 'resource_integrity', 'repository_not_ready') or isinstance(error, OSError):
        return 'storage_unavailable'
    return 'operation_failed'
