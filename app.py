"""Published review page.

The host looks for a top-level callable named ``app``. Opening the page on
this computer stays ``python -m applyapp ui``.
"""

from __future__ import annotations

import sys
from pathlib import Path


def app(environ, start_response):
    src = Path(__file__).resolve().parent / "src"
    inserted = str(src)
    if inserted not in sys.path:
        sys.path.insert(0, inserted)
    from applyapp.web import app as review

    return review(environ, start_response)
