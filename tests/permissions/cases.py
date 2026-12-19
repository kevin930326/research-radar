"""每個 API 端點的登記：送哪一份請求，以及（如果豁免換人測試）為什麼（Story 3.4、ADR-0047）。

**新增端點的 Story 要在這裡加一筆**，否則 `tests/unit/test_permission_coverage.py` 失敗：

- 會讀或改「某位成員的資料」的端點（例如 `GET /api/v1/library`、看得到私人論文的
  `GET /api/v1/papers/{paper_id}`）：不豁免。登記的函式先替成員 A 建好資料（整合測試的
  `ctx.extras["database"]` 是 `Database`），再回傳**一份**請求（`EndpointRequest`：路徑參數、查詢、
  本文）。框架用這一份請求，先以成員 B 的身分送（要得到 404 或空清單），再以成員 A 的身分送（對照，
  要拿得到），兩次都要打到登記的這個端點。能放文字的私人資料，請把 `CANARY` 放進去，金絲雀測試才
  查得到。
- 不碰任何成員資料、或只回呼叫者自己的資料：寫 `exempt="理由"` 與 `status=成員 B 打它的預期狀態碼`；
  登記的函式照樣要寫（金絲雀測試用，狀態碼不是預期的就失敗）。

同一個端點換一組參數就走另一條讀資料的路（例如 `GET /api/v1/papers` 的 `q`、`similar_to`）時，在
`PARAMETER_CASES` 另外登記（名稱 → 用例）；它們和登記表跑同一套換人與金絲雀測試
（`tests/integration/test_permissions.py`）。
"""

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Final
from urllib.parse import quote

from radar.adapters.fake import FakeEmbeddingProvider
from radar.domain.ai_outputs import InputKind
from radar.domain.contracts import (
    Provenance,
    QaAnswer,
    QaCitationSegment,
    QaNoAbstractItem,
    QaTextSegment,
)
from radar.domain.judgments import ActorRole, classification_fix
from radar.domain.library import AddedVia
from radar.domain.policy import CloudPolicy, ContentSource, clear_for_cloud
from radar.domain.qa import QaRoute
from radar.domain.taxonomy import TaxonomyField
from radar.domain.uploads import ManualEntry, UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.judgments import create_judgment_event
from radar.repo.library import create_library_item
from radar.repo.papers import create_manual
from radar.repo.qa_history import create_qa_log, upsert_qa_usage
from radar.repo.uploads import (
    create_pdf_file,
    create_upload_batch,
    create_upload_item,
    find_upload_batch,
    find_upload_item,
    update_upload_item_outcome,
    update_upload_item_reading,
    update_upload_item_stored,
)
from radar.services.library import remove_library_item
from radar.services.qa_history import usage_date
from radar.services.uploads import change_upload_item_status
from tests.integration.test_effective_views import insert_classification, insert_header
from tests.integration.test_retrieval import put_vector
from tests.llm_support import create_hidden_paper, create_paper, execute
from tests.pdf_samples import make_pdf
from tests.permissions.framework import (
    CANARY,
    Endpoint,
    EndpointCase,
    EndpointRegistry,
    EndpointRequest,
    PermissionContext,
)

REGISTRY = EndpointRegistry()


@REGISTRY.case("GET", "/healthz", exempt="不需要登入，只回行程活著；不讀任何成員資料", status=200)
def _healthz(_ctx: PermissionContext) -> EndpointRequest:
    return EndpointRequest()


@REGISTRY.case(
    "GET",
    "/readyz",
    exempt="不需要登入，只回資料庫連得上、遷移不落後；不讀成員資料",
    status=200,
)
def _readyz(_ctx: PermissionContext) -> EndpointRequest:
    return EndpointRequest()


@REGISTRY.case(
    "GET",
    "/api/v1/me",
    exempt="只回呼叫者自己的成員 ID 與名稱，不收別人的 ID，沒有別人的資料可拿",
    status=200,
)
def _me(_ctx: PermissionContext) -> EndpointRequest:
    return EndpointRequest()


@REGISTRY.case(
    "POST",
    "/api/v1/auth/logout",
    exempt="只刪呼叫者自己 cookie 對到的 session，不收成員 ID 或 session ID",
    status=204,
)
def _logout(_ctx: PermissionContext) -> EndpointRequest:
    return EndpointRequest()


@REGISTRY.case(
    "GET",
    "/api/v1/auth/fake-login",
    exempt=(
        "假登入的選人清單：開發環境依設計列出全部測試成員的名稱（不含 email），試用環境是空清單，"
        "正式環境沒有這個端點（ADR-0046）"
    ),
    status=200,
)
def _fake_login_options(_ctx: PermissionContext) -> EndpointRequest:
    return EndpointRequest()


@REGISTRY.case(
    "POST",
    "/api/v1/auth/fake-login",
    exempt=(
        "登入本身：開發環境選人登入就是它的用途，試用環境只讓管理者登入，正式環境沒有這個端點"
        "（ADR-0046）；回應只有轉回路徑"
    ),
    status=200,
)
def _fake_login(ctx: PermissionContext) -> EndpointRequest:
    return EndpointRequest(body={"member_id": ctx.other.member_id})


