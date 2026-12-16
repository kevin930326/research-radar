"""排程工作的共同外殼：成功才送心跳（AD-15、ADR-0004 決定第 7 點）。"""

from collections.abc import Callable


def run_scheduled_job[T](
    check: str, work: Callable[[], T], send_heartbeat: Callable[[str], None]
) -> T:
    """執行 `work`；成功後用 `send_heartbeat` 送 `check`（這個排程的檢查名稱）一次。

    `work` 丟出的例外原樣往上丟、不送心跳：管理者因此收到「該報到沒報到」的通知。
    送心跳的函式自己處理送不出去的情況（只記錯誤），不會讓已經成功的工作變成失敗。
    """
    result = work()
    send_heartbeat(check)
    return result


def run_checked_scheduled_job[T](
    check: str,
    work: Callable[[], T],
    healthy: Callable[[T], bool],
    send_heartbeat: Callable[[str], None],
) -> T:
    """同 `run_scheduled_job`，但 `work` 正常結束也要 `healthy(結果)` 為真才送心跳（例如
    `poll-batches`：有錯誤、有批次卡在 `needs_attention` 或有論文等接續時不送，Story 2.11、
    ADR-0043）。不健康時由 `work` 自己記錯誤日誌。"""
    result = work()
    if healthy(result):
        send_heartbeat(check)
    return result
