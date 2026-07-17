from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from palimpsest.api.dependencies import limiter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/publisher", tags=["publisher"])

# Track 3 follow-up artifacts (F1 citation cartels, F2 publisher early-warning).
BASE_TRACK3_DIR = Path(__file__).resolve().parents[4] / "data" / "processed" / "track3"
PUBLISHER_WARNING_PATH = BASE_TRACK3_DIR / "publisher_warning.json"
CITATION_CARTEL_PATH = BASE_TRACK3_DIR / "citation_cartel.json"


def _load_json(path: Path) -> dict[str, Any]:
    """Load a processed JSON artifact, normalizing file failures to HTTP errors.

    Args:
        path: Absolute path to a JSON file.

    Returns:
        Parsed JSON object.

    Raises:
        HTTPException: If the file is missing or cannot be parsed.
    """

    if not path.is_file():
        raise HTTPException(
            status_code=404, detail=f"Data file not found: {path.name}"
        )
    try:
        return json.loads(path.read_text())
    except Exception as exc:
        logger.error("Failed to load %s: %s", path.name, exc)
        raise HTTPException(
            status_code=500, detail=f"Failed to load data file: {path.name}"
        ) from exc


@limiter.limit("30/minute")
@router.get("/risk-scores")
def get_publisher_risk_scores(request: Request) -> JSONResponse:
    """Return the F2 publisher early-warning model and forward-2025 risk ranking.

    The payload is the trained classifier's evaluation metadata (hold-out
    ROC-AUC, feature importances) together with the ranked 2025 risk scores
    per publisher. Serves the Track 3 follow-up ``publisher_warning.json``.

    Returns:
        JSON payload with model metrics and the ``top_15_risk_2025`` ranking.
    """

    return JSONResponse(content=_load_json(PUBLISHER_WARNING_PATH))


@limiter.limit("30/minute")
@router.get("/cartels")
def get_citation_cartels(request: Request) -> JSONResponse:
    """Return the F1 within-Hindawi citation-cartel network analysis.

    Serves the Track 3 follow-up ``citation_cartel.json``: mill vs non-mill
    subgraph density, greedy-modularity cartel counts, and the top candidate
    cartel communities by size.

    Returns:
        JSON payload with density ratios, cartel counts, and top communities.
    """

    return JSONResponse(content=_load_json(CITATION_CARTEL_PATH))
