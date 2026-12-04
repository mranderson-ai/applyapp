"""ATS keyword coverage for the review page.

The analyze step returns `keywords_for_ats`. The resume is plain text. This
module only checks whether each keyword shows up in that text. It does not
score the application or invent keywords the model did not return.
"""

from __future__ import annotations

import re

# Dots and slashes split tokens, so Node.js matches "Node.js" and "Node js",
# and a sentence-ending period does not glue itself to the word. + and # stay,
# so C++ and C# still match.
_TOKEN = re.compile(r"[^a-z0-9+#]+")


def keyword_coverage(keywords: list[str], resume_text: str) -> list[dict[str, object]]:
    """One entry per keyword, in order, with duplicates removed.

    Matching is case-insensitive. `CI/CD`, `Node.js`, and `C#` match the same
    words in the resume. A short token such as `Go` does not match inside `going`.
    """
    normalized = _TOKEN.sub(" ", resume_text.casefold())
    seen: set[str] = set()
    items: list[dict[str, object]] = []
    for raw in keywords:
        label = " ".join(str(raw).split())
        if not label:
            continue
        key = label.casefold()
        if key in seen:
            continue
        seen.add(key)
        items.append({"keyword": label, "covered": _keyword_in(normalized, key)})
    return items


def _keyword_in(normalized: str, keyword: str) -> bool:
    parts = _TOKEN.sub(" ", keyword.casefold()).split()
    if not parts:
        return False
    pattern = r"\s+".join(re.escape(part) for part in parts)
    return re.search(rf"(?<![a-z0-9+#]){pattern}(?![a-z0-9+#])", normalized) is not None