# --- 論文頁（Story 3.6、ADR-0048）---------------------------------------------------------------


def _private_paper_in_owner_library(ctx: PermissionContext) -> uuid.UUID:
    """成員 A 的私人論文（成員看不到：成員匯入、不在追蹤範圍），標題與摘要放金絲雀，以
    `added_via = upload` 放進 A 的文獻庫（成員自己加不了看不到的論文，所以直接呼叫 repo 的寫入
    函式、用系統身分）。A 看得到它（在自己的文獻庫），B 看不到。"""
    database = ctx.extras["database"]
    paper_id = create_hidden_paper(
        database,
        doi="10.9/canary-hidden",
        openalex_id="W987654321",
        title=f"Hidden paper {CANARY}",
        abstract=f"An abstract that only one member may read: {CANARY}.",
    )
    with database.transaction() as connection:
        item = create_library_item(
            connection,
            SystemViewer(),
            owner_id=uuid.UUID(ctx.owner.member_id),
            paper_id=paper_id,
            added_via=AddedVia.UPLOAD,
        )
    assert item is not None
    return paper_id


@REGISTRY.case("GET", "/api/v1/papers/{paper_id}")
def _paper(ctx: PermissionContext) -> EndpointRequest:
    # Story 3.16 接上文獻庫後不再豁免：A 的私人論文在 A 的文獻庫，A 看得到、B 和不存在一樣 404。
    paper_id = _private_paper_in_owner_library(ctx)
    return EndpointRequest(path_params={"paper_id": str(paper_id)})


# --- 修正分類（Story 3.11）---------------------------------------------------------------------


@REGISTRY.case("GET", "/api/v1/papers/{paper_id}/classification-fixes")
def _classification_fixes(ctx: PermissionContext) -> EndpointRequest:
    # A 的私人論文在 A 的文獻庫，A 修正過一次（理由有金絲雀）：A 讀得到歷史；B 看不到這篇，和不存在
    # 一樣 404（歷史、理由、姓名都不回）。
    paper_id = _private_paper_in_owner_library(ctx)
    with ctx.extras["database"].transaction() as connection:
        for field, keys in ((TaxonomyField.TOPIC, ("e_commerce",)), (TaxonomyField.METHOD, ())):
            create_judgment_event(
                connection,
                classification_fix(
                    member_id=uuid.UUID(ctx.owner.member_id),
                    actor_role=ActorRole.MEMBER,
                    paper_id=paper_id,
                    field=field,
                    keys=keys,
                    reason=f"修正理由 {CANARY}",
                ),
            )
    return EndpointRequest(path_params={"paper_id": str(paper_id)})


@REGISTRY.case("POST", "/api/v1/papers/{paper_id}/classification-fixes")
def _fix_classification(ctx: PermissionContext) -> EndpointRequest:
    # B 修正 A 的私人論文（B 看不到）：和不存在一樣 404，什麼都不寫；A 修正自己看得到的這篇：200。
    # 這篇要有成功的 AI 分類（沒有時先不收修正，ADR-0063），方法和送出的不同（相同會被當成沒有改）。
    paper_id = _private_paper_in_owner_library(ctx)
    insert_classification(ctx.extras["test_database"], paper_id, ["e_commerce"], ["survey_sem"])
    return EndpointRequest(
        path_params={"paper_id": str(paper_id)},
        body={"topic": ["e_commerce"], "method": ["experiment"], "reason": None},
    )


# --- 回報中文重點錯誤（Story 3.12）------------------------------------------------------------


@REGISTRY.case("POST", "/api/v1/papers/{paper_id}/summary-reports")
def _report_summary(ctx: PermissionContext) -> EndpointRequest:
    # B 回報 A 的私人論文（B 看不到）：和不存在一樣 404，什麼都不寫；A 回報自己看得到的這篇：200。
    # 這篇要有有效的中文重點（沒有時回報不收）；本文帶畫面上看到的那一筆（ADR-0064）。
    paper_id = _private_paper_in_owner_library(ctx)
    summary_id = insert_header(
        ctx.extras["test_database"],
        paper_id,
        "zh_summary",
        {
            "research_question": "（假資料）研究問題",
            "method": None,
            "theory": None,
            "findings": None,
        },
    )
    return EndpointRequest(
        path_params={"paper_id": str(paper_id)},
        body={
            "zh_summary_id": str(summary_id),
            "field": "research_question",
            "note": "（假資料）說明",
        },
    )


@REGISTRY.case(
    "GET",
    "/api/v1/display-names",
    exempt="全站共用的期刊、主題、方法顯示名稱（設定檔），不讀任何成員資料",
    status=200,
)
def _display_names(_ctx: PermissionContext) -> EndpointRequest:
    return EndpointRequest()


@REGISTRY.case(
    "GET",
    "/api/v1/client-config",
    exempt="全站共用的前端設定值（時區），不讀任何成員資料",
    status=200,
)
def _client_config(_ctx: PermissionContext) -> EndpointRequest:
    return EndpointRequest()


@REGISTRY.case(
    "GET",
    "/api/v1/cube",
    exempt="計數方塊只有實驗室看得到的算數論文（counted_paper）的篇數，每位成員看到的一樣，"
    "不含任何成員自己的資料（Story 3.15）",
    status=200,
)
def _cube(_ctx: PermissionContext) -> EndpointRequest:
    return EndpointRequest()


