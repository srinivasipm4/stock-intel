"""One bounded read-only GDELT DOC API query for Indian company news."""
from __future__ import annotations

import json
from pathlib import Path

from gdelt_direct import search_gdelt_once


if __name__ == "__main__":
    result = search_gdelt_once()
    Path("gdelt-live-validation.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, indent=2))
    print("GDELT_VALIDATION=" + str(result["status"]).upper())
