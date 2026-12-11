"""Event-sourced objects: objects whose state is built up from a history of events. Start at Timelined."""

import datetime as dt
import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, make_dataclass, replace
from functools import cache, partial, reduce
from itertools import batched, chain
from types import get_original_bases
from typing import Annotated, Any, cast, get_args, get_origin, is_typeddict, overload

from pydantic import BeforeValidator, ConfigDict
from pydantic_core import to_json

from .persistable import Identifiable, IdField, Persistable, Unique
from .persistable_store import PersistableStore
from .query import col, select
from .reference import Reference
from .type_registry import TypeRegistry
from .typed_cache import type_adapter
from .union_store import UnionStore

# A state (or part of one) in JSON form, so every key is a string
type _Json = dict[str, Any]
# The keys leading to a value inside a state, e.g. ("holidays", "2022-09-19")
type _Path = tuple[str, ...]

# Stands in for the entry time of a timeline that has never been written: see StoredTimeline._write
_NEVER = dt.datetime.min.replace(tzinfo=dt.UTC)


def _given(value: Any) -> Any:
    """Removes every None from a state, at any depth.

    Parquet stores a missing key as null, so it comes back as None: dropping the Nones turns it back into a missing
    key. The side effect is that setting a key to None is the same as leaving it out.
    """
    if isinstance(value, Mapping):
        return {k: _given(v) for k, v in value.items() if v is not None}
    if isinstance(value, list | tuple):
        return [_given(v) for v in value]
    return value


@dataclass(frozen=True)
class State[T: Mapping[str, Any]](Unique):
    """Holds a state so that it can be persisted. A state is a TypedDict, which cannot be persisted on its own, so
    it is wrapped in one of these and events refer to it by Reference.

    State[CalendarState] is the class that holds CalendarStates. The store needs a separate class for each kind of
    state, because a class is what gives it a table with fixed columns, so State[CalendarState] is a real subclass
    of State, registered under the name "CalendarState". Use it to query the stored states.
    """

    value: T

    def as_json(self) -> _Json:
        """The state in JSON form, so every key is a string: a date key becomes "2022-09-19", for example."""
        return type_adapter(type(self)).dump_python(self, mode="json")["value"]

    @classmethod
    @cache
    def __class_getitem__(cls, of: Any) -> Any:
        # Makes the subclass that holds states of the TypedDict `of`. Cached, so there is one per TypedDict
        if not is_typeddict(of):
            raise TypeError(f"A state must be a TypedDict: {of!r} is not")
        made = make_dataclass(
            of.__name__,
            [("value", Annotated[of, BeforeValidator(_given)])],
            bases=(cls,),
            frozen=True,
            # Reject keys that the TypedDict does not declare, rather than silently dropping them
            namespace={"__pydantic_config__": ConfigDict(extra="forbid")},
        )
        TypeRegistry().register(of.__name__, made)
        return made


def _merged(base: _Json, over: _Json) -> _Json:
    # Deep merge: values in `over` replace those in `base`, except that nested dicts are merged key by key
    return {
        **base,
        **{
            k: _merged(b, v)
            if isinstance(v, dict) and isinstance(b := base.get(k), dict)
            else v
            for k, v in over.items()
        },
    }


def _without(state: _Json, path: _Path) -> _Json:
    # The state with the value at `path` removed. If there is nothing at `path`, the state is returned unchanged
    key, *rest = path
    if not rest:
        return {k: v for k, v in state.items() if k != key}
    held = state.get(key)
    return (
        {**state, key: _without(held, tuple(rest))} if isinstance(held, dict) else state
    )


def _holds(state: Any, path: _Path) -> bool:
    # Whether the state has a value at `path`
    return not path or (
        isinstance(state, dict)
        and path[0] in state
        and _holds(state[path[0]], path[1:])
    )


def _leaves(state: _Json, at: _Path = ()) -> Iterator[_Path]:
    # The path to every value in the state that is not itself a (non-empty) dict
    for key, value in state.items():
        if isinstance(value, dict) and value:
            yield from _leaves(value, (*at, key))
        else:
            yield (*at, key)


@dataclass(frozen=True)
class Timeline(Identifiable):
    """Identifies one state of one subject, e.g. the PositionState of a particular deal. Every event refers to one.

    It is rewritten each time an event is added. That is what stops two writers adding events at the same time: the
    second one is writing a timeline that has changed since they read it, so the store raises a WriteConflictError.
    """

    subject: IdField[str]
    """The object_id of the subject"""
    of: IdField[str]
    """The name of the state's TypedDict"""
    last: str = field(default="", compare=False)
    """The object_id of the most recent event in this store.

    Ignored when comparing timelines. Otherwise an event would stop being equal to itself once later events had been
    written, because it would be read back with a newer timeline.
    """


