"""Complete event history indexed by the keyword table's grouping keys.

Indexes are maintained for every event, independently of the active ruleset.
Window queries use binary search; old ruleset changes cannot lose feature data.
"""
from bisect import bisect_left, bisect_right

from .evaluator import MISSING, json_key, key_of


class EventHistory:
    def __init__(self):
        self.events = []
        self.index = {}

    def append(self, item):
        t, event = item
        entry = (t, len(self.events), event)
        self.events.append(item)
        for kind in ('account', 'customer', 'card', 'device', 'payee'):
            value = key_of(event, kind)
            if value is MISSING:
                continue
            key = (kind, json_key(value), event['type'])
            times, entries = self.index.setdefault(key, ([], []))
            times.append(t)
            entries.append(entry)

    def __iter__(self):
        return iter(self.events)

    def __len__(self):
        return len(self.events)

    def candidates(self, key, value, types, lo=None, hi=None):
        found = []
        value = json_key(value)
        for typ in types:
            bucket = self.index.get((key, value, typ))
            if bucket is None:
                continue
            times, entries = bucket
            start = bisect_left(times, lo) if lo is not None else 0
            end = bisect_right(times, hi) if hi is not None else len(times)
            found.extend(entries[start:end])
        # Latest features use processed seq order, including equal timestamps.
        found.sort(key=lambda entry: entry[1])
        return [(t, event) for t, _, event in found]
