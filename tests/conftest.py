import os

# Before dataclass-native is imported: its classes are then plain dataclasses, which need no extension built
os.environ.setdefault("DATACLASS_NATIVE_MODE", "pure")
from collections.abc import Callable, Iterator
from uuid import uuid4

import pytest
from fsspec import url_to_fs
from sqlalchemy import Engine, create_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from pypersistable import FSStore, PersistableStoreBase, RecordFormat, TypeRegistry
from pypersistable.delta_store import DeltaStore
from pypersistable.sharepoint import SharepointFileSystem
from pypersistable.sql_store import SQLStore

# A PostgreSQL database to test SQLStore with too, e.g. postgresql+psycopg://postgres@localhost/postgres. Each test
# uses its own schema in it
POSTGRES_URL = os.environ.get("PYPERSISTABLE_TEST_POSTGRES_URL")
# Where to test FSStore and DeltaStore, in place of a local directory: e.g. s3://bucket/prefix, whose file system's
# package and credentials are then needed, or sharepoint://folder, which needs a DuckDB secret (FSStore alone). Each test uses its own directory in it, which is deleted after. For the
# tests of every store, in test_stores.py and test_query.py: the others look at the files of a local directory
FS_URL = os.environ.get("PYPERSISTABLE_TEST_FS_URL")
STORE_KINDS = (
    "Json",
    "Parquet",
    "Delta",
    "SQLite",
    *(("PostgreSQL",) if POSTGRES_URL else ()),
)
# Those which store Parquet
PARQUET = ("Parquet", "Delta")


@pytest.fixture(scope="session")
def postgres_engine() -> Iterator[Engine]:
    assert POSTGRES_URL is not None
    engine = create_engine(POSTGRES_URL)
    yield engine
    engine.dispose()


@pytest.fixture(params=STORE_KINDS)
def store_kind(request) -> str:
    return request.param


@pytest.fixture
def make_store(
    store_kind, tmp_path, request
) -> Iterator[Callable[..., PersistableStoreBase]]:
    """Makes stores of store_kind sharing their storage, given their other arguments"""
    if store_kind in ("Json", "Parquet", "Delta"):
        url = f"{FS_URL}/{uuid4().hex}" if FS_URL else f"file://{tmp_path}"
        if store_kind == "Delta":
            yield lambda **kwargs: DeltaStore(url, **kwargs)
        else:
            yield lambda **kwargs: FSStore(
                url, record_format=RecordFormat[store_kind], **kwargs
            )
        if FS_URL:
            # As FSStore finds the file system of its address
            sharepoint = url.startswith("sharepoint://")
            fs, root = (SharepointFileSystem(), url) if sharepoint else url_to_fs(url)
            if fs.exists(root):
                fs.rm(root, recursive=True)
    elif store_kind == "SQLite":
        engine = create_engine(f"sqlite:///{tmp_path}/store.db")
        yield lambda **kwargs: SQLStore(engine, **kwargs)
        engine.dispose()
    else:
        engine = request.getfixturevalue("postgres_engine")
        schema = f"test_{uuid4().hex}"
        with engine.begin() as conn:
            conn.execute(CreateSchema(schema))
        yield lambda **kwargs: SQLStore(engine, schema=schema, **kwargs)
        with engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))


@pytest.fixture
def store(make_store) -> PersistableStoreBase:
    return make_store()


@pytest.fixture
def redefine(monkeypatch):
    """Makes a type a redefinition of another: persisted as it, as if its code had been changed"""

    def redefine(old: type, new: type):
        for method in ("registered_name", "root"):
            original = getattr(TypeRegistry, method)
            monkeypatch.setattr(
                TypeRegistry,
                method,
                lambda self, t, original=original: original(
                    self, old if t is new else t
                ),
            )

    return redefine
