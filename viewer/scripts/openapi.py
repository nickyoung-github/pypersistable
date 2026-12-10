"""Writes the description of the viewer service (as OpenAPI) that the viewer's TypeScript types are generated from.

Run by `npm run types`, which then generates src/api/schema.d.ts from it.
"""

import json
import sys
from typing import cast

from pypersistable.explorer_model import Explorer
from pypersistable.explorer_service import create_app

# No request is made, so no Explorer is needed to describe the service
json.dump(create_app(cast(Explorer, None)).openapi(), sys.stdout, indent=2)
