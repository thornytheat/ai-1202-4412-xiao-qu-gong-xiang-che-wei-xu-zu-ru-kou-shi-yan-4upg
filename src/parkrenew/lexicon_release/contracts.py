from dataclasses import dataclass

from ..storage import Problem, as_object, key, many, number, whole

TURN_FIELDS = {'text', 'scope', 'shift_hours', 'amount', 'limit', 'district', 'category'}


def read_turn(raw):
    row = as_object(raw, 'probe turn')
    unknown = sorted(set(row) - TURN_FIELDS)
    if unknown:
        raise Problem('unrecognized_turn_field', ', '.join(unknown))
    case = {'text': key(row.get('text'), 'text', 420)}
    if 'scope' in row:
        case['scope'] = key(row['scope'], 'scope')
    if 'district' in row:
        case['district'] = key(row['district'], 'district')
    if 'category' in row:
        case['category'] = key(row['category'], 'category')
    if 'shift_hours' in row:
        case['shift_hours'] = number(row['shift_hours'], 'shift_hours')
    if 'amount' in row:
        case['amount'] = whole(row['amount'], 'amount', 1, 100_000)
    if 'limit' in row:
        case['limit'] = whole(row['limit'], 'limit', 1, 64)
    return case


@dataclass(frozen=True)
class ReleaseProbe:
    # One acceptance conversation: the first turn is the 首问, the rest are 续问.
    conversation: str
    turns: tuple

    @classmethod
    def read(cls, raw):
        row = as_object(raw, 'probe')
        turns = tuple(read_turn(item) for item in many(row.get('turns'), 'turns', 8))
        if not turns:
            raise Problem('empty_conversation', 'a probe needs at least one turn')
        return cls(key(row.get('conversation'), 'conversation'), turns)
