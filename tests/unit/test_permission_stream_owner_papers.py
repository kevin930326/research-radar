"""權限框架的串流對照：成員 A 的出處要剛好是用例建的論文（#217 留下的 M1、ADR-0076）。

只看「A 有出處」不夠：檢索找到的若是別篇（例如共用的論文），B 那邊的「看不到」就不是在證明 A 的
私人論文藏住了。這裡用測試自己組的串流與 ID 證明：出處是別篇、多一篇、少一篇、用例沒交出 ID 都會
失敗；剛好是用例建的那篇才過。不打任何端點。
"""

import uuid

import pytest

from tests.permissions.framework import (
    EndpointRequest,
    assert_owner_cited_case_papers,
    assert_stream_visible_to_owner,
)
from tests.unit.test_permission_stream_judgement import HIDDEN, OWNER_DONE, sse, stream

CASE_PAPER = str(uuid.UUID("00000000-0000-4000-8000-0000000000a1"))
OTHER_PAPER = str(uuid.UUID("00000000-0000-4000-8000-0000000000b2"))


def _citation(number: int, paper_id: str) -> tuple[str, dict[str, object]]:
    return ("citation", {"kind": "citation", "number": number, "paper_id": paper_id})


def _owner_cited(*paper_ids: str) -> frozenset[str]:
    """A 的串流（出處是 `paper_ids`）經既有的對照判定，回出處的論文 ID。"""
    citations = [_citation(number, paper_id) for number, paper_id in enumerate(paper_ids, 1)]
    return assert_stream_visible_to_owner(stream(sse(HIDDEN[0], *citations, OWNER_DONE)))


def test_the_case_paper_itself_passes() -> None:
    assert_owner_cited_case_papers(_owner_cited(CASE_PAPER), frozenset({CASE_PAPER}))


def test_a_citation_of_another_paper_fails() -> None:
    with pytest.raises(AssertionError, match="不是用例建的論文"):
        assert_owner_cited_case_papers(_owner_cited(OTHER_PAPER), frozenset({CASE_PAPER}))


def test_an_extra_citation_fails() -> None:
    with pytest.raises(AssertionError, match="不是用例建的論文"):
        assert_owner_cited_case_papers(
            _owner_cited(CASE_PAPER, OTHER_PAPER), frozenset({CASE_PAPER})
        )


def test_a_missing_case_paper_fails() -> None:
    with pytest.raises(AssertionError, match="不是用例建的論文"):
        assert_owner_cited_case_papers(
            _owner_cited(CASE_PAPER), frozenset({CASE_PAPER, OTHER_PAPER})
        )


def test_a_case_that_hands_over_no_paper_ids_fails() -> None:
    # 預設是空的：串流用例忘了交出 ID，換人測試不能默默只看「有出處」。
    assert EndpointRequest().owner_paper_ids == frozenset()
    with pytest.raises(AssertionError, match="owner_paper_ids"):
        assert_owner_cited_case_papers(_owner_cited(CASE_PAPER), EndpointRequest().owner_paper_ids)
