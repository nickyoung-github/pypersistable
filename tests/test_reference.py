from typing import get_args

import pytest
from models import Counterparty, TradingBook
from pydantic import TypeAdapter, ValidationError
from pydantic_addons import SHARED

from pypersistable import Reference
from pypersistable.persistable_id import PersistableId
from pypersistable.reference import RESOLVER, ReferenceResolver


def test_resolved_reference_validated():
    book, counterparty = TradingBook(name="B"), Counterparty(name="Acme")
    resolver = ReferenceResolver()
    resolver.resolved = {book.object_id: book, counterparty.object_id: counterparty}
    adapter = TypeAdapter(Reference[Counterparty])

    def validate(obj):
        return adapter.validate_python(str(obj.object_id), context={RESOLVER: resolver})

    assert validate(counterparty) is counterparty
    # A reference to an object of another type
    with pytest.raises(ValidationError):
        validate(book)


def test_reference_not_loaded_raises():
    # As the store loads what a record references before validating it
    adapter = TypeAdapter(Reference[Counterparty])
    object_id = str(Counterparty(name="Acme").object_id)
    with pytest.raises(ValidationError, match="was not loaded"):
        adapter.validate_python(object_id, context={RESOLVER: ReferenceResolver()})
    # Nor is one resolved with no resolver
    with pytest.raises(ValidationError, match="needs a context"):
        adapter.validate_python(object_id)


def test_reference_is_by_value_outside_a_store():
    adapter = TypeAdapter(Reference[Counterparty])
    acme = Counterparty(name="Acme", location="NW3")
    assert adapter.validate_python(adapter.dump_python(acme)) == acme
    assert adapter.validate_json(adapter.dump_json(acme)) == acme


def test_reference_is_shared():
    # So that what else reads annotations, as dataclass-native does, holds the object given and not a copy of it
    assert get_args(Reference[Counterparty])[1] is SHARED
    assert SHARED in get_args(get_args(Reference[Counterparty] | None)[0])


def test_reference_left_unresolved():
    # As only validating needs: it is written as the id it is
    adapter = TypeAdapter(Reference[Counterparty])
    object_id = Counterparty(name="Acme").object_id
    context = {RESOLVER: ReferenceResolver(resolve=False)}
    unresolved = adapter.validate_python(str(object_id), context=context)
    assert isinstance(unresolved, PersistableId) and unresolved == object_id
    assert adapter.dump_python(unresolved) == str(object_id)