@dataclass(frozen=True, kw_only=True)
class Event(Unique):
    """Base class of the events in a timeline. Events are written by the methods of StoredTimeline, not directly.

    An event holds no time of its own. Like any stored object it has an effective time and an entry time, which you
    can read from its object_effective_time and object_entry_time.
    """

    timeline: Reference[Timeline]
    number: int
    """Its position in the timeline: one more than the highest number the writer could see, in any store of the
    union"""
    provisional: bool = False
    """Only matters in a UnionStore. Normally our event wins over events in the stores behind ours. A provisional
    event instead gives way: it is ignored once a store behind gets an event that we had not seen and that changes
    any of the same values."""
    seen: tuple[str, ...] = ()
    """Only set in a UnionStore: for each store behind ours, the object_id of the last event the writer saw there.
    This is how we tell which of their events were written without our writer knowing about them."""

    def apply(self, state: _Json) -> _Json:
        """Returns the state after this event, given the state before it.

        The default is no change, which suits events that do not touch the state (Deleted, Cancelled).
        """
        return state

    def affects(self) -> Iterable[_Path]:
        """The paths of the values this event sets or removes. The empty path means the whole state."""
        return ()

    def overlaps(self, other: "Event") -> bool:
        """Whether the two events touch any of the same values.

        They do if a path of one equals, or leads into, a path of the other: ("holidays",) overlaps
        ("holidays", "2022-09-19").
        """
        return any(
            p[:n] == q[:n]
            for p in self.affects()
            for q in other.affects()
            for n in (min(len(p), len(q)),)
        )


@dataclass(frozen=True, kw_only=True)
class Created(Event):
    """Sets the whole state, replacing whatever was there before."""

    state: Reference[State]

    def apply(self, state: _Json) -> _Json:
        return self.state.as_json()

    def affects(self) -> Iterable[_Path]:
        return ((),)


@dataclass(frozen=True, kw_only=True)
class Amended(Event):
    """Changes part of the state."""

    state: Reference[State]
    """Only the keys being changed"""
    overlay: bool = True
    """If True, nested dicts are merged into the existing ones. If False, each top-level key given replaces the
    existing value outright."""

    def apply(self, state: _Json) -> _Json:
        over = self.state.as_json()
        return _merged(state, over) if self.overlay else {**state, **over}

    def affects(self) -> Iterable[_Path]:
        over = self.state.as_json()
        return _leaves(over) if self.overlay else ((k,) for k in over)


@dataclass(frozen=True, kw_only=True)
class Removed(Event):
    """Removes values from the state."""

    paths: tuple[tuple[str, ...], ...]
    """The path to each value removed. Keys are in their JSON form, e.g. a date is "2022-09-19"."""

    def apply(self, state: _Json) -> _Json:
        return reduce(_without, self.paths, state)

    def affects(self) -> Iterable[_Path]:
        return self.paths


@dataclass(frozen=True, kw_only=True)
class Deleted(Event):
    """Undoes another event, as if it had never been written. A Deleted event can itself be deleted."""

    deletes: str
    """The object_id of the event being deleted.

    Held as text rather than a Reference because the event may live in a store behind ours, and writing a Reference
    would copy it into our store.
    """


@dataclass(frozen=True, kw_only=True)
class Cancelled(Event):
    """Marks the timeline as cancelled. The state is left as it was."""


_EVENTS = (Created, Amended, Removed, Deleted, Cancelled)
for _typ in (Timeline, *_EVENTS):
    TypeRegistry().register(f"Event{_typ.__name__}", _typ)


def _id(event: Event) -> str:
    return str(event.object_id)


def _state(events: Iterable[Event]) -> _Json:
    """The state you get by applying the events in order, starting from an empty state"""
    return reduce(lambda state, event: event.apply(state), events, {})


def _deleted(layers: list[list[Event]]) -> set[str]:
    """The object_ids of the events that have been deleted.

    Works from the newest event back. A Deleted event is always newer than the event it deletes, so by the time we
    reach one we already know whether it has itself been deleted, in which case it deletes nothing.
    """
    deleted: set[str] = set()
    for event in sorted(chain.from_iterable(layers), key=lambda e: -e.number):
        if isinstance(event, Deleted) and _id(event) not in deleted:
            deleted.add(event.deletes)
    return deleted


