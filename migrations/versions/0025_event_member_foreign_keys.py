"""判斷事件與稽核事件的成員補外鍵（epic-3m K1、K4；Kevin 2026-11-28 決定 K1=A、K4=A）。

- `judgment_event.member_id` → `member.id`（`fk_judgment_event_member_id_member`）。
- `audit_event.actor_member_id` → `member.id`（`fk_audit_event_actor_member_id_member`）。欄位照舊
  可空（空的＝系統做的）；外鍵不擋 NULL。
- 刪除規則和其他指到 `member` 的外鍵一樣用預設的 `NO ACTION`：還有事件指到的成員刪不掉。**不用
  CASCADE**：判斷與稽核是歷史紀錄，不能跟著成員一起消失（應用程式角色本來就沒有 `member` 的
  DELETE，見 0019；這裡再擋住擁有者或管理者直接刪）。
- 兩欄各加一個索引（`ix_judgment_event_member_id`、`ix_audit_event_actor_member_id`）：schema 體檢
  （`tests/arch/test_schema.py`）要求每個外鍵都有索引；刪成員時資料庫也靠它找有沒有事件指到。
- 0019 建成員表時沒補這兩個外鍵（當時說明寫了「不在這裡補」）；0014 建事件表時還沒有 `member`。

鎖與失敗（PostgreSQL 文件 `CREATE INDEX`、`ALTER TABLE`、明確鎖定一章）：`CREATE INDEX` 在事件表
拿 `SHARE` 鎖；`ADD FOREIGN KEY` 在事件表與 `member` 都拿 `SHARE ROW EXCLUSIVE` 鎖。這些鎖都持有到
遷移的交易結束。這段時間一般讀不受影響，但新增、修改、刪除這三張表會等。資料少，建索引與驗證既有列
預期很快；但寫入要等多久還取決於其他交易何時放掉鎖：遷移可能已鎖住第一張事件表，卻還在等第二張
事件表或 `member` 的鎖，這時即使表是空的，寫入也會一直等。既有的列只要有一列指到不存在的成員，
加外鍵那一句就失敗、整個遷移的交易回滾：索引與外鍵都沒加上，資料一列都不會改，版本仍是 0024。
要先自己找出對不到的列處理掉再升版（遷移不替你刪或改歷史紀錄）。

和 `radar/repo/judgments.py`、`radar/repo/audit.py` 的表定義一致（`alembic check` 比對）。可降版
（降版只拿掉兩個外鍵與兩個索引，資料不動）。

版本：0025
上一版：0024
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JUDGMENT_FK = "fk_judgment_event_member_id_member"
AUDIT_FK = "fk_audit_event_actor_member_id_member"


def upgrade() -> None:
    op.create_index("ix_judgment_event_member_id", "judgment_event", ["member_id"])
    op.create_index("ix_audit_event_actor_member_id", "audit_event", ["actor_member_id"])
    op.create_foreign_key(JUDGMENT_FK, "judgment_event", "member", ["member_id"], ["id"])
    op.create_foreign_key(AUDIT_FK, "audit_event", "member", ["actor_member_id"], ["id"])


def downgrade() -> None:
    op.drop_constraint(AUDIT_FK, "audit_event", type_="foreignkey")
    op.drop_constraint(JUDGMENT_FK, "judgment_event", type_="foreignkey")
    op.drop_index("ix_audit_event_actor_member_id", table_name="audit_event")
    op.drop_index("ix_judgment_event_member_id", table_name="judgment_event")
