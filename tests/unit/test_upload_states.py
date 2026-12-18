"""`upload_item` 的狀態規則（Story 6.1、ADR-0013 的「2026-12-09 補：狀態轉換表」、ADR-0075）。

- 逐列對照 ADR-0013 補上的轉換表（`ADR_TABLE` 是照 ADR 那一張表抄的，不是從程式算的）。
- property-based testing：隨機的轉換序列（含不允許的目標），每一步不是照表走、就是被拒絕而且什麼都
  不變；`prior_status` 永遠是上一步的狀態；已放掉的項目不會回到沒放掉；放掉 ⇔ 終點狀態。
- 聲明與保存的條件（含「已保存的不會過期」）、保留期起算、配額兩群的分法。
"""

import dataclasses
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from radar.domain.uploads import (
    COUNTED_STATUSES,
    INITIAL_STATUS,
    PENDING_STATUSES,
    TERMINAL_STATUSES,
    TRANSITIONS,
    InvalidUploadTransitionError,
    UploadItemState,
    UploadStatus,
    UploadTransition,
    apply_transition,
    plan_transition,
)

S = UploadStatus
T0 = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

# ADR-0013「2026-12-09 補：狀態轉換表」照抄（改表時兩邊要一起改，這個測試就是對照）。
ADR_TABLE: dict[UploadStatus, set[UploadStatus]] = {
    S.RECEIVED: {S.IDENTIFYING, S.EXPIRED},
    S.IDENTIFYING: {
        S.MATCHED,
        S.DUPLICATE,
        S.REPLACE_CONFIRM,
        S.NEEDS_CONFIRM,
        S.NEEDS_MANUAL,
        S.MISMATCH_CONFIRM,
        S.LOOKUP_DEFERRED,
        S.FAILED,
        S.OVER_QUOTA,
        S.EXPIRED,
    },
    S.LOOKUP_DEFERRED: {S.IDENTIFYING},
    S.NEEDS_CONFIRM: {S.MATCHED, S.DUPLICATE, S.REPLACE_CONFIRM, S.NEEDS_MANUAL, S.OVER_QUOTA},
    S.NEEDS_MANUAL: {S.MATCHED, S.DECLINED},
    S.MISMATCH_CONFIRM: {S.MATCHED, S.DECLINED, S.REPLACE_CONFIRM, S.DUPLICATE},
    S.REPLACE_CONFIRM: {S.MATCHED, S.DUPLICATE, S.DECLINED, S.EXPIRED},
    S.FAILED: {S.IDENTIFYING, S.DECLINED, S.EXPIRED},
    S.MATCHED: set(),
    S.DUPLICATE: set(),
    S.DECLINED: set(),
    S.EXPIRED: set(),
    S.OVER_QUOTA: set(),
}


def _state(
    status: UploadStatus = S.RECEIVED,
    *,
    declared: bool = True,
    stored: bool = True,
    released: bool = False,
    prior: UploadStatus | None = None,
) -> UploadItemState:
    return UploadItemState(
        id=uuid.uuid4(),
        owner_id=uuid.uuid4(),
        declared=declared,
        status=status,
        prior_status=prior,
        stored_at=T0 if stored else None,
        released_at=T0 if released else None,
    )


def test_table_matches_adr_row_by_row() -> None:
    assert set(TRANSITIONS) == set(UploadStatus)
    assert {status: set(targets) for status, targets in TRANSITIONS.items()} == ADR_TABLE


def test_thirteen_states_and_terminal_ones_have_no_way_out() -> None:
    assert len(UploadStatus) == 13
    assert INITIAL_STATUS is S.RECEIVED
    assert {s for s, targets in TRANSITIONS.items() if not targets} == TERMINAL_STATUSES
    assert {S.MATCHED, S.DUPLICATE, S.DECLINED, S.EXPIRED, S.OVER_QUOTA} == TERMINAL_STATUSES


@pytest.mark.parametrize("terminal", sorted(TERMINAL_STATUSES))
@pytest.mark.parametrize("target", sorted(UploadStatus))
def test_terminal_state_cannot_change(terminal: UploadStatus, target: UploadStatus) -> None:
    with pytest.raises(InvalidUploadTransitionError):
        plan_transition(_state(terminal, released=True), target)


