# pypersistable: low effort persistence of python objects

`pypersistable` provides a mechanism for easily persisting python objects with as little boilerplate as possible. It is primarily aimed at object models defined using the standard library `dataclass`.

Any type that `pydantic.TypeAdapter` can handle (dataclasses, pydantic models etc.) can be made persistable.
Objects are persisted as JSON or Parquet (with some caveats, see [Parquet](#parquet)). It could likely be extended
to handle `attrs`, [msgspec](https://pypi.org/project/msgspec) etc quite easily.

## Contents

- [Defining persistable objects](#defining-persistable-objects)
  - [`TypeRegistry`](#typeregistry)
  - [`Persistable`](#persistable)
  - [`Reference`](#reference)
  - [`DiscriminatedUnion`](#discriminatedunion)
- [Storing persistable objects](#storing-persistable-objects)
  - [Writing](#writing)
  - [Reading](#reading)
  - [Querying](#querying)
  - [Deleting](#deleting)
  - [Bitemporality](#bitemporality)
  - [`UnionStore`](#unionstore)
  - [Timelined objects](#timelined-objects)
  - [Schema evolution](#schema-evolution)
  - [JSON](#json)
  - [Parquet](#parquet)
  - [SQL](#sql)
  - [Delta](#delta)
- [Viewing persistable objects](#viewing-persistable-objects)
  - [Trying it](#trying-it)
  - [The service](#the-service)
  - [The app](#the-app)
  - [A viewer of your own](#a-viewer-of-your-own)

## Defining persistable objects

### `TypeRegistry`
Persistable types must be registered with `TypeRegistry`, a singleton:

```python
from pathlib import Path
from pypersistable import TypeRegistry

TypeRegistry().register("Dog", Dog, root=Path("Animals"))
```

`register` also accepts an `importlib.metadata.EntryPoint`, which is only loaded when the type is needed.
Registering a name again raises a `RegistrationError`, unless `replace=True`, e.g. for a class redefined in a notebook.
While we could have avoided a registry, the alternative is persisting implementation-specific info,
such as the module and class names, making code refactoring very difficult.
The optional `root` groups types, e.g., you might specify a root of `Animals` for classes `Dog`, `Cat`, `Bunyip` etc.
See [DiscriminatedUnion](#discriminatedunion) for another use of root.

### `Persistable`
`Persistable` is the abstract base class for persistable objects. It provides an `object_id`, a `PersistableId`,
which is the type's registered name and a hash of the object's id fields, e.g. `Dog/3f2a...`.
Where an object's id fields contain other `Persistable` instances, only their `object_id` contribute to the parent id.

There are two species of `Persistable`:

- `Unique` - As the name suggests, this is the base for types where all fields form the id. E.g.,
```python
@dataclass
class Address(Unique):
    street_number: str  # Could be 221B, for example
    street_name: str
    town: str
    postcode: str
    country: Country
```
- `Identifiable` - A base class for objects where a subset of fields form their id. Such fields
are declared using `IdField`. E.g.,
```python
@dataclass
class Customer(Identifiable):
    name: IdField[str]
    address: Address
```

Either can equally be a pydantic `BaseModel`. `InitVar` is not allowed in id fields (or anywhere in a `Unique`),
as they are not persisted: a `TypeError` is raised when the class is defined.

### `Reference`
In classes which have user-defined types as attributes, do we want those nested objects to be persisted
by value in the parent object's payload or saved separately, with the parent persisting a reference?
The answer is very much, "it depends". If you definitely want the nested payload to be embedded, that is
easy: simply declare your type like `Customer` above. However, you could instead write it as:

```python
@dataclass
class Customer(Identifiable):
    name: IdField[str]
    address: Reference[Address]
```

This means that if we had multiple customers (e.g. family members) living at the same address,
when persisting those customers, the `Address` would be persisted once and shared, with its `object_id`
saved in the `Customer` payload.

A `Reference` may be a union of `Persistable` types, e.g. `Reference[Dog | Cat]`, as the `object_id` identifies
the type. `Reference` may also be optional or nested in containers, e.g. `tuple[Reference[Address], ...]`.
A type may reference itself, e.g. `next: "Reference[Node] | None"`, but objects may not form a reference cycle:
writing one raises a `ValueError`, as it could not be read back.

A `Reference` is a `Shared`, of [pydantic-addons](https://github.com/nickyoung-github/pydantic-addons): which says
that an object is not a copy of what holds it. A field which is `Shared` but not a `Reference` is not supported, as
each object holding it would persist a copy of it: persisting one raises an `UnsupportedTypeError`. Use a `Reference`,
of a class which is `Unique` if its objects have no ids of their own.

Reading always resolves persisted references, loading them in one read per level of nesting. Each object's record
holds the ids of the objects it references, so they are loaded before it is validated: its `__post_init__` (or
`model_post_init`) sees the referenced objects, as when it was first made.

### `DiscriminatedUnion`
>`DiscriminatedUnion` works on all types, they do not need to be Persistable

Polymorphism in persisted classes tends to work quite badly and should be avoided. Persistable objects
often also get used in contexts where we need to know a schema, such as web services.
`fastapi` based services, using pydantic models is a good example.

A better approach is to declare the valid types using a python `Union`. pydantic can try and infer the
actual type on deserialisation but it can be preferable to indicate that explicitly. I got tired of trying to use
half-baked implementations from Stack Overflow so I wrote `DiscriminatedUnion`, which does this by:
- Adding a type specifier to the JSON schema
- Wrapping the serialisation payload with that type specifier, as `{"t": specifier, "v": payload}` (the type's module
  and qualified name - no need for the type registry as the union tells us the type)
- Reading the type specifier from the deserialisation payload and selecting the appropriate type

It now lives in [pydantic-addons](https://github.com/nickyoung-github/pydantic-addons), which has no dependencies and
which `pypersistable` re-exports it from, so that other projects serialise it the same way.

```python
@dataclass
class Kennel(Identifiable):
    name: IdField[str]
    pet: DiscriminatedUnion[Dog, Cat]
```

`DiscriminatedUnion` can be combined with `__subclasses__` to implement a rather hacky polymorphism, with two
major caveats:
1. Static type checkers like pyright do not like it as the type is determined at runtime
2. You need to ensure that all subclasses of your base have been imported

For `Persistable` types `TypeRegistry.types_for_root` can help with 2., e.g.:

```python
Animals = DiscriminatedUnion[TypeRegistry().types_for_root(Path("Animals"))]
```

## Storing persistable objects

`PersistableStore` is the interface of an object store, such as a database. `PersistableStoreBase` implements it
over records, which its subclasses store and query. Each record holds the object's `_object_id`, its
`_effective_time` and `_entry_time`, the `_host` and `_user` which wrote it, whether it is `_active` (not deleted),
its `_references` (the ids of the objects it references) and the object itself, as `_data`. The fields are prefixed
with `_` so that a store may hold them alongside the object's own fields.

Three stores are provided: `FSStore`, below, `DeltaStore`, an `FSStore` of Delta tables (see [Delta](#delta)), and
`SQLStore`, in a SQL database (see [SQL](#sql)).

`FSStore` writes objects into directories, formed
from the store's root, the `TypeRegistry` root and registered name.
Each write creates a new file per type, named by the timestamp of the write, which corresponds to the persisted
records' `_entry_time`, and a unique suffix, as concurrent writers may share a timestamp. Files are written in an order
in which objects follow those they reference (with more than one file per type if types reference each other), so a
write in progress, or one failing part way, leaves no reference to an object not written.

Reading uses `duckdb` to read the stored Parquet/JSON files. Currently only querying by an object's id
is supported, but this approach also allows for querying by attributes of the object in future.

A nightly job to compact the timestamped files into a single file will improve read performance: `store.compact()`
does so, of each type.

- Every version is kept, so what is read as of an earlier time is as it was
- Of Parquet, the files of each schema a type has been written with are merged into one of their own, so that a
  field added since still reads as its default
- A file of 256 MB or more is left as it is, so that all of a type's are not written again each time
- The files merged are then deleted. A read which had listed one of them is made again, of the file they were
  merged into
- It is for when nothing is being written: a file being written is not whole, so cannot be read, and what is written
  as files are being merged is not merged until next time

`FSStore` uses [fsspec](https://pypi.org/project/fsspec/), which supports a wide range of file systems.

On S3 (install `pypersistable[s3]`, for [s3fs](https://pypi.org/project/s3fs/)), files are written through fsspec and
read by duckdb itself, which is several times faster than reading them through fsspec: with the credentials and
region which are in the environment, e.g. those of `AWS_PROFILE`, as s3fs has. duckdb installs its extensions for S3
when first used: if it cannot, or the store is of another endpoint, files are read through fsspec, as they are of
any other file system. Where it cannot download them then, they may be installed before, e.g. as an image is
built: `duckdb.install_extension("httpfs")` and `duckdb.install_extension("aws")`.

### Writing

```python
from pypersistable import FSStore, RecordFormat

# Parquet is the default
store = FSStore("file:///users/hades/ObjectStore", record_format=RecordFormat.Parquet)
best_boy = Dog(name="Cerberus")
best_boy.write(store)
```

Will result in:

```
/users/hades/ObjectStore                               # FSStore root
    /Animals                                           # TypeRegistry root
        /Dog                                           # TypeRegistry registered_name
            /2026-11-08T13~01~55.249821+00~00-3f9c1a2b.parquet  # Entry time (: is not valid on all file systems) and a unique suffix
```

If you save an object which contains references, multiple objects may be written:

```python
blofeld = Customer(
    name="Blofeld, Ernst S.",
    address=Address(
        street_number="1",
        street_name="The Hollowed Out Volcano",
        town="",
        postcode="HV1 1ZZ",
        country=Country.Krakatoa,
    ),
)
blofeld.write(store)
```

This would create:

```
/users/hades/ObjectStore                           # FSStore root
    /Customer                                      # TypeRegistry registered_name
        /2026-11-08T13~01~55.249821+00~00-3f9c1a2b.parquet  # File name
    /Address                                       # TypeRegistry registered_name
        /2026-11-08T13~01~55.249821+00~00-3f9c1a2b.parquet  # File name
```

#### Overwriting
Each object read or written records the entry time of its persisted version, as `object_entry_time`
(`None` for an object constructed anew, or by `dataclasses.replace`). `write` checks the objects written, and those
they reference, against their persisted versions:

- Unchanged objects are not written again, unless persisted with a later effective time (e.g. when referenced by an
  object written with an earlier one), which reads as of the write's effective time would not find
- An object which is out of date, i.e. persisted since its version (e.g. by someone else), raises a
  `WriteConflictError`
- If the store requires it (`require_load_of_existing=True`), an object which is persisted but was not read or written,
  e.g. one constructed from its id fields, raises a `WriteConflictError`, rather than overwriting the persisted version

```python
store = FSStore("s3://prod/ObjectStore", require_load_of_existing=True)
```

`write(..., force_overwrite=True)` asks the store to write such objects anyway. How a store treats this is up to it:
`FSStore` warns and writes them.

### Reading
Read an object by its type and id fields with `Persistable.read`:

```python
best_boy = Dog.read(store, name="Cerberus")
address = Address.read(store, street_number="1", ...)  # A Unique's id fields are all its fields
```

`UnknownObjectError` (a `KeyError`) is raised if there is no such object.
Unknown or missing id fields raise a pydantic `ValidationError`.

To read several objects, possibly of different types, in one go, pass `is_async=True` to get coroutines and await them
together. Reads from the same store (as of the same times) are batched into one `PersistableStore.read`:

```python
best_boy, blofeld = store.read_all(
    Dog.read(store, name="Cerberus", is_async=True),
    Customer.read(store, name="Blofeld, Ernst S.", is_async=True),
)
```

`read_all` runs them with `asyncio.run`, or on the `loop` you supply. Within your own async code, use e.g.
`asyncio.gather`.

`PersistableStore.read` reads by `PersistableId`, returning a dict of the objects found:

```python
loaded = store.read([best_boy.object_id, blofeld.object_id])
```

### Querying
`PersistableStore.exec` reads the objects of a type meeting conditions on their fields, given with `select` (in
`pypersistable.query`: install `pypersistable[sql]`). A class's attribute `c` is a stand-in for it, whose attributes
are the query columns of its fields. They are SQLAlchemy's, so conditions are written, and combined, with its
operators:

```python
from pypersistable.query import col, columns, select

store.exec(select(Address).where(Address.c.postcode == "HV1 1ZZ", Address.c.town == ""))
store.exec(select(Customer).where(col(Customer.c.name).startswith("Blofeld")))
# By the fields of the objects which fields hold, embedded or by Reference, to any depth
store.exec(select(Customer).where(Customer.c.address.country == Country.Krakatoa))
# By a referenced object itself, or its id
store.exec(select(Customer).where(Customer.c.address == lair))
# Or by a function, which is given the stand-in
store.exec(select(Customer).where(lambda c: c.address.country == Country.Krakatoa))
```

[examples/example-query.py](examples/example-query.py) runs queries of each kind, in a store of each.

The class's fields are as they were: `Customer.name` is not a column, but the field's default, if it has one.
`columns(Customer)` gives the stand-in too: as is needed for a class with a field named `c` which has a default,
whose attribute `c` is that, and for a stand-in for several classes.

An object is found if its latest version meets the conditions, as do the latest versions of the objects it
references, as of the `effective_time` and `entry_time` passed to `exec`, as for reads. Deleted objects are not
found, though deleted objects referenced are followed, as reads resolve them. The objects found are in no order.

A value compared with a field is to be of the field's type, or what pydantic makes one of, as `"2026-01-02"` is a
date: else a `TypeError` is raised. It need not meet what constrains the field, such as `Field(ge=0)`.

A field may hold an object of any of several classes: a `DiscriminatedUnion`, or a `Reference` to a union. It has
the fields of them all, and one which only some of them have is null of the others. A field of the same name is
to be of the same type in each. Objects of several classes are selected likewise, each meeting the conditions:

```python
# pet: DiscriminatedUnion[Dog, Cat]
store.exec(select(Kennel).where(Kennel.c.pet.name == "Rex"))
store.exec(select(Dog, Cat).where(lambda animal: animal.name == "Rex"))
animal = columns(Dog, Cat)
store.exec(select(Dog, Cat).where(animal.name == "Rex"))
```

To type checkers, the stand-in is the class, and its field is of its type, not a column: they check field names,
also of the objects held, but take a condition to be a `bool` and know none of a column's methods. `col` casts a
field or condition to a column, e.g. `col(Customer.c.name).in_(names)` or `~col(Address.c.town == "")`. They also reject
the fields of an object which may be `None`, e.g. of `Reference[Customer] | None`, and a field which not every
class of a union has: `typing.cast` it, or disable the check (pyright's `reportOptionalMemberAccess` and
`reportAttributeAccessIssue`).

Queries are supported by `SQLStore` and, for Parquet, `FSStore`, which build the same query: SQLAlchemy generates
the SQL. Note:
- A field added since an object was written is null in it, not its default as read
- Only objects of the type itself are found, or followed by reference: not those of its subclasses. Name each
  class which may be held, in a union
- Fields holding collections have no fields to query by, nor do the members of a `DiscriminatedUnion` which are not
  classes
- In `SQLStore`, embedded objects are JSON: of their fields, only strings (and string enums), integers, floats and
  booleans can be compared. In SQLite, a collection is compared as the text of its JSON: so a `dict` is equal only
  to one with its keys in the same order

### Deleting
`Persistable.del_` (or `PersistableStore.delete`) marks objects deleted, as of an optional `effective_time`, by writing
a new version of their persisted data with `_active=False`. Reads no longer find them, but their data is kept: reads
as of earlier times still do, and references to them still resolve. Writing a deleted object again restores it,
as does writing an object which references it.

```python
best_boy.del_(store)
Dog.read(store, name="Cerberus")  # Raises UnknownObjectError
best_boy.write(store)  # Restored
# Reads it, then deletes it: raises UnknownObjectError if not found
Dog.delete(store, name="Cerberus")
```

Deleting is checked for conflicts as writing is, and objects not persisted, or already deleted, are ignored.

### Bitemporality
Each record has an `_effective_time`, when it takes effect, and an `_entry_time`, when it was written. Pass
`effective_time` to `write` (it defaults to the entry time), and `effective_time` and/or `entry_time` to the read
methods to read the latest version as of those times:

```python
# As we knew it on 1 January
Dog.read(store, name="Cerberus", entry_time=dt.datetime(2026, 1, 1, tzinfo=dt.UTC))
```

Each object read or written records both times of its persisted version, as `object_effective_time` and
`object_entry_time`.

An object read as of an earlier `entry_time` is out of date if it has since been rewritten, so writing it back
raises a `WriteConflictError` (see [Overwriting](#overwriting)).

An object can also specify an `effective_time` while being written. This allows you to update an object as of a given
time but still allow you to see what would have been observed at the original time of writing, for example, if you
wish to back-date a change to an order.

### `UnionStore`
A `UnionStore` reads several stores as if they were one, e.g. our own store in front of a shared one that we cannot
change:

```python
union = UnionStore(local, central)
```

Writes and deletes go to the first store only (the front). When several stores hold the same object, reads and
queries return the copy nearest the front. Note:
- Deleting an object from the front makes the copy in a store behind visible again
- A query finds an object if any store's copy matches, but returns the copy nearest the front, which may not match
- The objects an object references are read from the same store as it, not from elsewhere in the union

### Timelined objects
A `Timelined` object does not store its state. It stores a history of events, and its state is worked out by
applying them in order. A calendar's holidays or a deal's terms are examples.

Declare the state as a `TypedDict` with `total=False`, so that a change to part of the state can be written as the
same type. A `Timelined` is an `Identifiable`, so give it id fields:

```python
from pypersistable.events import Timelined


class CalendarState(TypedDict, total=False):
    holidays: dict[dt.date, str]


@dataclass(frozen=True)
class Calendar(Timelined[CalendarState]):
    name: IdField[str]


xlon, funeral, boxing = (
    Calendar(name="XLON"),
    dt.date(2022, 9, 19),
    dt.date(2022, 12, 26),
)
theirs = xlon.timeline(central)
theirs.create({"holidays": {boxing: "Boxing Day"}})

# We expect a holiday that the central store does not have yet, so we add it to our own store
ours = xlon.timeline(UnionStore(local, central))
expected = ours.amend({"holidays": {funeral: "State funeral"}})
ours.state()  # {"holidays": {boxing: "Boxing Day", funeral: "State funeral"}}
theirs.state()  # {"holidays": {boxing: "Boxing Day"}}: the central store knows nothing of ours

# The central store then adds the holiday itself. Ours still wins, until we delete it
theirs.amend({"holidays": {funeral: "Bank Holiday for the State Funeral"}})
ours.delete(expected)
ours.state()["holidays"][funeral]  # "Bank Holiday for the State Funeral"
```

`timeline(store)` gives the object's timeline in that store. Events are only ever added, with these methods:
- `create` sets the whole state, and writes the object itself if the store does not have it. Creating a timeline
  that already exists is an error unless you pass `restate=True`, which replaces the whole state
- `amend` changes part of the state. Nested dictionaries are merged; pass `overlay=False` to replace each key given
  instead
- `remove` removes values, each given as the keys leading to it, e.g. `("holidays", funeral)`
- `delete` undoes an earlier event, as if it had never been written. Use it when a change was a mistake, rather
  than amending back, so that the history shows what really happened. A deletion can itself be deleted
- `cancel` marks the timeline as cancelled. Its state is unchanged, and the only change then allowed is deleting
  the cancellation

Each method checks that the change is allowed (raising a `ValueError` if not), writes one event and returns it.
To read a timeline:
- `state()` is the current state
- `events()` is every event, and `active()` those that count towards the state, in the order they are applied
- `cancelled()` says whether it has been cancelled

Each takes an `effective_time` and an `entry_time` to read the timeline as of the past. They mean the same as when
reading any object from a store (see [Bitemporality](#bitemporality)):

```python
ours.state(effective_time=friday)  # Without the events that take effect after Friday
ours.state(entry_time=monday)  # As we knew it on Monday
```

The methods that add an event take an `effective_time` too, which defaults to the time the event is written. It only
decides which reads find the event. Events are always applied in the order they were written, so a backdated event
does not jump ahead of the events written before it. An event's two times are its `object_effective_time` and
`object_entry_time`.

An object can have several kinds of state, each with its own timeline. `timeline(store)` is the first one's, and
`timeline[PositionState](store)` picks another:

```python
@dataclass(frozen=True)
class Deal(Timelined[DealState, PositionState, FeedState]):
    deal_id: IdField[str]


deal.timeline[PositionState](
    store
).state()  # A PositionState, and type checkers know it
```

#### In a `UnionStore`
New events are written to the front store, and the events of every store are read. Each store's events are applied
after those of the stores behind it, so our changes win over theirs, even over changes they make later.

Pass `provisional=True` to an action for the opposite: the event is ignored once a store behind gets an event that
we had not seen and that changes any of the same values.

#### How events are stored
Events are ordinary persisted objects, one class per action: `Created`, `Amended`, `Removed`, `Deleted` and
`Cancelled`. Each refers to:
- A `Timeline`, which says which state of which object it belongs to
- For `Created` and `Amended`, an object holding the state. `State[CalendarState]` is its class, and the
  `TypedDict` is its `value`

So both can be queried:

```python
from pypersistable.events import Amended, Created, State

named = store.exec(
    select(State[CalendarState]).where(lambda s: s.value.name == "London")
)
store.exec(select(Created, Amended).where(lambda e: col(e.state).in_(named)))
```

[examples/example-calendar-events.py](examples/example-calendar-events.py) shows a calendar with local overrides,
and [examples/example-deal-events.py](examples/example-deal-events.py) a deal with terms, positions and feeds.

Note:
- Timelines need a store that supports queries (see [Querying](#querying))
- Two writers cannot add events to a timeline at the same moment: the second gets a `WriteConflictError` (see
  [Overwriting](#overwriting)). `SQLStore` and `DeltaStore` guarantee this. `FSStore` only catches it if the first
  write has finished before the second is checked
- Setting a key to `None` is the same as leaving it out
- A key that the `TypedDict` does not declare is rejected
- Type checkers treat every key of a `total=False` state as possibly missing, so read them with `get`
- States are stored under the name of their `TypedDict` (and events as `EventCreated` etc.), so renaming a state
  class loses track of its events
- `state()` raises if the events do not add up to a valid state, e.g. a state with a required key and no events

### Schema evolution
Fields may be added to a type, with defaults, which apply when reading objects written before they were added.
Changing a field's type is not supported, nor is removing (or renaming) a field: writing a type which lacks a field
its persisted objects hold raises an `IncompatibleSchemaError`, unless none of the type are persisted.

A type of a schema written before, e.g. in a process yet to be upgraded, is an earlier version of the type, not one
with fields removed. It reads objects written by a later version without the fields it lacks (for Parquet, with a
warning; a type which forbids extra fields, pydantic's `extra="forbid"`, raises its `ValidationError` otherwise). It
may write, but not over a version holding fields it lacks, which would be lost: that raises an
`IncompatibleSchemaError` too.

`FSStore` checks this on its first write of a type, unless the type's JSON schema is the latest recorded for it
(in a `.jsonschema` file, named like the data files, in the type's directory) or one recorded earlier. It reads, with
the type, the latest object written under each recorded schema (and any written before the first), and for Parquet
compares the type's schema with that of each persisted file. It raises an `IncompatibleSchemaError` if any is
incompatible, else records the new schema.

As it reads one object per schema, it may miss incompatibilities in fields which happen to be empty (e.g. `None`) in
that object: for JSON, which has no schema to compare, also a removed field. Validation of JSON is lax, so some type
changes, e.g. from `int` to `float`, are compatible.

Whether a version written over holds fields its type lacks is known, for Parquet, from its file, on every write. For
JSON, as for `SQLStore`, only a type found to be an earlier version on a store's first write of it is checked: so
not by a store which first wrote it before the later version did.

Reading objects with a type whose field types have changed, before any write has checked it, raises too: for
Parquet an `IncompatibleSchemaError`, naming the changed fields of the file, and for JSON pydantic's
`ValidationError`.

### JSON
Records are written as a JSON array. `bytes` are base64-encoded. JSON has no NaN or infinities, so writing a `float`
holding one raises a `ValueError`, as does a `dict` with composite keys, e.g. tuples, which JSON keys cannot represent.

### Parquet
>`ArrowConverter` (in `pypersistable.arrow`) can be used standalone: it does not depend on `Persistable` behaviour
>and can be extended with user-defined custom behaviour. `persistable_arrow_converter()` returns one extended to handle
>`Reference` and `DiscriminatedUnion` (see [Custom types](#custom-types))

The Parquet schema is generated from the type hints, with:

- Plain `datetime`s stored as UTC timestamps, keeping their instant: writing a naive value raises a `ValueError`.
  Use pydantic's `NaiveDatetime` for a timestamp without a time zone (or `AwareDatetime` to validate as aware)
- `time`s as `time64`, which has no time zone: writing a time zone aware value raises a `ValueError`
- `Decimal`s as `decimal128`, with the precision and scale from pydantic's `max_digits`/`decimal_places`
  if given, else (38, 18). `max_digits` without `decimal_places` raises `UnsupportedTypeError`, as of no fixed scale
- `Enum` and `Literal` stored as their values, which must be of one type
- `list`, `set`, `frozenset` and `tuple[T, ...]` as lists, whose items must be of one type: those of a set in
  ascending order
- A `tuple` of given items, e.g. `tuple[int, str]`, as a struct of a field for each, named by its position: so they
  may differ in type
- `dict`, and pydantic-addons' `frozendict`, as maps, in ascending order of key, whose keys must be scalar:
  composite ones, e.g. tuples, raise `UnsupportedTypeError`
- A `TypedDict` as a struct with a field for each key, like a dataclass. A key that is left out is stored as
  null, so it is read back as `None`
- `UUID` as strings
- `Reference` as the referenced object's `object_id`
- `DiscriminatedUnion` as a struct of a nullable field per member, named by its type specifier

Parquet has no union type: other than `T | None`, unions must be a `Reference` (of `Persistable`) or a
`DiscriminatedUnion`. Unsupported types raise `UnsupportedTypeError`.

These are the Arrow types of [dataclass-native](https://github.com/nickyoung-github/dataclass-native), where it has
the type too, but for an `Enum` (which it stores by name), a `UUID` (as 16 bytes) and a `Decimal` (of 18 digits).

#### Custom types
- `add_type(typ, arrow_type, to_arrow=None)`: store `typ` (and its subclasses) as `arrow_type`, with `to_arrow`
  converting values pyarrow does not accept
- `add_struct(fields)`: `fields(typ)` returns the `{name: type hint}` of the struct-like types it handles, else `None`
  (e.g. for attrs classes or msgspec Structs)
- `add_handler(handler)`: `handler(converter, hint, metadata)` returns the Arrow type for the type hints (and their
  `Annotated` metadata) it handles, else `None`

Those added most recently take precedence. `persistable_arrow_converter()` returns one with the handling for
`Reference` and `DiscriminatedUnion`, to extend and pass to `FSStore`:

```python
from ipaddress import IPv4Address

import pyarrow as pa
from pypersistable import FSStore, persistable_arrow_converter

converter = persistable_arrow_converter()
converter.add_type(IPv4Address, pa.string(), str)
store = FSStore("file:///users/hades/ObjectStore", arrow_converter=converter)
```

Note this covers the Parquet schema only: pydantic must also be able to validate and serialise the type.

#### Classes which hold their own objects in Arrow
A class may hold its own objects as Arrow tables, and make them of those: by having the methods of
[pydantic-addons](https://github.com/nickyoung-github/pydantic-addons)' `HeldInArrow`, as the `@native` classes of
[dataclass-native](https://github.com/nickyoung-github/dataclass-native) do (`pypersistable[native]` installs it).
`FSStore`, of Parquet, and `DeltaStore` then ask the class for the data of its records, and for its objects, in
place of pydantic: converting between how it holds each column and how that is stored, which is as above.

- Nothing is to be set: a class which has the methods is stored by them, and any other by pydantic. What is stored
  is the same, so either reads what the other wrote, and queries are as of any class
- Its objects are not validated by pydantic when read
- A class is stored by pydantic, as any other, if it holds a `Reference` to any of several classes, or one within
  an embedded class or other than alone, optional, or in a `tuple[T, ...]` or the values of a `Mapping` or a
  `frozendict`: or if a column is held in a way which is not understood
- The JSON format and `SQLStore` store every class by pydantic

### SQL
`SQLStore` (in `pypersistable.sql_store`: install `pypersistable[sql]`) stores objects in a SQL database, using
SQLAlchemy, and Alembic to add columns. It is tested with SQLite and PostgreSQL.

```python
from pypersistable.sql_store import SQLStore
from sqlalchemy import create_engine

# Optionally, in a database schema of its own
store = SQLStore(
    create_engine("postgresql+psycopg://hades@localhost/underworld"), schema="objects"
)
```

- Each type has a table, named by its registered name (shortened, with a hash, if too long for the database),
  created on its first write. Its columns are the record fields (its primary key `_object_id` and `_entry_time`), a
  column per field of the type, and `_nulls`, the fields which are `None`
- Column types are from the fields' Arrow types, as for Parquet (also taking an `arrow_converter`), with nested
  values (structs, collections and `DiscriminatedUnion`) as JSON (JSONB in PostgreSQL). Fields of types with no
  Arrow type, e.g. unions other than `T | None`, are JSON too: giving one an
  Arrow type later (e.g. with `add_type`) changes its column's type, which is incompatible
- Records are read as JSON, so, as for JSON, writing a `float` holding NaN or an infinity, or a `dict` with composite
  keys, raises a `ValueError`
- Writes are atomic: each is one transaction. A `_latest_versions` table holds each object's latest version, set by
  compare-and-set, so that a write conflicting with a concurrent one raises `WriteConflictError` and writes nothing.
  So does one begun before a concurrent write of its objects, even if forcing an overwrite, as its entry time is
  earlier. Entry times are from writers' clocks, so keep them synchronised

On its first write of a type, unless the type's JSON schema is the latest recorded for it (in a `_schemas` table) or
one recorded earlier, it compares the column types with the table's, raising an `IncompatibleSchemaError` if any
has changed, or if the table has a column for a field the type lacks, reads its latest object with the type, adds
columns for added fields and records the schema. Rows written before a field was added hold NULL, which, other than
for the fields in `_nulls`, reads as the field's default. Changes within JSON columns are checked only by reading the
latest object.

### Delta
`DeltaStore` (in `pypersistable.delta_store`: install `pypersistable[delta]`) is an `FSStore` of Parquet whose files are
those of [Delta Lake](https://delta.io) tables, written with [delta-rs](https://delta-io.github.io/delta-rs/). It is
tested on a local file system and on S3.

```python
from pypersistable.delta_store import DeltaStore

store = DeltaStore("file:///users/hades/ObjectStore")
store.compact()  # e.g. nightly
```

- Each type has a table for each schema it has been written with, in the type's directory, named by a hash of the
  schema, which is recorded beside it in an `.arrowschema` file. So a type whose schema has changed is written to a new
  table, and objects written before a field was added, being of a table without it, read as its default, however
  their files have since been merged. Schema changes are checked as `FSStore` checks them
- `compact()` merges the files of each table into one, which is faster to read. `vacuum()` deletes those merged, once
  older than `retention_hours`: by default Delta's, a week, as they may still be being read
- Delta has no type for a `time` or a `timedelta`, which are stored as their microseconds: querying by one raises an
  `UnsupportedTypeError`
- A write is a commit to the table of each type written, in the order in which `FSStore` writes files: atomic for each
  type, not for several. Before each commit, the latest versions of its objects are checked, across the type's tables,
  and the commit is refused, and they are checked again, if its table has changed since. So a write conflicting with a
  concurrent one raises `WriteConflictError`, as does one begun before a concurrent write of its objects, even if
  forcing an overwrite, as its entry time is earlier. Entry times are from writers' clocks, so keep them synchronised
- Not detected: concurrent writes of an object by writers whose versions of its type differ, as each commits to its
  own schema's table. The later entry time is then the latest version
- `storage_options` are passed to delta-rs, e.g. the credentials of an object store: it does not use fsspec, so each
  needs them. On S3, delta-rs takes those of the environment too, but not the region of a profile: set `AWS_REGION`
- On S3, concurrent writers need nothing else set up, e.g. a table of locks: delta-rs 1.7 commits only if no other
  writer has since it read the table, which was tested with six processes
- Tables are read as they are written here: their files are taken from the Delta log and read as `FSStore` reads its
  own. One changed by another writer to use features of Delta which change how files are read, e.g. deletion vectors
  or column mapping, would not be read correctly
- A table may be registered with another engine, and written to by it, if it uses no such feature: tested with
  Databricks, as an external table of Unity Catalog, whose `OPTIMIZE`, `DELETE` and `UPDATE` left tables which
  are read and written to here as before. It writes times without their zone, which are read as of UTC

## Viewing persistable objects

A store can be browsed in a web browser. The viewer shows a table for each type, with each object as it currently
is, the history of an object's versions, and the events of a `Timelined` object. Double-click a reference to go to
the object it refers to.

It has two parts. The service is part of `pypersistable`, and answers what a viewer asks of a store. The app runs in
the web browser, and asks it.

### Trying it
[examples/example-viewer.py](examples/example-viewer.py) makes a store of sample objects, starts the service and
opens the viewer on it. From the repository's root:

```
uv run --extra test python examples/example-viewer.py
```

It builds the app first if need be, which needs npm.

### The service
Install `pypersistable[viewer]` and run the service from a script that has imported your classes:

```python
from pypersistable.browse_service import serve

serve(store)  # At http://127.0.0.1:8000, until interrupted
```

By default it can only be reached from the computer it runs on: `serve` takes a `host` and a `port`. It describes
its requests at `/docs`.

Note:
- The service reads through the store, so it needs the classes of the objects to be registered
- Every registered type is listed, whether or not the store has objects of it
- Each page of a table is made by reading every object of the type, so it suits thousands of objects, not millions
- It only reads. Deleted objects are not listed, though their history can be seen

### The app
The app itself is in [viewer](viewer) (see its README to build and run it). It is not in the package installed from
PyPI, so it is built from this repository. In `viewer`, `npm install` then `npm run build` writes it to `viewer/dist`,
which the service serves from its own address:

```python
from pathlib import Path

serve(store, viewer=Path("viewer/dist"))
```

### A viewer of your own
`Browser` (in `pypersistable.browse`) is everything a viewer may ask of a store, and the shapes of the answers,
which are plain data in JSON form. It never needs the classes of the objects. `StoreBrowser` (in
`pypersistable.store_browser`) answers from a store. A viewer written in Python calls it directly:

```python
from pypersistable.store_browser import StoreBrowser

browser = StoreBrowser(store)
page = browser.objects("Dog")
```

Any other viewer asks the service, which has a request for each method:

| `Browser` method | Request |
|---|---|
| `types()` | `GET /api/types` |
| `schema(type_name)` | `GET /api/types/{type_name}` |
| `objects(type_name, query)` | `POST /api/types/{type_name}/objects`, with the query as its body |
| `read(object_id, as_of)` | `GET /api/object?id={object_id}` |
| `history(object_id)` | `GET /api/object/history?id={object_id}` |
| `timeline(object_id, of, as_of)` | `GET /api/object/timeline?id={object_id}&of={of}` |

An object id is a parameter, not part of the path, because it contains a `/`. The times of an `as_of` are the
parameters `effective_time` and `entry_time`.
