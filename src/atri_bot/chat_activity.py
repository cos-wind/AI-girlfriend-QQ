"""进程内提示：有聊天回复在等模型时，后台整理/提炼先让路。

推理锁是跨进程文件锁，只能排队、不能抢占。后台的知识卡片/提炼任务如果在
聊天回复之前拿到锁，回复就要等它整段跑完（实测 30–60 秒）。这里用一个
进程内计数让后台模型调用在聊天进行时先等一等，把锁让给用户可见的回复。

计数而非布尔：同一进程里 QQ 的多个会话可以并行，桌面的一次请求内部也可能
嵌套（导入回复外层置忙 + 引擎自置忙）。用布尔值时内层结束会把外层的让路
信号提前清掉，后台任务就又能插到还没跑完的回复前面。
"""
from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_depth = 0


def begin() -> None:
    """进入一次可见的回复轮次。必须在 ``finally`` 里配对 ``end()``。"""

    global _depth
    with _lock:
        _depth += 1


def end() -> None:
    """退出一轮回复。多退一次不会把计数压成负数。"""

    global _depth
    with _lock:
        if _depth > 0:
            _depth -= 1


def set_busy(value: bool) -> None:
    """兼容旧调用点：True/False 对应进入/退出一次。"""

    if value:
        begin()
    else:
        end()


def busy() -> bool:
    with _lock:
        return _depth > 0


def wait_idle(timeout: float = 120.0) -> None:
    deadline = time.monotonic() + max(0.0, timeout)
    while busy() and time.monotonic() < deadline:
        time.sleep(0.4)
