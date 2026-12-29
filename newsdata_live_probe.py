"""One-request NewsData.io validation; skips entirely without configured secret."""
from __future__ import annotations

import json
from pathlib import Path

from newsdata_free import search_newsdata_once

if __name__ == "__main__":
    report = search_newsdata_once(['Reliance'])
    Path("newsdata-live-validation.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, indent=2))
    print("NEWSDATA_VALIDATION=" + str(report["status"]).upper())