# --- 個人文獻庫（Story 3.16）-------------------------------------------------------------------


@REGISTRY.case("GET", "/api/v1/library")
def _library(ctx: PermissionContext) -> EndpointRequest:
    # A 的清單有一篇（標題有金絲雀）；B 讀到的是自己的空清單（total 0、沒有下一頁）。
    _private_paper_in_owner_library(ctx)
    return EndpointRequest()


@REGISTRY.case("PUT", "/api/v1/library/{paper_id}")
def _add_library_item(ctx: PermissionContext) -> EndpointRequest:
    # B 看不到 A 的私人論文：加不進去、和不存在一樣 404；A 再加一次回原本那一筆（upload）。
    paper_id = _private_paper_in_owner_library(ctx)
    return EndpointRequest(path_params={"paper_id": str(paper_id)})


@REGISTRY.case("DELETE", "/api/v1/library/{paper_id}")
def _remove_library_item(ctx: PermissionContext) -> EndpointRequest:
    # B 的文獻庫沒有這一篇：404，A 的那一筆不動；A 移出回移出前的那一筆。
    paper_id = _private_paper_in_owner_library(ctx)
    return EndpointRequest(path_params={"paper_id": str(paper_id)})


@REGISTRY.case("POST", "/api/v1/library/{paper_id}/restore")
def _restore_library_item(ctx: PermissionContext) -> EndpointRequest:
    # 先經 services 替 A 移出（留下 A 的封存）；B 沒有這一篇的封存：404；A 復原回原本那一筆。
    paper_id = _private_paper_in_owner_library(ctx)
    owner = MemberViewer(member_id=uuid.UUID(ctx.owner.member_id), is_admin=False)
    assert remove_library_item(owner, ctx.extras["database"], paper_id) is not None
    return EndpointRequest(path_params={"paper_id": str(paper_id)})


# --- 找論文清單（Story 3.13）---------------------------------------------------------------------


def _publish_a_snapshot(ctx: PermissionContext) -> None:
    """發佈一個快照：空清單的 `snapshot` 要是物件（框架不收 null）。"""
    test_database = ctx.extras["test_database"]
    ((run_id,),) = execute(
        test_database, "INSERT INTO weekly_run (status) VALUES ('published') RETURNING id"
    )
    execute(
        test_database,
        "INSERT INTO snapshot (number, weekly_run_id, status, as_of)"
        " VALUES (1, %s, 'published', '2026-11-16T02:30:00Z')",
        run_id,
    )


@REGISTRY.case("GET", "/api/v1/papers")
def _paper_list(ctx: PermissionContext) -> EndpointRequest:
    # A 的私人論文（標題有金絲雀）在 A 的文獻庫：A 的 `personal` 清單有它；B 的 `personal` 是空清單
    # （total 0、沒有下一頁）。
    _private_paper_in_owner_library(ctx)
    _publish_a_snapshot(ctx)
    return EndpointRequest(query={"scope": "personal"})


# --- 找論文清單的搜尋與找相似論文（Story 4.1 PR B）------------------------------------------------

_PAPERS = Endpoint("GET", "/api/v1/papers")
# 向量的模型與維度：測試的 app 用真的 `config/embeddings.yaml`（遷移 0015 登記了這個模型）。
_MODEL = "@cf/qwen/qwen3-embedding-0.6b"
_DIMENSIONS = 1024


def _unit_vector(step: int) -> list[float]:
    """測試自己編的向量：第一維是 1、第二維是 0.05 × `step`（step 越大越不像 step 0）。"""
    return [1.0, 0.05 * step] + [0.0] * (_DIMENSIONS - 2)


_SEARCH_QUERY = "hidden paper"


def _search_query_vector() -> list[float]:
    """測試 app 的假 provider（`tests/llm_support.paper_search_setup`）對 `_SEARCH_QUERY` 算出的
    查詢向量。"""
    safe = clear_for_cloud(_SEARCH_QUERY, ContentSource.USER_QUERY, None, CloudPolicy())
    return FakeEmbeddingProvider(dimensions=_DIMENSIONS, model_id=_MODEL).embed_query(safe)


def _paper_search(ctx: PermissionContext) -> EndpointRequest:
    # 一句話搜尋 A 的文獻庫（`personal`）：A 的私人論文標題有 hidden 與金絲雀，全文檢索腿找得到；
    # B 的 `personal` 是空清單（total 0），也不會在日誌或回應裡看到金絲雀。查詢向量用假的 provider。
    # B 自己的文獻庫也放一篇和查詢無關的論文（沒有向量、字也對不上；審查 M8）：真的走了搜尋，B 才是
    # 空清單；`q` 被忽略、退回舊清單時，B 會拿到自己那一篇，換人測試就失敗。
    # A 的私人論文也有一個向量，和假 provider 對這句查詢算出來的向量一樣（審查 PR163-test 2）：
    # 向量腿也找得到它，向量腿漏套可見或範圍條件時換人與金絲雀測試才抓得到。
    owner_paper = _private_paper_in_owner_library(ctx)
    put_vector(ctx.extras["test_database"], owner_paper, _search_query_vector(), model=_MODEL)
    database = ctx.extras["database"]
    unrelated = create_hidden_paper(
        database,
        doi="10.9/other-unrelated",
        openalex_id="W987654323",
        title="Governance of shared ledgers",
        abstract="We survey ledger governance.",
    )
    with database.transaction() as connection:
        item = create_library_item(
            connection,
            SystemViewer(),
            owner_id=uuid.UUID(ctx.other.member_id),
            paper_id=unrelated,
            added_via=AddedVia.UPLOAD,
        )
    assert item is not None
    _publish_a_snapshot(ctx)
    return EndpointRequest(query={"q": _SEARCH_QUERY, "scope": "personal"})