@pytest.mark.parametrize("target", sorted(ADR_TABLE[S.FAILED]))
def test_released_item_cannot_change_even_if_status_is_not_terminal(target: UploadStatus) -> None:
    # 資料庫的 CHECK 讓這種列不存在；狀態函式自己也擋（第二道）。
    with pytest.raises(InvalidUploadTransitionError, match="已經放掉"):
        plan_transition(_state(S.FAILED, released=True), target)


@pytest.mark.parametrize(("current", "target"), [(c, t) for c, ts in ADR_TABLE.items() for t in ts])
def test_each_allowed_transition_records_prior_and_release(
    current: UploadStatus, target: UploadStatus
) -> None:
    # 收檔、辨認中的項目只有還沒保存的才會過期；其餘用已保存的項目（聲明的條件另外測）。
    unstored = target is S.EXPIRED and current in {S.RECEIVED, S.IDENTIFYING}
    plan = plan_transition(_state(current, stored=not unstored), target)

    assert plan.prior_status is current
    assert plan.target is target
    assert plan.release == (target in TERMINAL_STATUSES)
    assert plan.start_retention == (target in {S.FAILED, S.REPLACE_CONFIRM})


@pytest.mark.parametrize(
    ("current", "target"),
    [(c, t) for c in UploadStatus for t in UploadStatus if t not in ADR_TABLE[c]],
)
def test_every_other_transition_is_rejected(current: UploadStatus, target: UploadStatus) -> None:
    with pytest.raises(InvalidUploadTransitionError, match="不在允許的轉換裡"):
        plan_transition(_state(current, released=current in TERMINAL_STATUSES), target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (c, t)
        for c, ts in ADR_TABLE.items()
        for t in ts
        if t in {S.MATCHED, S.DUPLICATE, S.REPLACE_CONFIRM}
    ],
)
def test_declared_but_not_stored_cannot_become_matched_duplicate_or_replace_confirm(
    current: UploadStatus, target: UploadStatus
) -> None:
    with pytest.raises(InvalidUploadTransitionError, match="還沒保存好"):
        plan_transition(_state(current, declared=True, stored=False), target)


def test_declared_but_not_stored_can_still_fail_expire_or_wait() -> None:
    for target in (S.FAILED, S.EXPIRED, S.NEEDS_MANUAL, S.LOOKUP_DEFERRED, S.MISMATCH_CONFIRM):
        plan_transition(_state(S.IDENTIFYING, declared=True, stored=False), target)


@pytest.mark.parametrize("declared", [True, False])
@pytest.mark.parametrize("current", [S.RECEIVED, S.IDENTIFYING])
def test_stored_item_does_not_expire_while_receiving_or_identifying(
    current: UploadStatus, declared: bool
) -> None:
    with pytest.raises(InvalidUploadTransitionError, match="不會過期"):
        plan_transition(_state(current, declared=declared, stored=True), S.EXPIRED)
    plan_transition(_state(current, declared=declared, stored=False), S.EXPIRED)


@pytest.mark.parametrize("current", [S.FAILED, S.REPLACE_CONFIRM])
def test_waiting_items_may_expire_even_when_stored(current: UploadStatus) -> None:
    assert plan_transition(_state(current, stored=True), S.EXPIRED).release


@pytest.mark.parametrize("target", [S.DUPLICATE, S.REPLACE_CONFIRM])
def test_undeclared_item_never_compares_with_saved_pdfs(target: UploadStatus) -> None:
    with pytest.raises(InvalidUploadTransitionError, match="沒勾聲明"):
        plan_transition(_state(S.IDENTIFYING, declared=False, stored=False), target)


def test_undeclared_item_becomes_matched_without_stored_at_and_is_released() -> None:
    plan = plan_transition(_state(S.IDENTIFYING, declared=False, stored=False), S.MATCHED)

    assert plan.release


def test_apply_transition_keeps_an_existing_release_time() -> None:
    # 狀態函式不會對已放掉的項目做出計畫；這裡直接組一個，確認套用時不會改掉已經填的時間。
    state = _state(S.NEEDS_MANUAL, released=True)
    plan = UploadTransition(
        current=S.NEEDS_MANUAL, target=S.DECLINED, release=True, start_retention=False
    )

    after = apply_transition(state, plan, now=T0 + timedelta(hours=1))

    assert after.released_at == T0


