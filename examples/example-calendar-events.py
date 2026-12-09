"""An event-sourced calendar, with local overrides on top of a central store. See pypersistable.events.

An exchange's holiday calendar lives in a central store that we do not fully trust. We keep our own corrections in
a local store placed in front of it, using a UnionStore. The example shows:

- The central store creating the calendar with its holidays.
- Us adding a holiday we expect before the central store has it, then deleting ours once it does.
- Us removing a central holiday (the Grinch steals Christmas). It stays removed whatever the central store does next.
- A provisional holiday of ours, which gives way as soon as the central store publishes its own.
- Undoing a mistaken amendment by deleting it rather than amending back, so the history shows what happened.
"""  # noqa: N999

import datetime as dt
from dataclasses import dataclass
from tempfile import TemporaryDirectory
from typing import TypedDict

from pypersistable import FSStore, IdField, TypeRegistry, UnionStore
from pypersistable.events import StoredTimeline, Timelined


class CalendarState(TypedDict, total=False):
    holidays: dict[dt.date, str]
    """Holiday dates and their names"""


@dataclass(frozen=True)
class Calendar(Timelined[CalendarState]):
    name: IdField[str]


TypeRegistry().register("Calendar", Calendar)


def show(
    title: str,
    timeline: StoredTimeline[CalendarState],
    effective_time: dt.datetime = dt.datetime.max,
):
    print(f"\n{title}")
    holidays = timeline.state(effective_time).get("holidays", {})
    for date, name in sorted(holidays.items()):
        print(f"  {date}: {name}")


def on(day: int, month: int = 9) -> dt.datetime:
    return dt.datetime(2022, month, day, 9, tzinfo=dt.UTC)


def main():
    with TemporaryDirectory() as central_dir, TemporaryDirectory() as local_dir:
        central = FSStore(f"file://{central_dir}")
        # Our local store in front of the central one. We read and write through this
        union = UnionStore(FSStore(f"file://{local_dir}"), central)

        xlon = Calendar(name="XLON")
        theirs, ours = xlon.timeline(central), xlon.timeline(union)
        funeral, christmas, boxing, new_year = (
            dt.date(2022, 9, 19),
            dt.date(2022, 12, 25),
            dt.date(2022, 12, 26),
            dt.date(2023, 1, 2),
        )
        theirs.create(
            {"holidays": {christmas: "Christmas Day", boxing: "Boxing Day"}},
            effective_time=on(1, 1),
        )
        show(
            "1 September: only the central store has events, so we see its calendar",
            ours,
        )

        # --- A holiday we expect, before the central store has it
        expected = ours.amend(
            {"holidays": {funeral: "State funeral (expected)"}}, effective_time=on(9)
        )
        show("9 September: we add the holiday we expect to our local store", ours)
        show("   ...the central store on its own does not have it", theirs)

        theirs.amend(
            {"holidays": {funeral: "Bank Holiday for the State Funeral"}},
            effective_time=on(12),
        )
        show("12 September: the central store adds it too, but ours still wins", ours)
        ours.delete(expected, effective_time=on(13))
        show("13 September: we delete ours, so the central one shows", ours)
        show(
            "   ...and we can still see the calendar as we had it on 10 September",
            ours,
            on(10),
        )

        # --- Removing a central holiday: the Grinch steals Christmas
        ours.remove(("holidays", christmas), effective_time=on(14))
        show(
            "14 September: the Grinch steals Christmas, so we remove 25 December", ours
        )
        theirs.amend({"holidays": {christmas: "Christmas"}}, effective_time=on(15))
        show(
            "15 September: the central store renames 25 December, but it stays stolen",
            ours,
        )

        # --- A provisional holiday: ours only until the central store has its own
        ours.amend(
            {"holidays": {new_year: "New Year (expected)"}},
            provisional=True,
            effective_time=on(17),
        )
        show("17 September: a provisional holiday of ours", ours)
        theirs.amend(
            {"holidays": {new_year: "New Year's Day (substitute)"}},
            effective_time=on(18),
        )
        show(
            "18 September: the central store publishes its own, so ours gives way", ours
        )

        # --- Undoing an amendment by deleting it
        mistaken = ours.amend(
            {"holidays": {boxing: "St Stephen's Day"}}, effective_time=on(20)
        )
        show("20 September: we rename Boxing Day by mistake", ours)
        ours.delete(mistaken, effective_time=on(21))
        show("21 September: we delete that amendment rather than amending back", ours)

        print("\nThe full history: the central store's events, then ours")
        for event in ours.events():
            effective = event.object_effective_time
            print(f"  {event.number:2} {effective:%d %b}: {type(event).__name__}")


if __name__ == "__main__":
    main()