def _paper_similar(ctx: PermissionContext) -> EndpointRequest:
    # 找相似論文的起點是 A 的私人論文（只在 A 的文獻庫，標題有金絲雀）：B 看不到起點，和不存在一樣
    # 404；A 在 `lab` 找得到一篇全實驗室看得到的相似論文。用 `lab` 而不是 `personal`：起點的可見條件
    # 漏掉時，B 會拿到那篇相似論文（不是空清單），換人測試才抓得到（`personal` 時 B 的文獻庫是空的，
    # 漏掉也只是空清單）。不呼叫 provider。
    anchor = _private_paper_in_owner_library(ctx)
    neighbour = create_paper(
        ctx.extras["database"],
        doi="10.9/lab-neighbour",
        openalex_id="W987654322",
        title="A lab-visible neighbour paper",
    )
    test_database = ctx.extras["test_database"]
    put_vector(test_database, anchor, _unit_vector(0), model=_MODEL)
    put_vector(test_database, neighbour, _unit_vector(1), model=_MODEL)
    _publish_a_snapshot(ctx)
    return EndpointRequest(query={"similar_to": str(anchor), "scope": "lab"})


def _upload_batch_on_a_paper(ctx: PermissionContext) -> EndpointRequest:
    # 論文頁上傳（Story 6.5b）：同一個建批次的端點帶目標論文＝A 的私人論文。B 帶它要得到和不存在
    # 一樣的 404、什麼都不寫；A 自己帶建得起來（201）。
    paper_id = _private_paper_in_owner_library(ctx)
    return EndpointRequest(
        body={
            "declared": True,
            "share_out_of_scope": False,
            "file_count": 1,
            "target_paper_id": str(paper_id),
        },
        owner_status=201,
    )


def _list_upload_items_of_a_batch(ctx: PermissionContext) -> EndpointRequest:
    # 畫面要讀的端點（ADR-0013「2026-12-19 補」）只列一批：帶 A 的批次 ID，B 要得到和不存在一樣的
    # 404；A 自己讀得到那一批的項目（檔名有金絲雀）。
    item_id = _owner_upload_item(ctx, _TO_MANUAL, declared=True)
    with ctx.extras["database"].transaction() as connection:
        item = find_upload_item(SystemViewer(), connection, item_id)
    assert item is not None
    return EndpointRequest(query={"batch_id": str(item.batch_id)})


PARAMETER_CASES: Final[Mapping[str, EndpointCase]] = {
    "GET /api/v1/papers?q": EndpointCase(_PAPERS, _paper_search),
    "GET /api/v1/papers?similar_to": EndpointCase(_PAPERS, _paper_similar),
    "POST /api/v1/uploads?target_paper_id": EndpointCase(
        Endpoint("POST", "/api/v1/uploads"), _upload_batch_on_a_paper
    ),
    "GET /api/v1/upload-items?batch_id": EndpointCase(
        Endpoint("GET", "/api/v1/upload-items"), _list_upload_items_of_a_batch
    ),
}


# --- 問答（Story 5.2、ADR-0072）------------------------------------------------------------------

QA_QUESTION = _SEARCH_QUERY


@REGISTRY.case("POST", "/api/v1/qa")
def _qa(ctx: PermissionContext) -> EndpointRequest:
    # 不豁免（成員資料端點）。A 的私人論文（標題與摘要有金絲雀）在 A 的文獻庫，向量和假 provider 對
    # 問題算出來的一樣：A 用 personal 問，檢索找得到它、出處是它；B 用同一份請求問，自己的文獻庫是
    # 空的，串流裡不能有金絲雀與這篇的 ID。回應是 SSE 串流（`text/event-stream`），不是 404 或 JSON
    # 清單；換人測試由權限框架的串流判定做（`run_stream_cross_member_case`，ADR-0072），
    # `tests/integration/test_qa_stream.py` 另有一條用同一個登記逐項核對。
    owner_paper = _private_paper_in_owner_library(ctx)
    put_vector(ctx.extras["test_database"], owner_paper, _search_query_vector(), model=_MODEL)
    return EndpointRequest(
        body={"question": QA_QUESTION, "scope": "personal"},
        owner_paper_ids=frozenset({str(owner_paper)}),
    )


# --- 問答紀錄與成員狀態（Story 5.3、ADR-0076）--------------------------------------------------

_QA_LOG_AT = datetime(2026, 11, 15, 4, 0, tzinfo=UTC)


