"""成員私下加入的論文上，修正分類的紀錄只有本人讀得到（Kevin 2026-12-18 決定 4、ADR-0013 補記）。

- `paper.origin` 是 `import` 或 `manual` 的論文：成員讀歷史（GET）與送出修正（POST）的回應裡，只有
  自己的紀錄；別人的姓名、成員 ID、理由一筆都不回，日誌也沒有。有效的分類值與「已核對」不變：
  看得到這篇的人照樣看到改後的結果。之後這篇變成全實驗室看得到（`lab_visible`）也不放寬。
- `manual`（手填書目）的論文不做 AI 分類，API 不收修正（`no_ai_classification`）；這裡直接寫修正
  事件，證明讀的那一邊同樣擋住。
- 對照：`tracked`、`expansion` 的論文，兩位成員互相看得到。
- 維運身分（`SystemViewer`：管理指令）讀得到全部；意見不同的管理清單照舊列出每一位。

三位成員經開發環境的假登入取得真的 session（路由用正式的 `install_api_routes`，做法同
`test_classification_fix_api.py`）。資料全是測試自己編的。
"""

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from structlog.testing import capture_logs

from radar.domain.judgments import ActorRole, classification_fix
from radar.domain.library import AddedVia
from radar.domain.taxonomy import TaxonomyField
from radar.domain.viewer import SystemViewer
from radar.repo.db import Database
from radar.repo.judgments import create_judgment_event, list_classification_fix_events
from radar.repo.library import create_library_item
from radar.services.judgments import list_classification_disagreements
from tests.database import TestDatabase, migrate
from tests.integration.test_classification_fix_api import NEW, OTHER_PICK, Api
from tests.integration.test_effective_views import insert_classification
from tests.llm_support import create_hidden_paper, create_paper, execute

OTHER_REASON = "乙私下的理由"
OWNER_REASON = "甲自己的理由"
THIRD_EMAIL = "fix.third@example.org"


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=2)


@pytest.fixture
def api(database: Database) -> Api:
    return Api(database)


def _private_paper(db: TestDatabase, database: Database, origin: str) -> uuid.UUID:
    """一篇成員私下加入的論文（`lab_visible` 為假、不在追蹤範圍），AI 分類 e_commerce／experiment
    （`manual` 的論文照 `plan_for` 不分類，論文頁讀不到這一份）。"""
    paper = create_hidden_paper(database, title="Fake privately added paper")
    if origin != "import":
        execute(db, "UPDATE paper SET origin = %s WHERE id = %s", origin, paper)
    assert execute(db, "SELECT origin, lab_visible FROM paper WHERE id = %s", paper) == [
        (origin, False)
    ]
    insert_classification(db, paper, ["e_commerce"], ["experiment"])
    return paper


def _add(database: Database, member: uuid.UUID, paper: uuid.UUID) -> None:
    with database.transaction() as connection:
        create_library_item(
            connection, SystemViewer(), owner_id=member, paper_id=paper, added_via=AddedVia.MANUAL
        )


def _fix(
    api: Api,
    database: Database,
    paper: uuid.UUID,
    member: tuple[uuid.UUID, str],
    origin: str,
    pick: dict[str, Any],
) -> Any:
    """`member`（成員 ID, session）修正一次。`import` 走 API、回 POST 的回應；`manual` 沒有 AI
    分類、API 不收（`no_ai_classification`），直接寫主題、方法兩筆修正事件、回 None。"""
    member_id, token = member
    if origin != "manual":
        response = api.fix(paper, token, pick)
        assert response.status_code == 200, response.text
        return response
    at = datetime.now(UTC)  # 兩欄同一個時間（歷史照時間併成一次修正）
    with database.transaction() as connection:
        for field, keys in (
            (TaxonomyField.TOPIC, pick["topic"]),
            (TaxonomyField.METHOD, pick["method"]),
        ):
            create_judgment_event(
                connection,
                classification_fix(
                    member_id=member_id,
                    actor_role=ActorRole.MEMBER,
                    paper_id=paper,
                    field=field,
                    keys=keys,
                    reason=pick.get("reason"),
                ),
                created_at=at,
            )
    return None


