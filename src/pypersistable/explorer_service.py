"""A web service for viewers of a store. Each method of a Explorer (see explorer_model) is one request, under /api.

Install pypersistable[viewer]. Run it from a script of your own, which has imported the classes of the objects
in the store:

    from pypersistable.explorer_service import serve

    serve(store)
"""

import datetime as dt
from pathlib import Path
from threading import Lock
from typing import Annotated

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import explorer_model
from .explorer_model import AsOf, Explorer
from .persistable_store import PersistableStore

# An object id is a parameter named id, as it contains a "/" and so cannot be part of the path
_Id = Annotated[str, Query(alias="id")]
_Time = Annotated[dt.datetime | None, Query()]


def create_app(explorer: Explorer, viewer: Path | None = None) -> FastAPI:
    """The service for one Explorer.

    viewer: the folder holding a built viewer app, to serve from the same address.
    """
    # One description of each shape, whether it is sent or received, so that a viewer's types have plain names
    app = FastAPI(
        title="pypersistable viewer service", separate_input_output_schemas=False
    )
    # One request at a time, as a store is not known to be safe to read from several threads at once
    lock = Lock()

    @app.exception_handler(LookupError)
    def _not_found(_: Request, error: LookupError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=404)

    @app.exception_handler(NotImplementedError)
    def _not_implemented(_: Request, error: NotImplementedError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=501)

    @app.get("/api/types")
    def types() -> tuple[explorer_model.TypeSummary, ...]:
        with lock:
            return explorer.types()

    @app.get("/api/types/{type_name}")
    def schema(type_name: str) -> explorer_model.TypeSchema:
        with lock:
            return explorer.schema(type_name)

    @app.post("/api/types/{type_name}/objects")
    def objects(
        type_name: str, query: explorer_model.Query = explorer_model.Query()
    ) -> explorer_model.Page:
        with lock:
            return explorer.objects(type_name, query)

    @app.get("/api/object")
    def read(
        object_id: _Id, effective_time: _Time = None, entry_time: _Time = None
    ) -> explorer_model.StoredObject:
        with lock:
            return explorer.read(
                object_id, AsOf(effective_time=effective_time, entry_time=entry_time)
            )

    @app.get("/api/object/history")
    def history(object_id: _Id) -> tuple[explorer_model.Change, ...]:
        with lock:
            return explorer.history(object_id)

    @app.get("/api/object/timeline")
    def timeline(
        object_id: _Id, of: str, effective_time: _Time = None, entry_time: _Time = None
    ) -> explorer_model.Timeline:
        with lock:
            return explorer.timeline(
                object_id,
                of,
                AsOf(effective_time=effective_time, entry_time=entry_time),
            )

    if viewer is not None:
        app.mount("/", StaticFiles(directory=viewer, html=True))
    return app


def serve(
    store: PersistableStore,
    host: str = "127.0.0.1",
    port: int = 8000,
    viewer: Path | None = None,
):
    """Runs the service for a store until interrupted. By default it can only be reached from this computer."""
    import uvicorn

    from .explorer import StoreExplorer

    uvicorn.run(create_app(StoreExplorer(store), viewer), host=host, port=port)
