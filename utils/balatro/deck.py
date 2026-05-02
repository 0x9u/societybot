from __future__ import annotations

from typing import Iterable, Iterator, List

from .cards import ALL_RANKS, Card, Enhancement, Rank, Suit


class Deck:
    def __init__(self, cards: Iterable[Card] | None = None):
        self._cards: List[Card] = list(cards) if cards else []

    def __iter__(self) -> Iterator[Card]:
        return iter(self._cards)

    def __len__(self) -> int:
        return len(self._cards)

    @property
    def cards(self) -> List[Card]:
        return self._cards

    def get_matching_suit_count(self, suit: Suit, smeared_joker: bool) -> int:
        count = 0
        for card in self._cards:
            if (card.suit == suit
                    or card.enhancement == Enhancement.WILD
                    or (smeared_joker and card.suit.color == suit.color)):
                count += 1
        return count

    def check_matching_suit(self, count: int, smeared_joker: bool) -> bool:
        return any(
            self.get_matching_suit_count(s, smeared_joker) == count
            for s in (Suit.SPADES, Suit.HEARTS, Suit.DIAMONDS, Suit.CLUBS)
        )

    def _is_consecutive(self, shortcut: bool, ace_low: bool) -> bool:
        def rank_value(card: Card) -> int:
            r = card.rank
            if r == Rank.JACK:
                return 11
            if r == Rank.QUEEN:
                return 12
            if r == Rank.KING:
                return 13
            if r == Rank.ACE:
                return 1 if ace_low else 14
            # 2..10
            return ALL_RANKS.index(r) + 2

        if not self._cards:
            return False
        sorted_cards = sorted(self._cards, key=rank_value)
        for a, b in zip(sorted_cards, sorted_cards[1:]):
            diff = rank_value(b) - rank_value(a)
            if diff == 1:
                continue
            if shortcut and diff == 2:
                continue
            return False
        return True

    def check_consecutive_rank(self, shortcut: bool) -> bool:
        return self._is_consecutive(shortcut, ace_low=False) or self._is_consecutive(shortcut, ace_low=True)

    def _exclude_card(self, i: int) -> "Deck":
        return Deck([c for j, c in enumerate(self._cards) if j != i])

    def check_consecutive_rank_4(self, shortcut: bool) -> bool:
        if len(self._cards) < 4:
            return False
        if len(self._cards) == 4:
            return self.check_consecutive_rank(shortcut)
        return any(self._exclude_card(i).check_consecutive_rank(shortcut) for i in range(len(self._cards)))

    def check_card_matches_consecutive_rank_4(self, card: Card, shortcut: bool) -> bool:
        try:
            pos = self._cards.index(card)
        except ValueError:
            return False
        for i in range(len(self._cards)):
            if i == pos:
                continue
            if self._exclude_card(i).check_consecutive_rank(shortcut):
                return True
        return False

    def check_highest_rank(self, card: Card) -> bool:
        if not self._cards:
            return False
        max_rank_value = max(c.rank.order for c in self._cards)
        for c in self._cards:
            if c.rank.order == max_rank_value:
                return c == card
        return False

    def check_card_matches_rank(self, rank: Rank, count: int) -> bool:
        return sum(1 for c in self._cards if c.rank == rank) >= count

    def check_case_rank(self, matching_ranks: List[int]) -> bool:
        cloned = list(self._cards)
        for needed in matching_ranks:
            found = False
            for rank in ALL_RANKS:
                if sum(1 for c in cloned if c.rank == rank) >= needed:
                    cloned = [c for c in cloned if c.rank != rank]
                    found = True
                    break
            if not found:
                return False
        return True