def _owner_qa_log(ctx: PermissionContext) -> uuid.UUID:
    """成員 A 的一筆問答紀錄（直接呼叫 repo 的寫入）：問題與回答都有金絲雀，出處與「可能相關、但
    沒有摘要」清單是 A 的私人論文。A 讀得到、刪得掉；B 讀不到、刪不到（和不存在一樣）。"""
    paper_id = _private_paper_in_owner_library(ctx)
    answer = QaAnswer(
        route=QaRoute.ANSWER,
        segments=(
            QaTextSegment(text=f"回答 {CANARY} "),
            QaCitationSegment(number=1, paper_id=paper_id),
        ),
        dropped_citations=0,
        grounded=True,
        provenance=Provenance(
            model="fake-model",
            generated_at=_QA_LOG_AT,
            input_kind=InputKind.ABSTRACT,
            human_verified=False,
        ),
        topic_key=None,
    )
    with ctx.extras["database"].transaction() as connection:
        return create_qa_log(
            connection,
            owner_id=uuid.UUID(ctx.owner.member_id),
            question=f"問題 {CANARY}",
            scope="personal",
            answer=answer,
            no_abstract=(
                QaNoAbstractItem(paper_id=paper_id, cited_by_count=3, publication_year=2025),
            ),
            created_at=_QA_LOG_AT,
        )


@REGISTRY.case("GET", "/api/v1/qa/history")
def _qa_history(ctx: PermissionContext) -> EndpointRequest:
    # A 的清單有一筆（問題有金絲雀）；B 讀到的是自己的空清單（total 0、沒有下一頁）。
    _owner_qa_log(ctx)
    return EndpointRequest()


@REGISTRY.case("GET", "/api/v1/qa/history/{entry_id}")
def _qa_history_entry(ctx: PermissionContext) -> EndpointRequest:
    # B 讀 A 的那一筆：和不存在一樣 404；A 讀得到完整內容（問題、回答、出處）。
    return EndpointRequest(path_params={"entry_id": str(_owner_qa_log(ctx))})


@REGISTRY.case("DELETE", "/api/v1/qa/history/{entry_id}")
def _delete_qa_history_entry(ctx: PermissionContext) -> EndpointRequest:
    # B 刪 A 的那一筆：和不存在一樣 404，A 的那一筆不動；A 刪自己的：200、`deleted_count` 1。
    return EndpointRequest(path_params={"entry_id": str(_owner_qa_log(ctx))})


@REGISTRY.case(
    "DELETE",
    "/api/v1/qa/history",
    exempt=(
        "只刪呼叫者自己的全部問答紀錄（不收成員 ID 或紀錄 ID），回刪了幾筆；別人的紀錄一筆都不少由"
        " tests/integration/test_qa_history.py 的整合測試守（比照登出）"
    ),
    status=200,
)
def _delete_all_qa_history(ctx: PermissionContext) -> EndpointRequest:
    # A 有一筆含金絲雀的紀錄：B 全部刪除只刪自己的（0 筆），回應裡沒有 A 的任何東西。
    _owner_qa_log(ctx)
    return EndpointRequest()


@REGISTRY.case(
    "GET",
    "/api/v1/me/status",
    exempt=(
        "只回呼叫者自己今天還能問幾題、每天的上限（設定檔）與全站的問答熔斷狀態，不收成員 ID；"
        "A 用掉的題數不影響 B 由 tests/integration/test_qa_history.py 的整合測試守"
    ),
    status=200,
)
def _member_status(ctx: PermissionContext) -> EndpointRequest:
    # A 有一筆含金絲雀的紀錄、今天用掉一題：B 看到的是自己的數字，回應裡沒有 A 的任何東西。
    # 日期照正式的算法換成台北時間的那一天（審查 A12）；權限測試的時鐘
    # （`tests/integration/test_permissions.py` 的 `NOW`，2026-11-15 12:00Z）也是台北的這一天。
    _owner_qa_log(ctx)
    with ctx.extras["database"].transaction() as connection:
        upsert_qa_usage(
            connection,
            owner_id=uuid.UUID(ctx.owner.member_id),
            usage_date=usage_date(_QA_LOG_AT),
        )
    return EndpointRequest()


# --- 上傳（Story 6.2、ADR-0078）------------------------------------------------------------------

# 收檔的原始檔名放金絲雀：B 送的是同一份請求，B 的回應與日誌都不能出現它（檔名不寫日誌）。
UPLOAD_FILENAME = quote(f"{CANARY} 論文", safe="")
UPLOAD_CONTENT = make_pdf(["A small test paper"])


@REGISTRY.case(
    "POST",
    "/api/v1/uploads",
    exempt=(
        "只建一批擁有者是呼叫者自己的上傳，請求裡不能指定擁有者，也不讀別人的資料；回的只有這一批"
        "自己的欄位"
    ),
    status=201,
)
def _start_upload_batch(_ctx: PermissionContext) -> EndpointRequest:
    return EndpointRequest(body={"declared": False, "share_out_of_scope": False, "file_count": 1})


