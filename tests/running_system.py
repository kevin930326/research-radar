"""開發者自己正在用的那一套系統聽的埠：測試開的子行程不受 pytest 的連線限制，啟動之前先在這裡擋
（Story 15.1）。用到本機 API 的測試檔不准自己寫這個數字（守門測試
`tests/arch/test_local_api_tests_base_url.py`），所以單獨放一個檔。
"""

import re
from collections.abc import Sequence

_RUNNING_SYSTEM = re.compile(r":0*8000(?!\d)")


def refuse_running_system(command: Sequence[str]) -> None:
    """指令裡有一個字指到那個埠，就不讓測試啟動它。"""
    if any(_RUNNING_SYSTEM.search(word) for word in command):
        raise AssertionError("測試不准連到開發者正在用的系統，要給自己開的隨機埠")
