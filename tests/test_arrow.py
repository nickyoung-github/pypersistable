import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from ipaddress import IPv4Address
from typing import Annotated, Any, Literal, NamedTuple, TypeVar

import pyarrow as pa
import pytest
from pydantic import BaseModel, NaiveDatetime

from pypersistable import ArrowConverter, UnsupportedTypeError
from pypersistable.arrow import holds_tuples, python_value


@dataclass
class Inner:
    value: Decimal
    tags: list[str]


class Model(BaseModel):
    inner: Inner
    counts: dict[str, int] | None = None


class Point(NamedTuple):  # Stands in for e.g. an attrs class or msgspec Struct
    x: float
    y: float


@dataclass
class Shape:
    centre: Point


def namedtuple_fields(typ: type):
    return (
        typ.__annotations__
        if issubclass(typ, tuple) and hasattr(typ, "_fields")
        else None
    )


def test_schema():
    assert ArrowConverter().arrow_schema(Model) == pa.schema(
        [
            (
                "inner",
                pa.struct(
                    [("value", pa.decimal128(38, 18)), ("tags", pa.list_(pa.string()))]
                ),
            ),
            ("counts", pa.map_(pa.string(), pa.int64(), keys_sorted=True)),
        ]
    )


def test_add_type():
    converter = ArrowConverter()
    converter.add_type(IPv4Address, pa.string(), str)
    assert converter.arrow_type(list[IPv4Address]) == pa.list_(pa.string())

    row_type = pa.struct([("a", converter.arrow_type(list[IPv4Address]))])
    rows = converter.arrow_value([{"a": [IPv4Address("10.0.0.1")]}], pa.list_(row_type))
    assert pa.Table.from_pylist(rows).to_pylist() == [{"a": ["10.0.0.1"]}]


def test_naive_datetime_for_aware_timestamp_raises():
    converter = ArrowConverter()
    aware = dt.datetime(2026, 1, 2, tzinfo=dt.UTC)
    assert converter.arrow_value(aware, converter.arrow_type(dt.datetime)) == aware
    assert converter.arrow_value(
        aware.replace(tzinfo=None), converter.arrow_type(NaiveDatetime)
    )

    with pytest.raises(ValueError, match="use NaiveDatetime"):
        converter.arrow_value(
            aware.replace(tzinfo=None), converter.arrow_type(dt.datetime)
        )


def test_time_zones_checked_once_converted():
    # A registered type converting to a datetime, and a value pyarrow accepts which is not one
    converter = ArrowConverter()
    converter.add_type(
        Point,
        pa.timestamp("us", tz="UTC"),
        lambda p: dt.datetime.fromtimestamp(p.x, dt.UTC),
    )
    timestamp = converter.arrow_type(Point)
    assert converter.arrow_value(Point(0, 0), timestamp) == dt.datetime(
        1970, 1, 1, tzinfo=dt.UTC
    )
    assert converter.arrow_value(0, timestamp) == 0

    converter.add_type(Point, timestamp, lambda p: dt.datetime.fromtimestamp(p.x))
    with pytest.raises(ValueError, match="use NaiveDatetime"):
        converter.arrow_value(Point(0, 0), timestamp)


def test_composite_dict_key_raises():
    # Converted to lists, which are unhashable
    with pytest.raises(UnsupportedTypeError, match="keys must be scalar"):
        ArrowConverter().arrow_type(dict[tuple[str, ...], int])


def test_add_type_overrides_builtin():
    converter = ArrowConverter()
    converter.add_type(int, pa.int32())
    assert converter.arrow_type(int) == pa.int32()
    assert (
        converter.arrow_type(bool) == pa.int32()
    )  # A subclass of int, added more recently


def test_add_struct():
    converter = ArrowConverter()
    with pytest.raises(UnsupportedTypeError):
        converter.arrow_schema(Shape)

    converter.add_struct(namedtuple_fields)
    assert converter.arrow_schema(Shape) == pa.schema(
        [("centre", pa.struct([("x", pa.float64()), ("y", pa.float64())]))]
    )


def test_add_handler():
    class AsText:
        pass

    def as_text(_: ArrowConverter, __: Any, metadata: tuple[Any, ...]):
        return pa.string() if any(isinstance(m, AsText) for m in metadata) else None

    @dataclass
    class Holder:
        value: Annotated[int, AsText()]

    converter = ArrowConverter()
    assert converter.arrow_schema(Holder).field("value").type == pa.int64()

    converter.add_handler(as_text)  # Also invalidates the cached schema
    assert converter.arrow_schema(Holder).field("value").type == pa.string()


@pytest.mark.parametrize(
    "hint",
    # Any is a class: TypeVar is not
    [int | str, Literal["a", 1], tuple[()], dict, Any, Point, TypeVar("T")],
    ids=str,
)
def test_unsupported_types_raise(hint):
    with pytest.raises(UnsupportedTypeError):
        ArrowConverter().arrow_type(hint)


def test_tuple_of_given_items_is_a_struct():
    """A field for each item, named by its position: as dataclass-native has one"""
    converter = ArrowConverter()
    pair = pa.struct([("0", pa.int64()), ("1", pa.string())])
    assert converter.arrow_type(tuple[int, str]) == pair
    assert converter.arrow_type(tuple[int]) == pa.struct([("0", pa.int64())])
    # Not one of any number of items, which is a list
    assert converter.arrow_type(tuple[int, ...]) == pa.list_(pa.int64())

    hint = dict[str, list[tuple[int, str] | None]]
    arrow_type = converter.arrow_type(hint)
    assert holds_tuples(arrow_type) and holds_tuples(pa.struct([("a", pair)]))
    assert not holds_tuples(converter.arrow_type(dict[str, list[int]]))
    value = {"a": [(1, "x"), None]}
    stored = converter.arrow_value(value, arrow_type)
    assert stored == {"a": [{"0": 1, "1": "x"}, None]}
    (read,) = pa.array([stored], arrow_type).to_pylist(maps_as_pydicts="strict")
    assert python_value(read, arrow_type) == value
    # A struct of a class is not a tuple's: nor are its fields which are absent made null
    of_class = pa.struct([("x", pa.int64()), ("pair", pair)])
    assert python_value({"pair": {"0": 1, "1": "x"}}, of_class) == {"pair": (1, "x")}


def test_sets_and_dict_keys_are_in_ascending_order():
    converter = ArrowConverter()
    assert converter.arrow_type(dict[str, int]).keys_sorted
    assert converter.arrow_value(
        {"b": 1, "a": 2}, converter.arrow_type(dict[str, int])
    ) == {"a": 2, "b": 1}
    items = converter.arrow_value({3, 1, 2}, converter.arrow_type(set[int]))
    assert items == [1, 2, 3]
    frozen = converter.arrow_value(
        frozenset({"b", "a"}), converter.arrow_type(frozenset[str])
    )
    assert frozen == ["a", "b"]
    # A list is in its own order
    assert converter.arrow_value([3, 1], converter.arrow_type(list[int])) == [3, 1]


def test_arrow_schema_of_non_struct_raises():
    with pytest.raises(UnsupportedTypeError, match="Not a struct-like type"):
        ArrowConverter().arrow_schema(int)
