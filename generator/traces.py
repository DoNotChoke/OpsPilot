"""What becomes of a trace when one of its calls is slow, fails or never arrives.

The tree of spans is built again around the call. What came after it moves, its callers wait
longer or fail too, and what a failed caller would have done next is left out.
"""

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple

from generator.profile import Shape, Template

CLIENT = 3  # kind of a span that waits for another service
USER = "load-generator"  # goes on with the next request when one fails
OPTIONAL = {"email", "flagd"}  # callers go on without an answer from these
QUICK = 50  # us that a service needs to give up


class Blow(NamedTuple):
    """What happens to one call. Times in us."""

    wait: float = 0  # the caller waits this much longer
    stretch: float = 1  # the called service needs this many times as long
    error: str = ""  # the call fails with this text
    arrives: bool = True  # False: the called service never sees it


class Story(NamedTuple):
    """An example trace as it is written: rows as in `Shape`, and what went wrong."""

    spans: Sequence[tuple[int, int, int, int]]
    logs: Sequence[tuple[int, int, int]]
    failed: Mapping[int, str] = {}  # span -> error, never changed
    cries: Sequence[tuple[str, str, int, int]] = ()  # service, text, span, offset of an error log


# Caller, called service and time in us since the start of the trace -> what happens, if anything
Judge = Callable[[str, str, float], Blow | None]


class _Builder:
    """Writes the spans of one trace again, from the root down."""

    def __init__(
        self,
        shape: Shape,
        templates: Sequence[Template],
        judge: Judge,
        slower: Mapping[str, float],
    ) -> None:
        """Sort spans and logs by the span they belong to."""
        self.shape, self.judge, self.slower = shape, judge, slower
        self.services = [templates[row[0]].service for row in shape.spans]
        self.kinds = [templates[row[0]].fields.get("kind") for row in shape.spans]
        self.children: dict[int, list[int]] = defaultdict(list)
        for n, (_, parent, _, _) in enumerate(shape.spans):
            self.children[parent].append(n)
        for below in self.children.values():
            below.sort(key=lambda n: shape.spans[n][2])
        self.records: dict[int, list[tuple[int, int]]] = defaultdict(list)
        for number, span, offset in shape.logs:
            self.records[span].append((number, offset))
        self.spans: list[tuple[int, int, int, int]] = []
        self.logs: list[tuple[int, int, int]] = []
        self.failed: dict[int, str] = {}
        self.cries: list[tuple[str, str, int, int]] = []

    def _add(self, n: int, parent: int) -> int:
        """Reserve the place of a span, because its children need to know it."""
        self.spans.append((self.shape.spans[n][0], parent, 0, 0))
        return len(self.spans) - 1

    def _close(self, place: int, start: float, end: float, error: str) -> tuple[float, str]:
        """Fill in times and error of a span."""
        number, parent, _, _ = self.spans[place]
        self.spans[place] = (number, parent, round(start), max(0, round(end) - round(start)))
        if error:
            self.failed[place] = error
        return end, error

    def _called(self, n: int) -> int | None:
        """The span in another service that this span waits for."""
        below = self.children[n]
        if self.kinds[n] == CLIENT and len(below) == 1:
            return below[0] if self.services[below[0]] != self.services[n] else None
        return None

    def write(
        self, n: int, parent: int, start: float, stretch: float = 1, error: str = ""
    ) -> tuple[float, str]:
        """Write a span and everything below it; returns its new end and its error."""
        if (called := self._called(n)) is not None:
            return self._call(n, called, parent, start)
        _, _, first, length = self.shape.spans[n]
        last, place = first + length, self._add(n, parent)
        service = self.services[n]
        pace = stretch * self.slower.get(service, 1)
        cut = first + length / 2 if error else float("inf")  # it fails halfway
        done: list[tuple[float, float]] = []  # old and new end of the children

        def moved(old: float) -> float:
            """New time of something: its distance to what it waited for stays the same."""
            before = [ends for ends in done if ends[0] <= old]
            was, now = (max(e[k] for e in before) for k in (0, 1)) if before else (first, start)
            return now + (old - was) * (pace if old > was else 1)

        for child in self.children[n]:
            begin, took = self.shape.spans[child][2:]
            if begin >= cut:
                break
            end, problem = self.write(child, place, moved(begin), stretch)
            if begin < last:  # else it goes on after this span and nobody waits for it
                over = max(0, begin + took - last)
                done.append((begin + took - over, end - over))
            if problem and not self._goes_on(n, child):
                error, cut = problem, min(cut, begin + took)
        for number, offset in self.records[n]:
            if offset < cut:
                self.logs.append((number, place, round(moved(offset))))
        end = moved(last)
        if error:
            end = max([start, *(now for _, now in done)]) + QUICK
        return self._close(place, start, end, error)

    def _call(self, n: int, called: int, parent: int, start: float) -> tuple[float, str]:
        """Write a span that waits for another service, and what that service does."""
        _, _, first, length = self.shape.spans[n]
        _, _, begin, took = self.shape.spans[called]
        caller, service = self.services[n], self.services[called]
        blow, place = self.judge(caller, service, start) or Blow(), self._add(n, parent)
        self.logs += [
            (number, place, round(offset - first + start)) for number, offset in self.records[n]
        ]
        if not blow.arrives:
            end = start + QUICK + blow.wait
            self.cries.append(
                (caller, f"call to {service} failed: {blow.error}", place, round(end))
            )
            return self._close(place, start, end, blow.error)
        there = start + (begin - first) + blow.wait / 2
        end, error = self.write(called, place, there, blow.stretch, blow.error)
        if blow.error:
            self.cries.append((service, blow.error, place + 1, round(end)))
        return self._close(
            place, start, start + max(length + blow.wait + (end - there) - took, QUICK), error
        )

    def _goes_on(self, n: int, child: int) -> bool:
        """Whether a span carries on although something below it failed."""
        if self.services[n] == USER and self.kinds[n] != CLIENT:
            return True
        called = self._called(child)
        return called is not None and self.services[called] in OPTIONAL


def retell(
    shape: Shape,
    templates: Sequence[Template],
    judge: Judge = lambda *_: None,
    slower: Mapping[str, float] | None = None,
) -> Story:
    """The trace again, with what `judge` says about each call and with slower services."""
    builder = _Builder(shape, templates, judge, slower or {})
    builder.write(0, -1, 0)
    return Story(builder.spans, builder.logs, builder.failed, builder.cries)
