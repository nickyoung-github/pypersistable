"""A web service for viewers of a store. Each method of a Browser (see browse) is one request, under /api.

Install pypersistable[viewer]. Run it from a script of your own, which has imported the classes of the objects
in the store:

    from pypersistable.browse_service import serve

    serve(store)
"""

import datetime as dt
from pathlib import Path
from threading import Lock
from typing import Annotated

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import browse
from .browse import AsOf, Browser
from .persistable_store import PersistableStore

# An object id is a parameter named id, as it contains a "/" and so cannot be part of the path
_Id = Annotated[str, Query(alias="id")]
_Time = Annotated[dt.datetime | None, Query()]


def create_app(browser: Browser, viewer: Path | None = None) -> FastAPI:
    """The service for one Browser.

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
    def types() -> tuple[browse.TypeSummary, ...]:
        with lock:
            return browser.types()

    @app.get("/api/types/{type_name}")
    def schema(type_name: str) -> browse.TypeSchema:
        with lock:
            return browser.schema(type_name)

    @app.post("/api/types/{type_name}/objects")
    def objects(type_name: str, query: browse.Query = browse.Query()) -> browse.Page:
        with lock:
            return browser.objects(type_name, query)

    @app.get("/api/object")
    def read(
        object_id: _Id, effective_time: _Time = None, entry_time: _Time = None
    ) -> browse.StoredObject:
        with lock:
            return browser.read(
                object_id, AsOf(effective_time=effective_time, entry_time=entry_time)
            )

    @app.get("/api/object/history")
    def history(object_id: _Id) -> tuple[browse.Change, ...]:
        with lock:
            return browser.history(object_id)

    @app.get("/api/object/timeline")
    def timeline(
        object_id: _Id, of: str, effective_time: _Time = None, entry_time: _Time = None
    ) -> browse.Timeline:
        with lock:
            return browser.timeline(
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

    from .store_browser import StoreBrowser

    uvicorn.run(create_app(StoreBrowser(store), viewer), host=host, port=port)