def _as_of(
    layers: list[list[Event]], effective_time: dt.datetime, entry_time: dt.datetime
) -> list[list[Event]]:
    """The events of each store as of the two times: without those that take effect after effective_time or were
    written after entry_time. As in the stores, datetime.max means no limit."""

    def by(time: dt.datetime | None, limit: dt.datetime) -> bool:
        return limit == dt.datetime.max or (time is not None and time <= limit)

    return [
        [
            e
            for e in layer
            if by(e.object_effective_time, effective_time)
            and by(e.object_entry_time, entry_time)
        ]
        for layer in layers
    ]


def _unseen(event: Event, behind: list[list[Event]]) -> Iterator[Event]:
    """The events in the stores behind that the writer of `event` had not seen: those after the last one it saw"""
    for layer in behind:
        last = max((e.number for e in layer if _id(e) in event.seen), default=0)
        yield from (e for e in layer if e.number > last)


def _active(
    layers: list[list[Event]], known: list[list[Event]] | None = None
) -> list[Event]:
    """The events that count towards the state, in the order they are applied.

    `layers` holds the events of each store, back store first. Each store's events are applied after those of the
    stores behind it, so ours win. Left out are deleted events, the Deleted events themselves, and provisional
    events that have given way (see Event.provisional).

    known: every event of each store, if `layers` holds only those as of a time. We need them all to work out what
    the writer of a provisional event had seen, because the last event it saw may not be among those in `layers`.
    """
    known = layers if known is None else known
    deleted = _deleted(layers)
    active: list[Event] = []
    for i, layer in enumerate(layers):
        behind = set(map(_id, active))
        active += (
            e
            for e in layer
            if _id(e) not in deleted
            and not isinstance(e, Deleted)
            and not (
                e.provisional
                and any(
                    _id(o) in behind and e.overlaps(o) for o in _unseen(e, known[:i])
                )
            )
        )
    return active


def _layers(store: PersistableStore) -> Iterator[PersistableStore]:
    # The individual stores of a store, front first: a UnionStore's layers (flattened), or just the store itself
    if isinstance(store, UnionStore):
        for layer in store.layers:
            yield from _layers(layer)
    else:
        yield store


def _read(
    store: PersistableStore, timelines: Iterable[Timeline]
) -> dict[Timeline, list[list[Event]]]:
    """The events of each of the timelines, read together. For each, they are those of each store, back store first,
    each store's in the order written"""
    layers = list(reversed(list(_layers(store))))
    events: dict[Timeline, list[list[Event]]] = {
        timeline: [[] for _ in layers] for timeline in timelines
    }
    # A query for each so many, as a database takes only so many values
    for some in batched(events, 10_000):
        found = select(*_EVENTS).where(lambda e, some=some: col(e.timeline).in_(some))
        for at, layer in enumerate(layers):
            for event in sorted(layer.exec(found), key=lambda e: e.number):
                events[event.timeline][at].append(event)
    return events


def _text(key: Any) -> str:
    # A key as it appears in JSON, e.g. date(2022, 9, 19) -> "2022-09-19"
    return next(iter(json.loads(to_json({key: None}))))


