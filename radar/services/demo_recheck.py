"""把以前匯出的一版再公開之前，用**現在的**設定重跑一次自我檢查（ADR-0086）。

兩個地方共用這一份：`radar export-demo --point-to` 指回舊的一版，以及傳到一半停下、之後接手繼續傳的
那一次匯出。那一版是照匯出當時的規則通過的：之後排除清單加了出版社，再公開它就等於把該下架的內容放
回去。沒重跑的（撤稿、授權之後才改、全文比對）見 ADR-0086。
"""

import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence

from pydantic import ValidationError

from radar.domain.demo_export import (
    PAPERS_DIR,
    DemoPaper,
    DemoPaperShard,
    ForbiddenText,
    check_demo_files,
    check_demo_titles,
    excluded_publisher_paper_ids,
)
from radar.domain.policy import PublisherExclusions
from radar.domain.viewer import SystemViewer
from radar.repo.db import DbConnection
from radar.repo.papers import list_demo_recheck_facts


def recheck_demo_version(
    actor: SystemViewer,
    connection: DbConnection,
    files: Mapping[str, bytes],
    *,
    exclusions: PublisherExclusions,
    forbidden: Sequence[ForbiddenText],
    journal_keys: Iterable[str],
) -> list[str]:
    """檢查一版的全部檔案（`files` 含 `manifest.json`），回沒過的原因（只有檔名、論文 ID、問題
    種類）；空的＝全部通過。

    排除清單看兩邊，任一邊對上就擋：檔案自己寫的期刊 ISSN-L，和現在資料庫裡那幾篇的出版社與期刊。
    資料庫用系統身分照檔案裡的論文 ID 查：論文之後可能移出追蹤範圍，訪客身分就查不到它的出版社了。
    有完整內容、資料庫卻整列不在的論文，沒辦法確認出版社，也擋；只有書目的不擋。

    哪幾篇「可以有完整內容」以檔案自己標的為準：授權之後變了的不在這裡擋。
    """
    everyone: set[uuid.UUID] = set()
    full: set[uuid.UUID] = set()
    eligible: set[uuid.UUID] = set()
    by_file: set[uuid.UUID] = set()
    for paper in _papers(files):
        biblio = paper.biblio.biblio
        everyone.add(biblio.id)
        if paper.full is not None:
            full.add(biblio.id)
        if paper.biblio.demo_eligible:
            eligible.add(biblio.id)
        if exclusions.matches((), (), journal_issn_l=biblio.journal_issn_l):
            by_file.add(biblio.id)
    facts = list_demo_recheck_facts(actor, connection, sorted(everyone))
    problems = check_demo_files(
        files,
        full_paper_ids=full,
        forbidden=forbidden,
        eligible_paper_ids=eligible,
        excluded_paper_ids=by_file | excluded_publisher_paper_ids(facts, exclusions),
        journal_keys=journal_keys,
    )
    problems += check_demo_titles(files)
    problems += _unknown_papers(full - {item.paper_id for item in facts})
    return problems


def _unknown_papers(paper_ids: Iterable[uuid.UUID]) -> list[str]:
    return [
        f"論文 {paper_id} 有完整內容，但資料庫裡已經沒有這一篇，沒辦法確認出版社"
        for paper_id in sorted(paper_ids)
    ]


def _papers(files: Mapping[str, bytes]) -> Iterator[DemoPaper]:
    """分片檔裡的每一篇，一個分片一個分片解開（不把全部的論文同時放在記憶體裡）；讀不懂的分片略過
    （`check_demo_files` 會報）。"""
    for path, content in files.items():
        if f"/{PAPERS_DIR}/" not in path:
            continue
        try:
            shard = DemoPaperShard.model_validate_json(content)
        except ValidationError:
            continue
        yield from shard.papers