def test_apply_transition_fills_release_time_and_rejects_wrong_start() -> None:
    state = _state(S.NEEDS_MANUAL)
    plan = plan_transition(state, S.DECLINED)
    later = T0 + timedelta(hours=1)

    after = apply_transition(state, plan, now=later)

    assert (after.status, after.prior_status, after.released_at) == (
        S.DECLINED,
        S.NEEDS_MANUAL,
        later,
    )
    with pytest.raises(ValueError, match="起點"):
        apply_transition(after, plan, now=later)


def test_quota_groups_split_the_non_terminal_states() -> None:
    assert {S.NEEDS_MANUAL, S.MISMATCH_CONFIRM, S.FAILED} == COUNTED_STATUSES
    assert {
        S.RECEIVED,
        S.IDENTIFYING,
        S.NEEDS_CONFIRM,
        S.LOOKUP_DEFERRED,
        S.REPLACE_CONFIRM,
    } == PENDING_STATUSES
    assert not COUNTED_STATUSES & PENDING_STATUSES
    assert set(UploadStatus) == COUNTED_STATUSES | PENDING_STATUSES | TERMINAL_STATUSES


# --- property-based testing -------------------------------------------------------------------


STORE = "store"  # 序列裡的「物件搬好了、填 stored_at」這一步（不是狀態轉換）


def _expected_allowed(state: UploadItemState) -> set[UploadStatus]:
    """照 ADR-0013 的表與 ADR-0075 的條件算：這個狀態可以去哪裡（和程式分開寫，當對照）。"""
    if state.released_at is not None:
        return set()
    allowed = set(ADR_TABLE[state.status])
    if not state.declared:
        allowed -= {S.DUPLICATE, S.REPLACE_CONFIRM}
    if state.declared and state.stored_at is None:
        allowed -= {S.MATCHED, S.DUPLICATE, S.REPLACE_CONFIRM}
    if state.stored_at is not None and state.status in {S.RECEIVED, S.IDENTIFYING}:
        allowed -= {S.EXPIRED}
    return allowed


@given(
    declared=st.booleans(),
    steps=st.lists(st.sampled_from([*sorted(UploadStatus), STORE]), max_size=40),
)
def test_random_transition_sequences_never_leave_the_table(
    declared: bool, steps: list[UploadStatus | str]
) -> None:
    # 物件在序列中途才搬好（STORE），模擬「先收檔、辨認中才保存好」。
    state = _state(S.RECEIVED, declared=declared, stored=False)
    now = T0
    for step in steps:
        now += timedelta(seconds=1)
        if step == STORE:
            if state.stored_at is None and state.released_at is None:
                state = dataclasses.replace(state, stored_at=now)
            continue
        target = UploadStatus(step)
        allowed = _expected_allowed(state)
        try:
            plan = plan_transition(state, target)
        except InvalidUploadTransitionError:
            assert target not in allowed
            continue
        assert target in allowed
        before = state
        state = apply_transition(state, plan, now=now)

        assert state.status is target
        assert state.prior_status is before.status
        assert (state.released_at is not None) == (target in TERMINAL_STATUSES)
        assert plan.start_retention == (target in {S.FAILED, S.REPLACE_CONFIRM})


@given(
    declared=st.booleans(),
    stored=st.booleans(),
    walk=st.lists(st.integers(min_value=0, max_value=50), min_size=1, max_size=40),
)
def test_random_walks_along_allowed_edges_are_accepted_and_end_for_good(
    declared: bool, stored: bool, walk: list[int]
) -> None:
    # 只沿著允許的邊走（每一步從允許的目標裡挑一個）：走得通的每一步都被接受；走到終點之後，
    # 13 個目標全部被拒絕、狀態和放掉的時間都不再變。
    state = _state(S.RECEIVED, declared=declared, stored=stored)
    now = T0
    for pick in walk:
        allowed = sorted(_expected_allowed(state))
        if not allowed:
            break
        now += timedelta(seconds=1)
        target = allowed[pick % len(allowed)]
        state = apply_transition(state, plan_transition(state, target), now=now)
    if state.status in TERMINAL_STATUSES:
        assert state.released_at is not None
        for target in UploadStatus:
            with pytest.raises(InvalidUploadTransitionError):
                plan_transition(state, target)
    else:
        assert state.released_at is None
