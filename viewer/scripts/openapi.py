"""Writes the description of the viewer service (as OpenAPI) that the viewer's TypeScript types are generated from.

Run by `npm run types`, which then generates src/api/schema.d.ts from it.
"""

import json
import sys
from typing import cast

from pypersistable.browse import Browser
from pypersistable.browse_service import create_app

# No request is made, so no Browser is needed to describe the service
json.dump(create_app(cast(Browser, None)).openapi(), sys.stdout, indent=2)