def _names(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [entry["member_name"] for entry in response.json()["history"]]


def _reasons(response: Any) -> list[str | None]:
    return [entry["reason"] for entry in response.json()["history"]]


def _owner(api: Api) -> tuple[uuid.UUID, str]:
    return api.owner_id, api.owner_token


def _other(api: Api) -> tuple[uuid.UUID, str]:
    return api.other_id, api.other_token


def _secrets(api: Api, who: str) -> tuple[str, ...]:
    """`who`（owner／other）的姓名、成員 ID、理由：別人的回應與日誌裡不能出現。"""
    if who == "other":
        return ("測試乙", str(api.other_id), OTHER_REASON)
    return ("測試甲", str(api.owner_id), OWNER_REASON)


def _topic(response: Any) -> list[str]:
    return list(response.json()["classification"]["value"]["topic"]["keys"])


def _verified(response: Any) -> bool:
    return bool(response.json()["classification"]["provenance"]["human_verified"])


OWNER_PICK = {**NEW, "reason": OWNER_REASON}
OTHER_FIX = {**OTHER_PICK, "reason": OTHER_REASON}
FIXED_BY_OWNER = ["digital_platforms", "e_commerce"]


def test_on_an_imported_paper_each_member_reads_only_their_own_fixes(
    api: Api, db: TestDatabase, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    paper = _private_paper(db, database, "import")
    _add(database, api.other_id, paper)
    assert _names(_fix(api, database, paper, _other(api), "import", OTHER_FIX)) == ["測試乙"]

    # 甲之後也把這一篇加進文獻庫：讀得到改後的分類與「已核對」，讀不到乙的紀錄。
    _add(database, api.owner_id, paper)
    caplog.set_level(logging.DEBUG)
    with capture_logs() as logs:
        read = api.history(paper, api.owner_token)
        page = api.paper(paper, api.owner_token)
        written = api.fix(paper, api.owner_token, OWNER_PICK)
        again = api.history(paper, api.owner_token)

    assert _names(read) == []
    assert _topic(read) == ["social_media_communities"]
    assert read.json()["classification"]["value"]["topic"]["human_verified"] is True
    assert _verified(read) is True
    assert page.status_code == 200
    assert _topic(page) == ["social_media_communities"]
    assert _verified(page) is True
    # 甲自己再修正：送出（POST）的回應與之後讀到的，都只有甲自己的。
    assert _names(written) == ["測試甲"]
    assert _reasons(written) == [OWNER_REASON]
    assert _topic(written) == FIXED_BY_OWNER
    assert _names(again) == ["測試甲"]
    for response in (read, page, written, again):
        for text in _secrets(api, "other"):
            assert text not in response.text
    logged = repr(logs) + caplog.text
    assert str(paper) in logged  # 確實抓到了這幾次請求的日誌
    for text in _secrets(api, "other"):
        assert text not in logged

    # 乙也只看到自己的；甲的姓名、ID、理由不在乙的回應裡。有效值是最新那一筆（甲的）。
    other_read = api.history(paper, api.other_token)
    assert _names(other_read) == ["測試乙"]
    assert _reasons(other_read) == [OTHER_REASON]
    assert _topic(other_read) == FIXED_BY_OWNER
    for text in _secrets(api, "owner"):
        assert text not in other_read.text


def test_on_a_manual_paper_each_member_reads_only_their_own_fixes(
    api: Api, db: TestDatabase, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    paper = _private_paper(db, database, "manual")
    _add(database, api.other_id, paper)
    _add(database, api.owner_id, paper)
    _fix(api, database, paper, _other(api), "manual", OTHER_FIX)

    caplog.set_level(logging.DEBUG)
    with capture_logs() as logs:
        read = api.history(paper, api.owner_token)
        refused = api.fix(paper, api.owner_token, OWNER_PICK)

    assert _names(read) == []
    # 手填書目沒有 AI 分類：API 不收修正（和「分類沒有成功」同一個代碼），什麼都不寫。
    assert refused.status_code == 422
    assert refused.json()["code"] == "request_invalid"
    for response in (read, refused):
        for text in _secrets(api, "other"):
            assert text not in response.text
    logged = repr(logs) + caplog.text
    assert str(paper) in logged
    for text in _secrets(api, "other"):
        assert text not in logged

    _fix(api, database, paper, _owner(api), "manual", OWNER_PICK)
    owner_read = api.history(paper, api.owner_token)
    other_read = api.history(paper, api.other_token)

    assert _names(owner_read) == ["測試甲"]
    assert _reasons(owner_read) == [OWNER_REASON]
    assert _names(other_read) == ["測試乙"]
    assert _reasons(other_read) == [OTHER_REASON]
    for text in _secrets(api, "other"):
        assert text not in owner_read.text
    for text in _secrets(api, "owner"):
        assert text not in other_read.text


@pytest.mark.parametrize("origin", ["import", "manual"])
def test_after_the_paper_becomes_lab_visible_nobody_reads_the_others(
    api: Api, db: TestDatabase, database: Database, origin: str
) -> None:
    paper = _private_paper(db, database, origin)
    _add(database, api.other_id, paper)
    _add(database, api.owner_id, paper)
    _fix(api, database, paper, _other(api), origin, OTHER_FIX)
    _fix(api, database, paper, _owner(api), origin, OWNER_PICK)
    # 例如每週規劃把它算進追蹤範圍、或有人分享：全實驗室看得到之後也不放寬。
    execute(db, "UPDATE paper SET lab_visible = true WHERE id = %s", paper)
    third = api._log_in(database, THIRD_EMAIL, "測試丙")

    third_read = api.history(paper, third[1])
    owner_read = api.history(paper, api.owner_token)
    other_read = api.history(paper, api.other_token)

    assert _names(third_read) == []
    for text in _secrets(api, "owner") + _secrets(api, "other"):
        assert text not in third_read.text
    assert _names(owner_read) == ["測試甲"]
    assert _names(other_read) == ["測試乙"]
    if origin == "import":
        # 有效值與「已核對」照樣給丙看。
        assert _topic(third_read) == FIXED_BY_OWNER
        assert _verified(third_read) is True
    # 丙自己修正之後，丙也只看到自己的；甲、乙看不到丙。
    _fix(
        api,
        database,
        paper,
        third,
        origin,
        {"topic": ["e_commerce"], "method": ["survey_sem"], "reason": None},
    )
    assert _names(api.history(paper, third[1])) == ["測試丙"]
    for token in (api.owner_token, api.other_token):
        response = api.history(paper, token)
        assert "測試丙" not in response.text
        assert str(third[0]) not in response.text


@pytest.mark.parametrize("origin", ["tracked", "expansion"])
def test_on_a_tracked_or_expansion_paper_members_read_each_others_fixes(
    api: Api, db: TestDatabase, database: Database, origin: str
) -> None:
    paper = create_paper(database, title="Fake tracked paper")
    if origin != "tracked":
        execute(db, "UPDATE paper SET origin = %s WHERE id = %s", origin, paper)
    assert execute(db, "SELECT origin, lab_visible FROM paper WHERE id = %s", paper) == [
        (origin, True)
    ]
    insert_classification(db, paper, ["e_commerce"], ["experiment"])
    _fix(api, database, paper, _other(api), origin, OTHER_FIX)

    written = api.fix(paper, api.owner_token, OWNER_PICK)

    assert _names(written) == ["測試甲", "測試乙"]
    assert _names(api.history(paper, api.owner_token)) == ["測試甲", "測試乙"]
    other_read = api.history(paper, api.other_token)
    assert _names(other_read) == ["測試甲", "測試乙"]
    assert _reasons(other_read) == [OWNER_REASON, OTHER_REASON]


@pytest.mark.parametrize("origin", ["import", "manual"])
def test_the_system_viewer_reads_every_fix_on_a_privately_added_paper(
    api: Api, db: TestDatabase, database: Database, origin: str
) -> None:
    paper = _private_paper(db, database, origin)
    _add(database, api.other_id, paper)
    _add(database, api.owner_id, paper)
    _fix(api, database, paper, _other(api), origin, OTHER_FIX)
    _fix(api, database, paper, _owner(api), origin, OWNER_PICK)

    with database.transaction() as connection:
        events = list_classification_fix_events(SystemViewer(), connection, [paper])
    disagreements = list_classification_disagreements(SystemViewer(), database)

    # 主題、方法各一筆，兩位成員都在。
    assert sorted((e.member_name, e.field.value, e.reason) for e in events) == [
        ("測試乙", "method", OTHER_REASON),
        ("測試乙", "topic", OTHER_REASON),
        ("測試甲", "method", OWNER_REASON),
        ("測試甲", "topic", OWNER_REASON),
    ]
    # 意見不同的管理清單不動：兩位都列出來。
    [disagreement] = disagreements
    assert disagreement.paper_id == paper
    assert {pick.member_name for pick in disagreement.picks} == {"測試甲", "測試乙"}
