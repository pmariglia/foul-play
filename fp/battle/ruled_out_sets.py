import logging
from typing import Callable

logger = logging.getLogger(__name__)


class RuledOutSets:
    """
    Remembers the sets that the damage checks removed, because removing them can turn out to be wrong

    The checks remove sets from lists that belong to the datasets. This keeps what those lists had
    before, and puts sets back into the same lists
    """

    def __init__(self):
        # [(list, what it had before any set was ruled out)]
        self._original = []
        # the same, but from before the opponent's active pokemon switched in
        self._before_switch_in = []

    def __deepcopy__(self, memo):
        # battle copies share the datasets as well, see `BattleMode.__deepcopy__`
        return self

    def is_empty(self) -> bool:
        return not self._original

    def remember(self, sets: list):
        """To be called before sets are removed from this list"""
        for remembered in (self._original, self._before_switch_in):
            if not any(known is sets for known, _ in remembered):
                remembered.append((sets, list(sets)))

    def opponent_switched_in(self):
        self._before_switch_in.clear()

    def undo_since_switch_in(self):
        """The active pokemon is a zoroark, so the damage says nothing about its disguise"""
        for sets, before in self._before_switch_in:
            if len(sets) != len(before):
                logger.info(
                    "Restoring {} sets ruled out because of zoroark".format(
                        len(before) - len(sets)
                    )
                )
            sets[:] = before
        self._before_switch_in.clear()

    def restore_if_none_fit(self, sets: list, fits: Callable):
        """
        Put back the sets that fit if none of the remaining ones do. The pokemon has one of them, so
        ruling out all of them was wrong
        """
        original = next((o for known, o in self._original if known is sets), None)
        if original is None or any(fits(s) for s in sets):
            return

        remaining = {id(s) for s in sets}
        restored = [s for s in original if fits(s)]
        if restored:
            logger.info("Restoring {} wrongly ruled out sets".format(len(restored)))
            sets[:] = [s for s in original if id(s) in remaining or fits(s)]
