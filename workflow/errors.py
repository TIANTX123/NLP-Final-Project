"""与业务执行失败分开的状态保存异常。"""


class SessionSaveError(OSError):
    """内存保留最新状态，暂停推进后可以只重试保存。"""
