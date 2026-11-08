from types import SimpleNamespace

from discord import Permissions

from utils.server.logs import AUDIT_EVENTS, CATEGORIES, clip, describe_changes, describe_target


def test_every_audit_event_has_a_real_category():
    assert {category for category, _, _ in AUDIT_EVENTS.values()} <= set(CATEGORIES)


def test_clip_stays_within_the_limit():
    assert clip("short", 10) == "short"
    assert len(clip("x" * 50, 10)) == 10


def test_describe_changes_shows_only_what_changed():
    assert describe_changes({"name": "old", "nsfw": False}, {"name": "new", "nsfw": False}) == ["**Name:** old → new"]


def test_describe_changes_splits_roles_into_added_and_removed():
    added, removed = SimpleNamespace(mention="<@&1>"), SimpleNamespace(id=2)
    assert describe_changes({"roles": [removed]}, {"roles": [added]}) == ["**Roles added:** <@&1>", "**Roles removed:** `2`"]


def test_describe_changes_lists_only_permissions_that_moved():
    lines = describe_changes({"permissions": Permissions(kick_members=True, send_messages=True)},
                             {"permissions": Permissions(ban_members=True, send_messages=True)})
    assert lines == ["**Permissions added:** ban_members", "**Permissions removed:** kick_members"]


def test_deleted_targets_use_their_old_name():
    assert describe_target(SimpleNamespace(id=5), {"name": "general"}) == "general (`5`)"
    assert describe_target(SimpleNamespace(mention="<#5>", id=5), {}) == "<#5>"
