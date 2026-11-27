from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings
from app.domain import assess
from app.evaluation import CASES, run_case
from app.models import Plan
from app.store import Store


@pytest.mark.parametrize("strategy", ["single", "multi"])
@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_business_scenarios(tmp_path, case, strategy):
    result = run_case(Settings(tmp_path), case, strategy)
    assert result["passed"], result


@pytest.mark.parametrize(
    "days,reason,kind",
    [
        (7, "change_mind", "eligible"),
        (8, "change_mind", "rejected"),
        (30, "quality", "eligible"),
        (31, "quality", "handoff"),
    ],
)
def test_policy_time_boundaries(tmp_path, days, reason, kind):
    store = Store(tmp_path)
    with store.connect() as db:
        db.execute(
            "UPDATE orders SET delivered_at=? WHERE id='O1003'",
            ((datetime.now(timezone.utc) - timedelta(days=days)).isoformat(),),
        )
    plan = Plan(action="return", order_id="O1003", item_id="I3001", reason=reason)
    assert assess(plan, store.order("C001", "O1003"))["kind"] == kind
