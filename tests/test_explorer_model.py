import datetime as dt

import pytest

from pypersistable import explorer_model
from pypersistable.typed_cache import type_adapter

NOW = dt.datetime(2026, 12, 9, 12, tzinfo=dt.UTC)
VERSION = explorer_model.Version(
    entry_time=NOW, effective_time=NOW, user="hades", host="styx"
)
HOLIDAYS = explorer_model.ValueType(
    kind=explorer_model.Kind.MAP,
    keys=explorer_model.ValueType(kind=explorer_model.Kind.DATE),
    items=explorer_model.ValueType(kind=explorer_model.Kind.TEXT),
)
STATE = explorer_model.ValueType(
    kind=explorer_model.Kind.STRUCT,
    fields=(explorer_model.Column(name="holidays", type=HOLIDAYS),),
)
ROW = {
    "object_id": "Calendar/XLON",
    "version": VERSION,
    "values": {"name": "XLON", "CalendarState": {"holidays": {"2022-12-26": "Boxing"}}},
}


@pytest.mark.parametrize(
    "shape",
    [
        explorer_model.TypeSchema(
            name="Calendar",
            states=("CalendarState",),
            columns=(
                explorer_model.Column(
                    name="name",
                    type=explorer_model.ValueType(kind=explorer_model.Kind.TEXT),
                    identifies=True,
                ),
                explorer_model.Column(
                    name="CalendarState", type=STATE, state=True, queryable=False
                ),
            ),
        ),
        explorer_model.Query(
            filters=(
                explorer_model.Filter(
                    path=("name",), op=explorer_model.Op.ONE_OF, value=["XLON"]
                ),
            ),
            sort=(explorer_model.Sort(path=("name",), descending=True),),
            as_of=explorer_model.AsOf(entry_time=NOW),
        ),
        explorer_model.Page(
            rows=(explorer_model.Row(**ROW),),
            total=1,
            as_of=explorer_model.AsOf(entry_time=NOW),
        ),
        explorer_model.StoredObject(
            **ROW, type_name="Calendar", timelines=("CalendarState",)
        ),
        explorer_model.Change(**ROW, changed=("CalendarState",)),
        explorer_model.Timeline(
            object_id="Calendar/XLON",
            of="CalendarState",
            state=ROW["values"]["CalendarState"],
            cancelled=False,
            events=(
                explorer_model.TimelineEvent(
                    object_id="EventRemoved/1",
                    number=2,
                    kind=explorer_model.EventKind.REMOVED,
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
    query = type_adapter(explorer_model.Query).validate_json(
        '{"filters": [{"path": ["terms", "price"], "op": "greater", "value": 98}]}'
    )
    assert query == explorer_model.Query(
        filters=(
            explorer_model.Filter(
                path=("terms", "price"), op=explorer_model.Op.GREATER, value=98
            ),
        )
    )
    assert (query.limit, query.as_of) == (100, explorer_model.LATEST)