@REGISTRY.case("PUT", "/api/v1/uploads/{batch_id}/items")
def _upload_item(ctx: PermissionContext) -> EndpointRequest:
    # 不豁免：A 建一批（經 API），B 把檔案送進 A 的批次要得到和不存在一樣的 404、什麼都不寫；A 自己
    # 送同一份請求收得下（201）。本文是執行時組出來的 PDF，檔名有金絲雀。
    created = ctx.as_owner(
        "POST",
        "/api/v1/uploads",
        json={"declared": False, "share_out_of_scope": False, "file_count": 2},
    )
    assert created.status_code == 201, created.text
    return EndpointRequest(
        path_params={"batch_id": created.json()["id"]},
        content=UPLOAD_CONTENT,
        headers={"X-Radar-Filename": UPLOAD_FILENAME, "Content-Type": "application/pdf"},
        owner_status=201,
    )


@REGISTRY.case("POST", "/api/v1/uploads/{batch_id}/seen")
def _mark_upload_batch_seen(ctx: PermissionContext) -> EndpointRequest:
    # 不豁免（Story 6.4）：A 建一批（經 API，還沒有項目、沒有處理中的），B 把 A 的批次記成看過要得到
    # 和不存在一樣的 404、什麼都不寫；A 自己送同一份請求記得下（200）。
    created = ctx.as_owner(
        "POST",
        "/api/v1/uploads",
        json={"declared": False, "share_out_of_scope": False, "file_count": 1},
    )
    assert created.status_code == 201, created.text
    return EndpointRequest(path_params={"batch_id": created.json()["id"]}, owner_status=200)


# --- 上傳項目的決定（Story 6.5a）--------------------------------------------------------------

# 「是這一篇」的候選：A 看得到的一篇（追蹤範圍內），項目讀出的標題和它一樣。
DECISION_TITLE = "Permission Case Paper About Platform Governance"


def _owner_upload_item(
    ctx: PermissionContext,
    path: tuple[UploadStatus, ...],
    *,
    declared: bool = False,
    title: str | None = None,
) -> uuid.UUID:
    """A 的一批裡一個項目（檔名有金絲雀），照 `path` 一步一步改到最後一個狀態；勾了聲明的先記成保存
    好了（物件不在假的物件儲存裡也沒關係：這幾個決定在交易完成之後才碰物件）。`title` 是讀出的
    標題（有給才記讀過）。"""
    database = ctx.extras["database"]
    owner = uuid.UUID(ctx.owner.member_id)
    item_id = uuid.uuid7()
    with database.transaction() as connection:
        made = create_upload_batch(
            connection, owner_id=owner, declared=declared, share_out_of_scope=False
        )
        create_upload_item(
            connection,
            item_id=item_id,
            batch_id=made.id,
            owner_id=owner,
            sha256="d" * 64,
            size_bytes=1000,
            original_filename=f"{CANARY}.pdf",
        )
        if declared:
            assert update_upload_item_stored(connection, item_id)
    for index, target in enumerate(path):
        assert change_upload_item_status(SystemViewer(), database, item_id, target) is not None
        if index == 0 and title is not None:
            with database.transaction() as connection:
                assert update_upload_item_reading(
                    connection, item_id, doi=None, title=title, page_count=3
                )
    return item_id


_TO_CONFIRM: Final = (UploadStatus.IDENTIFYING, UploadStatus.NEEDS_CONFIRM)
_TO_MANUAL: Final = (UploadStatus.IDENTIFYING, UploadStatus.NEEDS_MANUAL)


@REGISTRY.case("POST", "/api/v1/upload-items/{item_id}/confirm-candidate")
def _confirm_upload_candidate(ctx: PermissionContext) -> EndpointRequest:
    # 不豁免：A 等確認的項目、候選是 A 看得到的那一篇；B 送同一份請求要得到和不存在一樣的 404、
    # 什麼都不改；A 自己送接得上（200）。
    paper = create_paper(
        ctx.extras["database"], doi="10.1/perm-confirm", openalex_id="W6501", title=DECISION_TITLE
    )
    item = _owner_upload_item(ctx, _TO_CONFIRM, title=DECISION_TITLE)
    return EndpointRequest(path_params={"item_id": str(item)}, body={"paper_id": str(paper)})


@REGISTRY.case("POST", "/api/v1/upload-items/{item_id}/reject-candidate")
def _reject_upload_candidate(ctx: PermissionContext) -> EndpointRequest:
    item = _owner_upload_item(ctx, _TO_CONFIRM, title=DECISION_TITLE)
    return EndpointRequest(path_params={"item_id": str(item)})


@REGISTRY.case("POST", "/api/v1/upload-items/{item_id}/manual-entry")
def _save_upload_manual_entry(ctx: PermissionContext) -> EndpointRequest:
    # 手填的標題放金絲雀：B 的回應與日誌都不能出現它（手填的內容不寫日誌）。
    item = _owner_upload_item(ctx, _TO_MANUAL)
    return EndpointRequest(
        path_params={"item_id": str(item)},
        body={"title": f"{CANARY} manual title", "authors": ["Tester"], "doi": "10.1/perm-m"},
    )


@REGISTRY.case("POST", "/api/v1/upload-items/decline")
def _decline_upload_items(ctx: PermissionContext) -> EndpointRequest:
    # 不豁免：B 送 A 的項目 ID 要得到空清單（略過、看不出那些 ID 存在）、什麼都不改；A 自己送
    # 改得掉。
    item = _owner_upload_item(ctx, _TO_MANUAL)
    return EndpointRequest(body={"item_ids": [str(item)]})


