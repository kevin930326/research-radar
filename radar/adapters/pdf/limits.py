"""讀 PDF 的子行程要設的位址空間上限（Linux，ADR-0078「子行程的記憶體上限」）。

只有算式，不 import pypdf（測試與父行程 import 它不會載入 pypdf）。

上限 ＝ 現在的位址空間 ＋（記憶體上限 − 現在實際用到的記憶體）。意思是：從這一刻起，位址空間
最多再長「還剩下的記憶體額度」那麼多。新配置的記憶體一定先佔位址空間、寫進去才變成實際用到的記憶體，
所以實際用到的記憶體最多長到「上限＋已經佔了位址空間但還沒用到的那一塊」（執行緒的堆疊、malloc
預留的空間；`MALLOC_ARENA_MAX=1` 讓後者只有一塊）。這是近似，不是保證：數字的實際對應第二個 PR 量過
再定案。

設不了就回 None（呼叫端不讀這一份）：
- 讀不到現在的位址空間（`/proc/self/statm`）。
- 算出來的上限比這個行程已經有的硬上限高（降不了的硬上限只能更低，設下去會失敗）。
"""


def plan_address_space_limit(
    *, current: int | None, peak_rss: int, limit: int, hard: int, unlimited: int
) -> int | None:
    """位址空間上限要設多少位元組；設不了回 None。

    Args:
        current: 現在的位址空間（位元組）；讀不到是 None。
        peak_rss: 現在實際用到的記憶體（位元組；Linux 是 `/proc/self/statm` 的現值，不是
            `ru_maxrss`：exec 之後它帶著父行程的峰值）。
        limit: 記憶體上限（位元組）。
        hard: 這個行程現在的位址空間硬上限（`getrlimit` 的第二個值）。
        unlimited: 代表「沒有上限」的值（`resource.RLIM_INFINITY`）。
    """
    if current is None or current < 0 or peak_rss < 0 or limit < 1:
        return None
    ceiling = current + max(limit - peak_rss, 0)
    if hard != unlimited and ceiling > hard:
        return None
    return ceiling
