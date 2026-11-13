from datetime import datetime

from database import database
from database.society import GrantSubmission
from utils.society.grant_submissions import withdraw_grant


async def test_withdraw_frees_a_grant_lost_mid_submit(monkeypatch):
    calls = []

    async def set_grant(*args):
        calls.append(args)
    monkeypatch.setattr(database.society, "set_grant", set_grant)

    # lost mid-submit: freed without asking rubric
    assert await withdraw_grant(1, "asset_grants", "t", GrantSubmission(submitted_at=datetime(2026, 1, 1)), None) is None
    assert calls == [(1, "asset_grants", "t", None)]

    # still submitting rn: left alone
    assert "still being submitted" in await withdraw_grant(1, "asset_grants", "t", GrantSubmission(), None)  # type: ignore[operator]
    assert len(calls) == 1
