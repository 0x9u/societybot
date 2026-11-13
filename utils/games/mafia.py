import random
from typing import Any
from collections import Counter
from dataclasses import dataclass, field

MAFIA, DOCTOR, DETECTIVE, VILLAGER = "mafia", "doctor", "detective", "villager"
MIN_PLAYERS, MAX_PLAYERS = 4, 16
SKIP = 0  # a day vote for nobody

ROLE_INFO = {
    MAFIA: ":knife: **Mafia**: each night, pick someone to kill with the other mafia. Win when you equal the town.",
    DOCTOR: ":stethoscope: **Doctor**: each night, pick someone to protect (yourself too). Win when the mafia are gone.",
    DETECTIVE: ":mag_right: **Detective**: each night, check one person to find out if they're mafia. Win when the mafia are gone.",
    VILLAGER: ":farmer: **Villager**: no night action, find the mafia and vote them out during the day.",
}

def roles_for(n: int) -> list[str]:
    mafia = max(1, n // 4)
    special = [DOCTOR] * (n >= 5) + [DETECTIVE] * (n >= 6)
    return [MAFIA] * mafia + special + [VILLAGER] * (n - mafia - len(special))

def plurality(votes: list[int], rng: Any = random) -> int | None:
    # most voted, ties broken at random, None for no votes
    if not votes:
        return None
    counts = Counter(votes)
    top = max(counts.values())
    return rng.choice(sorted(t for t, c in counts.items() if c == top))


@dataclass(eq=False)
class Player:
    id: int
    name: str
    role: str = VILLAGER
    alive: bool = True


@dataclass
class Mafia:
    rng: random.Random | None = None
    players: list[Player] = field(default_factory=list)
    phase: str = "lobby"  # lobby, night, day, over
    day: int = 0
    kills: dict[int, int] = field(default_factory=dict)  # mafia to target
    save: int | None = None
    checked: set[int] = field(default_factory=set)  # detectives who used their check tonight
    votes: dict[int, int] = field(default_factory=dict)  # voter to target or SKIP
    log: list[str] = field(default_factory=list)
    winner: str | None = None

    def player(self, user_id: int) -> Player | None:
        return next((p for p in self.players if p.id == user_id), None)

    def alive(self, role: str | None = None) -> list[Player]:
        return [p for p in self.players if p.alive and (role is None or p.role == role)]

    def start(self):
        roles = roles_for(len(self.players))
        (self.rng or random).shuffle(roles)
        for player, role in zip(self.players, roles):
            player.role = role
        self.day = 1
        self._night()

    def _night(self):
        self.phase = "night"
        self.kills, self.save, self.checked = {}, None, set()

    def targets(self, user_id: int) -> list[Player]:
        # who this player can pick right now
        me = self.player(user_id)
        if me is None or not me.alive:
            return []
        if self.phase == "day":
            return [p for p in self.alive() if p is not me]
        if self.phase != "night":
            return []
        if me.role == MAFIA:
            return [p for p in self.alive() if p.role != MAFIA]
        if me.role == DOCTOR:
            return self.alive()
        if me.role == DETECTIVE and me.id not in self.checked:
            return [p for p in self.alive() if p is not me]
        return []

    def night_action(self, user_id: int, target_id: int) -> str:
        # returns what to tell the player (privately)
        me = self.player(user_id)
        target = self.player(target_id)
        # phase matters, a night menu left open into the day would otherwise still work
        if self.phase != "night" or me is None or target is None or target not in self.targets(user_id):
            return "You can't pick them right now"
        if me.role == MAFIA:
            self.kills[me.id] = target.id
            return f"You voted to kill **{target.name}**"
        if me.role == DOCTOR:
            self.save = target.id
            return f"You'll protect **{target.name}** tonight"
        self.checked.add(me.id)
        return f"**{target.name}** is {':knife: **mafia**' if target.role == MAFIA else 'not mafia'}"

    def night_done(self) -> bool:
        return (all(m.id in self.kills for m in self.alive(MAFIA))
                and (not self.alive(DOCTOR) or self.save is not None)
                and all(d.id in self.checked for d in self.alive(DETECTIVE)))

    def nobody_acted(self) -> bool:
        if self.phase == "night":
            return not self.kills and self.save is None and not self.checked
        return not self.votes

    def resolve_night(self) -> Player | None:
        target = self.player(plurality(list(self.kills.values()), self.rng or random) or -1)
        killed = None
        if target is None:
            self.log.append(f"Night {self.day}: the mafia didn't agree on anyone")
        elif target.id == self.save:
            self.log.append(f"Night {self.day}: the mafia attacked **{target.name}**, but the doctor saved them")
        else:
            target.alive = False
            killed = target
            self.log.append(f"Night {self.day}: **{target.name}** was killed. They were a {target.role}")
        self.phase, self.votes = "day", {}
        self._check_winner()
        return killed

    def vote(self, user_id: int, target_id: int) -> str:
        me = self.player(user_id)
        if self.phase != "day" or me is None or not me.alive:
            return "You can't vote right now"
        if target_id != SKIP and self.player(target_id) not in self.targets(user_id):
            return "You can't vote for them"
        self.votes[user_id] = target_id
        return "You voted to skip" if target_id == SKIP else f"You voted for **{self.player(target_id).name}**"  # type: ignore[union-attr]

    def day_done(self) -> bool:
        return all(p.id in self.votes for p in self.alive())

    def resolve_day(self) -> Player | None:
        counts = Counter(self.votes.values())
        skips = counts.pop(SKIP, 0)
        lynched = None
        top = max(counts.values(), default=0)
        leaders = [t for t, c in counts.items() if c == top]
        # lynch needs a clear leader w/ more votes than skip
        if top and len(leaders) == 1 and top > skips:
            lynched = self.player(leaders[0])
            lynched.alive = False  # type: ignore[union-attr]
            self.log.append(f"Day {self.day}: the town lynched **{lynched.name}** ({top} votes). They were a {lynched.role}")  # type: ignore[union-attr]
        else:
            self.log.append(f"Day {self.day}: nobody was lynched")
        self._check_winner()
        if self.phase != "over":
            self.day += 1
            self._night()
        return lynched

    def leave(self, user_id: int):
        player = self.player(user_id)
        if player is None:
            return
        if self.phase == "lobby":
            self.players.remove(player)
            return
        if player.alive:
            player.alive = False
            self.log.append(f"**{player.name}** left the game. They were a {player.role}")
            # their own pick, and any pick of them, which would otherwise be wasted on someone already gone
            self.kills = {k: t for k, t in self.kills.items() if user_id not in (k, t)}
            self.votes = {v: t for v, t in self.votes.items() if user_id not in (v, t)}
            self._check_winner()

    def _check_winner(self):
        mafia = len(self.alive(MAFIA))
        town = len(self.alive()) - mafia
        if mafia == 0:
            self.winner = "town"
        elif mafia >= town:
            self.winner = "mafia"
        if self.winner:
            self.phase = "over"
