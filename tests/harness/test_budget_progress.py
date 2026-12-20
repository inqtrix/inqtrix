"""One budget view for stored boundaries, live progress and the model's reminder."""

from types import SimpleNamespace

import pytest

from inqtrix.harness import AccountGuard, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import BudgetLimits, BudgetMeter as M, BudgetPurpose, bind_budget_guard
from inqtrix.harness.contracts.events import BUDGET_UPDATED_EVENT, PROGRESS_EVENT
from inqtrix.harness.contracts.progress import LivenessCount, bind_liveness
from inqtrix.providers.liveness import LivenessObserver
from inqtrix.services.provider_budget import SegmentBudgetReport
from tests._catalog import declared_catalog


@pytest.mark.asyncio
async def test_progress_reports_work_once_per_threshold_and_keeps_each_attempt_transient():
    catalog = declared_catalog().event_catalog()
    assert catalog.spec(PROGRESS_EVENT).durability == "transient"
    assert catalog.spec(BUDGET_UPDATED_EVENT).durability == "durable"
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("root", "tief", BudgetLimits(limits={M.MODEL_CALLS: 10}, total_tokens=2000))
    guard = await AccountGuard.start(ledger, "root", "segment", 1)
    events = []
    report = SegmentBudgetReport(guard, lambda kind, payload: events.append((kind, payload)))
    observer = LivenessObserver()
    count = LivenessCount()
    with bind_budget_guard(guard, subject=None, report=report), bind_liveness(count):
        for turn in range(1, 11):
            ticket = observer.before_attempt(None)
            reservation = await guard.reserve_call(
                purpose=BudgetPurpose.ANSWER, provider="local", model="test",
                est_input_tokens=20, max_output_tokens=10,
            )
            guard.settle_call(reservation, input_tokens=20, output_tokens=4, sent=True, cache_read_tokens=5)
            observer.after_attempt(ticket, SimpleNamespace(retry=None))
            view = count.liveness().budget
            assert view.meters[M.MODEL_CALLS].committed == turn
            assert view.meters[M.INPUT_TOKENS].committed == 15 * turn
            assert not view.cost_known
            if turn == 8:
                assert "model_calls=2" in report.take_notice()
            assert not report.take_notice()
    report.finish(await guard.fold_snapshot())
    assert all(kind == BUDGET_UPDATED_EVENT for kind, _ in events)
    assert [data["meters"]["model_calls"]["committed"] for _, data in events] == [0, 5, 8, 10, 10]
    final = events[-1][1]
    assert final["meters"]["model_calls"]["leased"] == 0
    assert "total_tokens" not in final
    assert catalog.crosses_to_parent(BUDGET_UPDATED_EVENT, final, role_child=True)
    assert catalog.parent_fields(BUDGET_UPDATED_EVENT, final, snapshot={})["meters"] == final["meters"]


@pytest.mark.asyncio
async def test_tool_totals_are_absolute_and_do_not_spend_parent_capacity():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("root", "tief", BudgetLimits(limits={M.TOOL_CALLS: 30}))
    guard = await AccountGuard.start(ledger, "root", "segment", 1)
    rows = []
    report = SegmentBudgetReport(guard, lambda _, payload: rows.append(payload))
    report.tools(24, 30)
    assert "tool_calls=6" in report.take_notice()
    report.tools(24, 30)
    assert not report.take_notice()
    report.tools(25, 60)
    final = await guard.fold_snapshot()
    report.finish(final)
    assert M.TOOL_CALLS not in final.committed
    assert len(rows) == 3
    assert rows[-1]["meters"]["tool_calls"] == {"committed": 25, "limit": 60, "held": 0, "leased": 0}


@pytest.mark.asyncio
async def test_a_warning_and_local_tools_survive_a_park_and_child_fold_without_repeating():
    from inqtrix.harness.contracts.budget import BudgetView

    ledger = InMemoryBudgetLedger()
    await ledger.open_root("root", "tief", BudgetLimits(limits={M.MODEL_CALLS: 10}))
    guard = await AccountGuard.start(ledger, "root", "s1", 1)
    rows = []
    def emit(_, data):
        rows.append(data)

    report = SegmentBudgetReport(guard, emit)
    report.tools(24, 30)
    report.finish(await guard.fold_snapshot())
    other = await AccountGuard.start(ledger, "root", "s2", 2)
    resumed = SegmentBudgetReport(other, emit, previous=rows[-1])
    assert "tool_calls=6" in resumed.take_notice()
    resumed.finish(await other.fold_snapshot())
    assert rows[-1]["meters"]["tool_calls"]["committed"] == 24
    assert not rows[-1]["notice_pending"]
    parent = await ledger.snapshot("root")
    folded = parent.model_copy(update={"committed": {M.MODEL_CALLS: 8}})
    reading = BudgetView.after_child(folded, rows[-1], now=0)
    assert reading.meters[M.TOOL_CALLS].committed == 24 and reading.notice_pending


@pytest.mark.asyncio
async def test_a_child_finishing_before_its_parent_parks_keeps_the_notice():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("root", "tief", BudgetLimits(limits={M.MODEL_CALLS: 10}))
    guard = await AccountGuard.start(ledger, "root", "s1", 1)
    rows = []
    report = SegmentBudgetReport(guard, lambda _, payload: rows.append(payload))
    folded = (await guard.fold_snapshot()).model_copy(update={"committed": {M.MODEL_CALLS: 8}})
    report.finish(folded)
    assert rows[-1]["notice_pending"]


@pytest.mark.asyncio
async def test_the_next_scope_starts_with_measured_tokens_even_if_the_previous_scope_has_closed():
    import time

    from inqtrix.harness import ProgressPublisher
    from inqtrix.providers.attempts import AttemptInfo, AttemptUsage, provider_attempt
    from inqtrix.runs.live_channel import LocalLiveChannel, progress_sender
    from inqtrix.harness.contracts.budget import BudgetView

    ledger = InMemoryBudgetLedger()
    await ledger.open_root("root", "tief", BudgetLimits(total_tokens=732))
    guard = await AccountGuard.start(ledger, "root", "s1", 1)
    events = []
    report = SegmentBudgetReport(guard, lambda _, payload: events.append(payload))
    channel = LocalLiveChannel()
    send = progress_sender(channel, tenant_id="test", run_id="root", ancestor_run_ids=(), segment_id="s1", attempt=1)
    publisher = ProgressPublisher(send)
    info = AttemptInfo("agent_kernel", "local", "test", "chat", 1, 20, 10)
    with bind_budget_guard(guard, subject=None, report=report):
        for turn in range(3):
            with publisher.bind("run", "model_turn"):
                async with provider_attempt(info, label="test", deadline=time.monotonic() + 10) as settlement:
                    await publisher.pump()
                    frame, = (await channel.read_progress("test", "root")).values()
                    view = BudgetView.model_validate(frame["data"]["liveness"]["budget"])
                    assert view.run_token_ceiling is None
                    if turn:
                        assert view.meters[M.INPUT_TOKENS].committed == 15 * turn
                        assert view.meters[M.OUTPUT_TOKENS].committed == 4 * turn
                    settlement.usage = AttemptUsage(20, 4, cache_read_tokens=5)
            await publisher.pump()
            assert not await channel.read_progress("test", "root")
    assert len(events) == 1
    assert (await guard.fold_snapshot()).measured_usage == {"prompt_tokens": 45, "completion_tokens": 12}
