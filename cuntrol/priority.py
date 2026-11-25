"""Three priorities for owner cards: urgent, normal and low ("Egal").

A source says how urgent a card is with `urgency`: `critical`, `urgent`, `normal`
(the default when the field is missing) or `low`. Cuntrol shows three levels:

* `critical` and `urgent` are **urgent**. `critical` stays in the data, because
  only it can become "Heute kritisch" with a due date.
* `normal` and a missing value are **normal**.
* `low` is **low**: folded away at the bottom of "Für mich", not counted in the
  badges and never rung on the phone or the desktop.

The owner can set a card's priority by hand. That choice is viewer state in the
store (like archived and seen), never part of the card body, so it survives every
source rewrite and does not change the card's revision. Choosing the level the
source already gives removes the hand-set value again.
"""

LEVELS = ('urgent', 'normal', 'low')
LABELS = {'urgent': 'Dringend', 'normal': 'Normal', 'low': 'Egal'}
SOURCE_URGENCIES = ('normal', 'urgent', 'critical', 'low')


def source_level(urgency):
    """The level a source's `urgency` value stands for."""
    if urgency in ('urgent', 'critical'):
        return 'urgent'
    return 'low' if urgency == 'low' else 'normal'


def effective(card):
    """The level a card shows: the owner's hand-set value, else the source's."""
    manual = card.get('priority_manual')
    return manual if manual in LEVELS else source_level(card.get('urgency'))


def is_low(card):
    return effective(card) == 'low'


def parse(value):
    """A level from a request. None or an empty string means "as the source says"."""
    if value is None or value == '':
        return None
    if not isinstance(value, str) or value not in LEVELS:
        raise ValueError('Die Priorität muss urgent, normal oder low sein.')
    return value
