"""權限框架的 `EndpointRequest`（Story 6.2 加的欄位）只會讓檢查更嚴：

- 成員 A 自己送的對照只准 200 或 201（設成 404 之類，「主人自己也拿得到」這道對照就失效了）。
- 原始內容（`content`）與 JSON 本文（`body`）只能給一個。
"""

import pytest

from tests.permissions.framework import OWNER_STATUSES, EndpointRequest


@pytest.mark.parametrize("status", sorted(OWNER_STATUSES))
def test_owner_status_accepts_ok_and_created(status: int) -> None:
    assert EndpointRequest(owner_status=status).owner_status == status


@pytest.mark.parametrize("status", [204, 202, 400, 403, 404, 409, 422, 500])
def test_owner_status_rejects_anything_else(status: int) -> None:
    with pytest.raises(ValueError, match="owner_status"):
        EndpointRequest(owner_status=status)


def test_owner_statuses_are_exactly_ok_and_created() -> None:
    assert frozenset({200, 201}) == OWNER_STATUSES


def test_content_and_body_cannot_both_be_given() -> None:
    with pytest.raises(ValueError, match="content"):
        EndpointRequest(content=b"%PDF-1.7", body={"x": 1})