@REGISTRY.case("POST", "/api/v1/upload-items/{item_id}/retry")
def _retry_upload_item(ctx: PermissionContext) -> EndpointRequest:
    # 勾了聲明、保存好了的失敗項目（重試前看「保存好了」，不看物件儲存）。
    item = _owner_upload_item(ctx, (UploadStatus.IDENTIFYING, UploadStatus.FAILED), declared=True)
    return EndpointRequest(path_params={"item_id": str(item)})


# --- 確認取代、放在這一篇（Story 6.5b）--------------------------------------------------------


def _owner_replace_confirm_item(ctx: PermissionContext) -> uuid.UUID:
    """A 勾了聲明的一批裡兩份（檔名有金絲雀）：第一份已經是 A 看得到的那一篇的 PDF（`matched`、
    `pdf_file` 還在），第二份內容不同、等確認取代（`replace_confirm`）。回第二份。物件不在假的物件
    儲存裡也沒關係：確認取代在交易完成之後才碰物件。"""
    database = ctx.extras["database"]
    owner = uuid.UUID(ctx.owner.member_id)
    paper = create_paper(
        database, doi="10.1/perm-replace", openalex_id="W6502", title=DECISION_TITLE
    )
    first, second = uuid.uuid7(), uuid.uuid7()
    with database.transaction() as connection:
        made = create_upload_batch(
            connection, owner_id=owner, declared=True, share_out_of_scope=False
        )
        items = [
            create_upload_item(
                connection,
                item_id=item_id,
                batch_id=made.id,
                owner_id=owner,
                sha256=sha,
                size_bytes=1000,
                original_filename=f"{CANARY}.pdf",
            )
            for item_id, sha in ((first, "d" * 64), (second, "e" * 64))
        ]
        for item_id in (first, second):
            assert update_upload_item_stored(connection, item_id)
    for item_id in (first, second):
        assert (
            change_upload_item_status(SystemViewer(), database, item_id, UploadStatus.IDENTIFYING)
            is not None
        )
    with database.transaction() as connection:
        for item_id in (first, second):
            assert update_upload_item_outcome(
                connection, item_id, paper_id=paper, manual_reason=None
            )
        create_pdf_file(connection, items[0], paper_id=paper, declared_at=made.created_at)
    for item_id, target in ((first, UploadStatus.MATCHED), (second, UploadStatus.REPLACE_CONFIRM)):
        assert change_upload_item_status(SystemViewer(), database, item_id, target) is not None
    return second


@REGISTRY.case("POST", "/api/v1/upload-items/{item_id}/confirm-replace")
def _confirm_upload_replace(ctx: PermissionContext) -> EndpointRequest:
    # 不豁免：B 送 A 等確認取代的項目要得到和不存在一樣的 404、什麼都不改；A 自己送換得掉（200）。
    return EndpointRequest(path_params={"item_id": str(_owner_replace_confirm_item(ctx))})


@REGISTRY.case("POST", "/api/v1/upload-items/{item_id}/place-on-paper")
def _place_upload_on_paper(ctx: PermissionContext) -> EndpointRequest:
    # 不豁免：A 從論文頁上傳（批次的目標是 A 看得到的那一篇）、讀出來像是另一篇
    # （`mismatch_confirm`）；B 送同一份請求要得到和不存在一樣的 404、什麼都不改；A 自己送放得
    # 上去（200）。請求沒有本文：目標只取自批次。
    database = ctx.extras["database"]
    owner = uuid.UUID(ctx.owner.member_id)
    paper = create_paper(database, doi="10.1/perm-place", openalex_id="W6503", title=DECISION_TITLE)
    item_id = uuid.uuid7()
    with database.transaction() as connection:
        made = create_upload_batch(
            connection,
            owner_id=owner,
            declared=True,
            share_out_of_scope=False,
            target_paper_id=paper,
        )
        create_upload_item(
            connection,
            item_id=item_id,
            batch_id=made.id,
            owner_id=owner,
            sha256="f" * 64,
            size_bytes=1000,
            original_filename=f"{CANARY}.pdf",
        )
        assert update_upload_item_stored(connection, item_id)
    for target in (UploadStatus.IDENTIFYING, UploadStatus.MISMATCH_CONFIRM):
        assert change_upload_item_status(SystemViewer(), database, item_id, target) is not None
    return EndpointRequest(path_params={"item_id": str(item_id)})


# --- 開啟與刪除自己的 PDF、刪除手填書目（Story 6.7）----------------------------------------------


