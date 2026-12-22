"""Line comparison with a fixed limit on its cost, because agents write the compared text."""

import difflib

# Comparing a heavily edited source file with its original takes under one million steps.
MAX_STEPS = 20_000_000


class BoundedMatcher(difflib.SequenceMatcher):
    """Stops searching for matches after MAX_STEPS. What is left then counts as changed."""

    def __init__(self, a, b, autojunk=True):
        super().__init__(None, a, b, autojunk)
        steps = len(a) + sum(len(self.b2j.get(item, ())) for item in a)
        self._searches = MAX_STEPS // max(steps, 1)

    def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
        if self._searches <= 0:
            return difflib.Match(alo, blo, 0)
        self._searches -= 1
        return super().find_longest_match(alo, ahi, blo, bhi)


def _range(start, stop):
    length = stop - start
    if length == 1:
        return str(start + 1)
    return f"{start + 1 if length else start},{length}"


def unified_diff(a, b, fromfile="", tofile="", n=3, lineterm="\n"):
    """difflib.unified_diff without file dates, using the bounded matcher."""
    header = [f"--- {fromfile}{lineterm}", f"+++ {tofile}{lineterm}"]
    for group in BoundedMatcher(a, b).get_grouped_opcodes(n):
        yield from header
        header = []
        first, last = group[0], group[-1]
        yield f"@@ -{_range(first[1], last[2])} +{_range(first[3], last[4])} @@{lineterm}"
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                yield from (" " + line for line in a[i1:i2])
                continue
            yield from ("-" + line for line in a[i1:i2])
            yield from ("+" + line for line in b[j1:j2])
