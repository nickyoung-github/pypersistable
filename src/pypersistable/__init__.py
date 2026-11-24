from pydantic_addons import DiscriminatedUnion

from .arrow import ArrowConverter, UnsupportedTypeError
from .dataclass_validation import ValidatingDataclassMeta
from .event_sourced import Event, EventSourced
from .fs_store import FSStore, RecordFormat, persistable_arrow_converter
from .persistable import Identifiable, IdField, Unique
from .persistable_id import PersistableId
from .persistable_store import (
    IncompatibleSchemaError,
    PersistableStore,
    UnknownObjectError,
    WriteConflictError,
)
from .persistable_store_base import ObjectRecord, PersistableStoreBase
from .reference import Reference
from .type_registry import RegistrationError, TypeRegistry, UnregisteredTypeError

__all__ = (
    "ArrowConverter",
    "DiscriminatedUnion",
    "Event",
    "EventSourced",
    "FSStore",
    "IdField",
    "Identifiable",
    "IncompatibleSchemaError",
    "ObjectRecord",
    "PersistableId",
    "PersistableStore",
    "PersistableStoreBase",
    "RecordFormat",
    "Reference",
    "RegistrationError",
    "TypeRegistry",
    "Unique",
    "UnknownObjectError",
    "UnregisteredTypeError",
    "UnsupportedTypeError",
    "ValidatingDataclassMeta",
    "WriteConflictError",
    "persistable_arrow_converter",
)