@dataclass(frozen=True)
class StoredTimeline[T: Mapping[str, Any]]:
    """One state of one subject, as held in a particular store. Get one from subject.timeline(store).

    The state is never stored directly. It is worked out by applying the timeline's events in order. Events are only
    ever added, using these methods:

    - create: set the whole state
    - amend: change part of it
    - remove: remove values from it
    - delete: undo an earlier event, as if it had never happened
    - cancel: mark the timeline as cancelled

    Each method checks the change is allowed, writes one event and returns it. With a UnionStore the event goes to
    the front store, and the events of every store in the union are read.
    """

    subject: Persistable
    of: type[T]
    store: PersistableStore

    def __str__(self) -> str:
        return f"{self.of.__name__} of {self.subject}"

    @property
    def timeline(self) -> Timeline:
        return Timeline(str(self.subject.object_id), self.of.__name__)

    def _read(self) -> list[list[Event]]:
        # The events of each store, back store first, each in the order written
        timeline = self.timeline
        return _read(self.store, [timeline])[timeline]

    def _valid(self, state: _Json) -> T:
        # Turns a state in JSON form back into the TypedDict, checking it on the way
        return type_adapter(self.of).validate_json(to_json(state))

    def _state(self, state: T) -> State:
        # Wraps a state in the object that is persisted
        return type_adapter(State[self.of]).validate_python({"value": state})

    def events(
        self,
        effective_time: dt.datetime = dt.datetime.max,
        entry_time: dt.datetime = dt.datetime.max,
    ) -> list[Event]:
        """Every event, including deleted ones: the back store's first, each store's in the order written.

        The two times read the timeline as of the past, and mean the same as when reading any object from a store.
        The other read methods take them too.

        effective_time: leave out events that take effect after this time.
        entry_time: leave out events written after this time, to see the timeline as we knew it then.
        """
        return list(
            chain.from_iterable(_as_of(self._read(), effective_time, entry_time))
        )

    def active(
        self,
        effective_time: dt.datetime = dt.datetime.max,
        entry_time: dt.datetime = dt.datetime.max,
    ) -> list[Event]:
        """The events that count towards the state, in the order they are applied"""
        known = self._read()
        return _active(_as_of(known, effective_time, entry_time), known)

    def state(
        self,
        effective_time: dt.datetime = dt.datetime.max,
        entry_time: dt.datetime = dt.datetime.max,
    ) -> T:
        """The current state. Empty if nothing has been created."""
        return self._valid(_state(self.active(effective_time, entry_time)))

    def cancelled(
        self,
        effective_time: dt.datetime = dt.datetime.max,
        entry_time: dt.datetime = dt.datetime.max,
    ) -> bool:
        """Whether the timeline has been cancelled (and the cancellation not deleted)"""
        return any(
            isinstance(e, Cancelled) for e in self.active(effective_time, entry_time)
        )

    def create(
        self,
        state: T,
        *,
        restate: bool = False,
        provisional: bool = False,
        effective_time: dt.datetime = dt.datetime.max,
    ) -> Created:
        """Sets the whole state. Also writes the subject, if the store does not have it yet.

        restate: pass True to replace the state of a timeline that already exists. Without it that is an error.
        provisional: see Event.provisional.
        effective_time: when the event takes effect, if not now. Reading the timeline as of an earlier effective time
        leaves the event out. It does not change the order events are applied in, which is always the order they
        were written in. The other methods that write an event take it too.
        """
        said = {"state": self._state(state), "provisional": provisional}
        return self._write(Created, effective_time, restate, **said)

    def amend(
        self,
        state: T,
        *,
        overlay: bool = True,
        provisional: bool = False,
        effective_time: dt.datetime = dt.datetime.max,
    ) -> Amended:
        """Changes part of the state. `state` holds only the keys being changed.

        overlay: see Amended.overlay.
        """
        said = {
            "state": self._state(state),
            "overlay": overlay,
            "provisional": provisional,
        }
        return self._write(Amended, effective_time, **said)

    def remove(
        self,
        *paths: tuple[Any, ...],
        provisional: bool = False,
        effective_time: dt.datetime = dt.datetime.max,
    ) -> Removed:
        """Removes values from the state. Each path is the keys leading to one value, e.g.
        ("holidays", date(2022, 9, 19))"""
        if not (paths and all(paths)):
            raise ValueError("Nothing to remove")
        said = {
            "paths": tuple(tuple(map(_text, p)) for p in paths),
            "provisional": provisional,
        }
        return self._write(Removed, effective_time, **said)

    def delete(
        self, event: Event, *, effective_time: dt.datetime = dt.datetime.max
    ) -> Deleted:
        """Undoes an event, so the state is as if it had never been written.

        Prefer this to amending back when a change was a mistake: the history then shows what really happened.
        """
        return self._write(Deleted, effective_time, deletes=_id(event))

    def cancel(self, *, effective_time: dt.datetime = dt.datetime.max) -> Cancelled:
        """Marks the timeline as cancelled. After this, the only change allowed is deleting the cancellation."""
        return self._write(Cancelled, effective_time)

    def _write[E: Event](
        self,
        kind: type[E],
        effective_time: dt.datetime,
        restate: bool = False,
        **said: Any,
    ) -> E:
        # Checks that an event of this kind is allowed, then writes it. `said` holds the event's own fields
        layers = self._read()
        known, active = list(chain.from_iterable(layers)), _active(layers)
        before = _state(active)
        created = any(isinstance(e, Created) for e in active)
        cancel = next((_id(e) for e in active if isinstance(e, Cancelled)), None)

        if cancel and said.get("deletes") != cancel:
            raise ValueError(f"{self} is cancelled")
        if kind is Created and created and not restate:
            raise ValueError(
                f"{self} has already been created: pass restate=True to replace it"
            )
        if kind in (Amended, Removed, Cancelled) and not created:
            raise ValueError(f"{self} has not been created")
        if kind is Deleted and said["deletes"] not in (
            set(map(_id, known)) - _deleted(layers)
        ):
            raise ValueError(
                f"The event is not part of {self}, or has already been deleted"
            )
        if kind is Removed and (
            missing := [p for p in said["paths"] if not _holds(before, p)]
        ):
            raise ValueError(f"{self} has no {', '.join('.'.join(p) for p in missing)}")

        event = kind(
            timeline=self.timeline,
            number=max((e.number for e in known), default=0) + 1,
            seen=tuple(_id(layer[-1]) for layer in layers[:-1] if layer),
            **said,
        )
        # Check that the state is still valid with this event added, e.g. it has not lost a required key
        self._valid(_state(_active([*layers[:-1], [*layers[-1], event]])))

        # The timeline is rewritten along with the event. We give it the entry time of the version we read (or
        # _NEVER if there was none), so the store refuses the write if someone else has added an event since
        front = next(_layers(self.store))
        timeline = replace(self.timeline, last=_id(event))
        read = front.read([timeline.object_id]).get(timeline.object_id)
        timeline._set_object_entry_time((read and read.object_entry_time) or _NEVER)
        written = replace(event, timeline=timeline)

        # With the subject, if this creates it: in one write, so that neither is persisted without the other
        new = kind is Created and not self.store.read([self.subject.object_id])
        self.store.write([*([self.subject] if new else []), written], effective_time)
        return cast(E, written)


