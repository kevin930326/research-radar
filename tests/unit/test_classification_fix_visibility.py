"""分類修正紀錄哪幾筆讀得到的 SQL 條件（`repo/visibility.visible_classification_fix_events`，Kevin
2026-12-18 決定 4）。對真的資料庫的行為見 `tests/integration/test_classification_fix_private.py`。

- 成員：論文的 `origin` 不是 `import`／`manual`，或這筆是自己的；成員 ID 以標準寫法的 UUID 常值
  組進去。
- 維運身分：全部。公開身分與其他東西：直接丟錯。
- 別名只收小寫識別字，也不能和可見條件子查詢的別名相同。
"""

import uuid

import pytest

from radar.domain.viewer import MemberViewer, PublicViewer, SystemViewer
from radar.repo.visibility import visible_classification_fix_events

MEMBER = uuid.UUID("01900000-0000-7000-8000-000000000001")


def test_a_member_reads_shared_papers_or_their_own_fixes() -> None:
    condition = visible_classification_fix_events(
        MemberViewer(member_id=MEMBER, is_admin=False), paper_alias="p", event_alias="ev"
    )

    assert condition == (
        f"(\"p\".origin NOT IN ('import', 'manual') OR \"ev\".member_id = '{MEMBER}'::uuid)"
    )


def test_an_admin_member_is_limited_the_same_way() -> None:
    member = visible_classification_fix_events(MemberViewer(member_id=MEMBER, is_admin=False))
    admin = visible_classification_fix_events(MemberViewer(member_id=MEMBER, is_admin=True))

    assert admin == member
    assert '"paper".origin' in admin
    assert '"j".member_id' in admin


def test_the_system_viewer_reads_every_fix() -> None:
    assert visible_classification_fix_events(SystemViewer()) == "TRUE"


@pytest.mark.parametrize("viewer", [PublicViewer(), object()])
def test_the_public_viewer_never_gets_a_condition(viewer: object) -> None:
    with pytest.raises(TypeError, match="成員"):
        visible_classification_fix_events(viewer)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "aliases",
    [
        {"paper_alias": "Paper"},
        {"event_alias": "j; DROP TABLE judgment_event"},
        {"paper_alias": "visible_library"},
        {"event_alias": "visible_counted"},
    ],
)
def test_bad_aliases_are_refused(aliases: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="別名"):
        visible_classification_fix_events(
            MemberViewer(member_id=MEMBER, is_admin=False),
            **aliases,  # type: ignore[arg-type]
        )
