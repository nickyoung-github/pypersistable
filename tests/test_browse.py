import datetime as dt

import pytest

from pypersistable import browse
from pypersistable.typed_cache import type_adapter

NOW = dt.datetime(2026, 12, 9, 12, tzinfo=dt.UTC)
VERSION = browse.Version(entry_time=NOW, effective_time=NOW, user="hades", host="styx")
HOLIDAYS = browse.ValueType(
    kind=browse.Kind.MAP,
    keys=browse.ValueType(kind=browse.Kind.DATE),
    items=browse.ValueType(kind=browse.Kind.TEXT),
)
STATE = browse.ValueType(
    kind=browse.Kind.STRUCT, fields=(browse.Column(name="holidays", type=HOLIDAYS),)
)
ROW = {
    "object_id": "Calendar/XLON",
    "version": VERSION,
    "values": {"name": "XLON", "CalendarState": {"holidays": {"2022-12-26": "Boxing"}}},
}


@pytest.mark.parametrize(
    "shape",
    [
        browse.TypeSchema(
            name="Calendar",
            states=("CalendarState",),
            columns=(
                browse.Column(
                    name="name",
                    type=browse.ValueType(kind=browse.Kind.TEXT),
                    identifies=True,
                ),
                browse.Column(
                    name="CalendarState", type=STATE, state=True, queryable=False
                ),
            ),
        ),
        browse.Query(
            filters=(
                browse.Filter(path=("name",), op=browse.Op.ONE_OF, value=["XLON"]),
            ),
            sort=(browse.Sort(path=("name",), descending=True),),
            as_of=browse.AsOf(entry_time=NOW),
        ),
        browse.Page(
            rows=(browse.Row(**ROW),), total=1, as_of=browse.AsOf(entry_time=NOW)
        ),
        browse.StoredObject(**ROW, type_name="Calendar", timelines=("CalendarState",)),
        browse.Change(**ROW, changed=("CalendarState",)),
        browse.Timeline(
            object_id="Calendar/XLON",
            of="CalendarState",
            state=ROW["values"]["CalendarState"],
            cancelled=False,
            events=(
                browse.TimelineEvent(
                    object_id="EventRemoved/1",
                    number=2,
                    kind=browse.EventKind.REMOVED,
                    version=VERSION,
                    paths=(("holidays", "2022-12-25"),),
                ),
            ),
        ),
    ],
    ids=lambda shape: type(shape).__name__,
)
def test_shapes_are_described_and_round_trip_as_json(shape):
    adapter = type_adapter(type(shape))
    # A web service describes its shapes by their JSON schemas, which a viewer's types are generated from
    assert adapter.json_schema()["type"] == "object"
    assert adapter.validate_json(adapter.dump_json(shape)) == shape


def test_a_query_from_a_viewer():
    query = type_adapter(browse.Query).validate_json(
        '{"filters": [{"path": ["terms", "price"], "op": "greater", "value": 98}]}'
    )
    assert query == browse.Query(
        filters=(
            browse.Filter(path=("terms", "price"), op=browse.Op.GREATER, value=98),
        )
    )
    assert (query.limit, query.as_of) == (100, browse.LATEST)
