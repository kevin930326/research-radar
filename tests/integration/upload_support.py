"""上傳的整合測試共用的東西（Story 6.2、6.3）：成員、批次、一塊一塊交出內容、記錄排入、讀資料列。

資料全是測試自己編的；PDF 由 `tests/pdf_samples.py` 執行時組出來，或只是開頭像 PDF 的位元組。
"""

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from radar.adapters.fake import FakeObjectStore
from radar.config import load_uploads_config
from radar.domain.jobs import JobSpec
from radar.domain.storage_keys import stored_pdf_key, upload_tmp_key
from radar.domain.uploads import MIB, UploadBatch, UploadItem, UploadsConfig, UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import Database
from radar.repo.uploads import create_upload_batch, create_upload_item
from radar.services.uploads import UploadReceiveSetup, change_upload_item_status, start_upload_batch
from radar.services.uploads import receive_upload as _receive_upload
from tests.database import APP_ROLE, TestDatabase

CONFIG = load_uploads_config()
PIECE = 64 * 1024
SHA = "c" * 64
# 用非空的前綴：鍵的組法少了前綴（或多了）的錯才抓得到。
PREFIX = "bench/"


def app_sql(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with db.connect(APP_ROLE) as connection:
        cursor = connection.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []


def new_member(db: TestDatabase, name: str) -> MemberViewer:
    ((member_id,),) = app_sql(
        db, "INSERT INTO member (display_name, is_admin) VALUES (%s, false) RETURNING id", name
    )
    return MemberViewer(member_id=uuid.UUID(str(member_id)), is_admin=False)


@dataclass
class Enqueued:
    """記下排入的工作；`check` 在排入的那一刻呼叫（看那時的資料庫與物件儲存）。"""

    calls: list[tuple[str, dict[str, uuid.UUID]]] = field(default_factory=list)
    check: Callable[[uuid.UUID], None] | None = None

    def __call__(self, job: JobSpec, ids: Mapping[str, uuid.UUID]) -> bool:
        if self.check is not None:
            self.check(ids["upload_item_id"])
        self.calls.append((job.name, dict(ids)))
        return True

    @property
    def items(self) -> list[uuid.UUID]:
        return [ids["upload_item_id"] for _name, ids in self.calls]


def setup_for(
    store: FakeObjectStore, enqueue: Enqueued, config: UploadsConfig = CONFIG
) -> UploadReceiveSetup:
    return UploadReceiveSetup(
        config=config, object_store=lambda: store, enqueue=enqueue, prefix=PREFIX
    )


@dataclass
class Chunks:
    """把 `data` 一塊一塊（`size`）交出去，讀完回空的 bytes；記下被要了幾次。"""

    data: bytes
    size: int = PIECE
    pulls: int = 0
    before_end: Callable[[], None] | None = None

    def __call__(self) -> bytes:
        start = self.pulls * self.size
        self.pulls += 1
        if start >= len(self.data):
            if self.before_end is not None:
                hook, self.before_end = self.before_end, None
                hook()
            return b""
        return self.data[start : start + self.size]


def pdf_bytes(size: int) -> bytes:
    """開頭是 `%PDF-`、共 `size` 個位元組（收檔只看開頭，不解析）。"""
    head = b"%PDF-1.7\n"
    return head + b"0" * (size - len(head))


def batch(
    database: Database, member: MemberViewer, *, declared: bool, files: int = 3
) -> UploadBatch:
    return start_upload_batch(
        member, database, CONFIG, declared=declared, share_out_of_scope=False, file_count=files
    )


def receive(
    database: Database,
    setup: UploadReceiveSetup,
    member: MemberViewer,
    batch_id: uuid.UUID,
    chunks: Callable[[], bytes],
    *,
    name: str = "paper.pdf",
    length: int | None = None,
) -> UploadItem:
    return _receive_upload(
        member,
        database,
        setup,
        batch_id=batch_id,
        filename_header=name,
        content_length=length,
        next_chunk=chunks,
    )


def item_row(db: TestDatabase, item: uuid.UUID) -> dict[str, Any]:
    rows = app_sql(
        db,
        "SELECT status, stored_at, released_at, tmp_deleted_at, doi, title, page_count, size_bytes"
        " FROM upload_item WHERE id = %s",
        item,
    )
    if not rows:
        return {}
    keys = (
        "status",
        "stored_at",
        "released_at",
        "tmp_deleted_at",
        "doi",
        "title",
        "page_count",
        "size_bytes",
    )
    return dict(zip(keys, rows[0], strict=True))


def item_count(db: TestDatabase) -> int:
    ((count,),) = app_sql(db, "SELECT count(*) FROM upload_item")
    return int(count)


def tmp_key(item: uuid.UUID) -> str:
    return upload_tmp_key(item, prefix=PREFIX)


def stored_key(owner: MemberViewer, item: uuid.UUID) -> str:
    return stored_pdf_key(owner.member_id, item, prefix=PREFIX)


def counted_item(
    database: Database,
    owner: MemberViewer,
    *,
    mib: int = 0,
    size_bytes: int | None = None,
    status: UploadStatus = UploadStatus.FAILED,
) -> uuid.UUID:
    """這位成員一個勾了聲明的項目（只有紀錄），經過 `identifying` 停在 `status`；大小 `size_bytes`
    位元組，沒給就是 `mib` MiB。"""
    if status is UploadStatus.IDENTIFYING:
        raise ValueError("counted_item 一定經過 identifying，status 要給之後的狀態")
    with database.transaction() as connection:
        made = create_upload_batch(
            connection, owner_id=owner.member_id, declared=True, share_out_of_scope=False
        )
        item = create_upload_item(
            connection,
            item_id=uuid.uuid7(),
            batch_id=made.id,
            owner_id=owner.member_id,
            sha256=SHA,
            size_bytes=size_bytes if size_bytes is not None else mib * MIB,
            original_filename="先前.pdf",
        )
    for target in (UploadStatus.IDENTIFYING, status):
        assert change_upload_item_status(SystemViewer(), database, item.id, target) is not None
    return item.id