@dataclass(frozen=True)
class _Timelines[S: Mapping[str, Any]]:
    """What subject.timeline returns. Call it with a store for the timeline of the subject's first state, or index
    it with a state type first for another: subject.timeline[PositionState](store)."""

    subject: "Timelined[S, *tuple[Any, ...]]"

    def __getitem__[T: Mapping[str, Any]](
        self, of: type[T]
    ) -> partial[StoredTimeline[T]]:
        if of not in self.subject.states():
            raise TypeError(f"{type(self.subject).__name__} has no {of.__name__}")
        return partial(StoredTimeline, self.subject, of)

    def __call__(self, store: PersistableStore) -> StoredTimeline[S]:
        return self[self.subject.states()[0]](store)


class _Timeline:
    # The descriptor behind Timelined.timeline. Being a descriptor lets it know which object it was read from,
    # and lets type checkers work out the state type from that object's class

    @overload
    def __get__(self, subject: None, owner: type) -> "_Timeline": ...
    @overload
    def __get__[S: Mapping[str, Any]](
        self, subject: "Timelined[S, *tuple[Any, ...]]", owner: type
    ) -> _Timelines[S]: ...
    def __get__(self, subject: Any, owner: type) -> Any:
        return self if subject is None else _Timelines(subject)


class Timelined[S: Mapping[str, Any], *More](Identifiable, abstract=True):
    """Base class for a persistable object whose state is built up from events. It is an Identifiable, so give it
    id fields.

    Declare each kind of state as a TypedDict and list them in the class definition. Use total=False, so that a
    change to part of the state can be written as the same type:

    class CalendarState(TypedDict, total=False):
        holidays: dict[dt.date, str]

    @dataclass(frozen=True)
    class Calendar(Timelined[CalendarState]):
        name: IdField[str]

    xlon = Calendar(name="XLON")
    holidays = xlon.timeline(store)
    holidays.create({"holidays": {dt.date(2022, 12, 26): "Boxing Day"}})
    holidays.state()

    The object itself only identifies what the events belong to. An object with several states has a timeline for
    each: timeline(store) is the first one's, and timeline[PositionState](store) picks another.

    class Deal(Timelined[DealState, PositionState]):
        deal_id: IdField[str]
    """

    timeline = _Timeline()

    @classmethod
    def states(cls) -> tuple[type, ...]:
        """The state types listed in the class definition"""
        for klass in cls.__mro__:
            for base in get_original_bases(klass):
                if get_origin(base) is Timelined:
                    if not all(map(is_typeddict, states := get_args(base))):
                        raise TypeError(
                            f"The states of {cls.__name__} are not TypedDicts"
                        )
                    return states
        raise TypeError(f"{cls.__name__} is not declared with its states")
