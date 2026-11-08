from collections import defaultdict, deque

from discord import Permissions

# members get these just by being given a role, so granting them is how a nuke starts
DANGEROUS_PERMISSIONS = Permissions(administrator=True, manage_guild=True, manage_roles=True, manage_channels=True,
                                    manage_messages=True, kick_members=True, ban_members=True, moderate_members=True,
                                    mention_everyone=True, manage_webhooks=True)

# action -> how many are allowed per window before the person is punished
DEFAULT_LIMITS = {
    "channel_delete": 2,
    "channel_create": 4,
    "role_delete": 2,
    "role_create": 4,
    "ban": 3,
    "kick": 3,
    "webhook_create": 2,
    "member_prune": 0,  # one prune can remove most of a server and can't be undone
}
DEFAULT_WINDOW = 30
PUNISHMENTS = ["quarantine", "kick", "ban"]

def is_dangerous(permissions: Permissions) -> bool:
    return bool(permissions.value & DANGEROUS_PERMISSIONS.value)

def gained_dangerous(before: Permissions, after: Permissions) -> bool:
    return bool((after.value & ~before.value) & DANGEROUS_PERMISSIONS.value)


class RateTracker:
    # (guild, user, action) -> times, and what they did, for counting and undoing
    def __init__(self):
        self.hits: dict[tuple[int, int, str], deque[float]] = defaultdict(deque)
        self.recent: dict[tuple[int, int], deque[tuple[float, str, int]]] = defaultdict(deque)

    def hit(self, guild_id: int, user_id: int, action: str, target_id: int, now: float, window: float) -> int:
        times = self.hits[(guild_id, user_id, action)]
        times.append(now)
        while times and now - times[0] > window:
            times.popleft()
        done = self.recent[(guild_id, user_id)]
        done.append((now, action, target_id))
        while done and now - done[0][0] > window:
            done.popleft()
        return len(times)

    def take_recent(self, guild_id: int, user_id: int) -> list[tuple[str, int]]:
        # what this person did inside the window, oldest first, cleared so it's only undone once
        done = self.recent.pop((guild_id, user_id), deque())
        for key in [k for k in self.hits if k[:2] == (guild_id, user_id)]:
            del self.hits[key]
        return [(action, target) for _, action, target in done]


def over_limit(action: str, count: int, limits: dict[str, int]) -> bool:
    return count > limits.get(action, DEFAULT_LIMITS.get(action, 1_000_000))