def _owner_pdf_file(
    ctx: PermissionContext, item_id: uuid.UUID, *, doi: str, openalex_id: str
) -> uuid.UUID:
    """A 勾了聲明、在辨認中的那一項交給 A 看得到的一篇（`pdf_file`、`matched`），回 `pdf_file` 的
    ID。檔名是那一項的原始檔名（有金絲雀）。"""
    database = ctx.extras["database"]
    owner = MemberViewer(member_id=uuid.UUID(ctx.owner.member_id), is_admin=False)
    paper = create_paper(database, doi=doi, openalex_id=openalex_id, title=DECISION_TITLE)
    with database.transaction() as connection:
        assert update_upload_item_outcome(connection, item_id, paper_id=paper, manual_reason=None)
        item = find_upload_item(owner, connection, item_id)
        assert item is not None
        batch = find_upload_batch(owner, connection, item.batch_id)
        assert batch is not None
        pdf = create_pdf_file(connection, item, paper_id=paper, declared_at=batch.created_at)
    assert change_upload_item_status(SystemViewer(), database, item_id, UploadStatus.MATCHED)
    return pdf.id


@REGISTRY.case("GET", "/api/v1/pdf-files/{pdf_file_id}/content")
def _open_pdf_file(ctx: PermissionContext) -> EndpointRequest:
    # 不豁免：A 經 API 上傳一份（勾了聲明，檔名有金絲雀；收下時搬到保存的位置），交給一篇。B 開同一
    # 個網址要被 303 轉到「找不到」、拿不到內容與檔名；A 自己開拿到 PDF（框架的 PDF 判定）。
    created = ctx.as_owner(
        "POST",
        "/api/v1/uploads",
        json={"declared": True, "share_out_of_scope": False, "file_count": 1},
    )
    assert created.status_code == 201, created.text
    received = ctx.as_owner(
        "PUT",
        f"/api/v1/uploads/{created.json()['id']}/items",
        content=UPLOAD_CONTENT,
        headers={"X-Radar-Filename": UPLOAD_FILENAME, "Content-Type": "application/pdf"},
    )
    assert received.status_code == 201, received.text
    item_id = uuid.UUID(received.json()["id"])
    database = ctx.extras["database"]
    assert change_upload_item_status(SystemViewer(), database, item_id, UploadStatus.IDENTIFYING)
    pdf_file_id = _owner_pdf_file(ctx, item_id, doi="10.1/perm-open", openalex_id="W6701")
    return EndpointRequest(path_params={"pdf_file_id": str(pdf_file_id)})


@REGISTRY.case("DELETE", "/api/v1/pdf-files/{pdf_file_id}")
def _delete_pdf_file(ctx: PermissionContext) -> EndpointRequest:
    # 不豁免：B 刪 A 的 PDF 要得到和不存在一樣的 404、什麼都不改；A 自己刪得掉（200）。物件不在假的
    # 物件儲存裡也沒關係：交易完成之後才放掉物件（不在不算錯）。
    item = _owner_upload_item(ctx, (UploadStatus.IDENTIFYING,), declared=True)
    pdf_file_id = _owner_pdf_file(ctx, item, doi="10.1/perm-delete-pdf", openalex_id="W6702")
    return EndpointRequest(path_params={"pdf_file_id": str(pdf_file_id)})


@REGISTRY.case("DELETE", "/api/v1/manual-entries/{paper_id}")
def _delete_manual_entry(ctx: PermissionContext) -> EndpointRequest:
    # 不豁免：A 的手填書目（標題有金絲雀、只有 A 看得到、在 A 的文獻庫）；B 刪它要得到和不存在一樣
    # 的 404、什麼都不改；A 自己刪得掉（200）。
    database = ctx.extras["database"]
    entry = ManualEntry(
        title=f"{CANARY} manual entry", authors=("Tester",), year=2025, venue=None, doi=None
    )
    with database.transaction() as connection:
        paper_id = create_manual(connection, entry)
        item = create_library_item(
            connection,
            SystemViewer(),
            owner_id=uuid.UUID(ctx.owner.member_id),
            paper_id=paper_id,
            added_via=AddedVia.UPLOAD,
        )
    assert item is not None
    return EndpointRequest(path_params={"paper_id": str(paper_id)})


# --- 畫面要讀的端點（ADR-0013「2026-12-19 補：畫面要讀的端點」）-----------------------------------


@REGISTRY.case("GET", "/api/v1/upload-items")
def _list_upload_items(ctx: PermissionContext) -> EndpointRequest:
    # 不豁免：A 有一項要手動處理的（檔名有金絲雀）；B 讀到的是自己的空清單（total 0），回應與日誌都
    # 不能出現 A 的檔名；A 自己讀得到那一項。
    _owner_upload_item(ctx, _TO_MANUAL)
    return EndpointRequest()


@REGISTRY.case(
    "GET",
    "/api/v1/me/storage",
    exempt=(
        "只回呼叫者自己的已用空間與上限（兩個數字，不收成員 ID），比照 /me/status：換人判定只認 "
        "404 或空清單，數字比不了；B 讀到自己的 0、A 的用量不影響 B、別的成員的舊分頁 409 由 "
        "tests/integration/test_upload_reads.py 的整合測試守"
    ),
    status=200,
)
def _storage_usage(ctx: PermissionContext) -> EndpointRequest:
    # A 有一份算進配額的（勾了聲明、要手動處理，檔名有金絲雀）。這裡的金絲雀測試只確認 B 拿到 200、
    # 回應與日誌沒有 A 的檔名與 token；B 的數字是不是 0 由上面那個整合測試比。
    _owner_upload_item(ctx, _TO_MANUAL, declared=True)
    return EndpointRequest()
