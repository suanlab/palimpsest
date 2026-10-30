# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

**SciGraph** — a science-of-science research platform: a Python package + React SPA over a Neo4j graph holding ~479M OpenAlex papers. It serves both a live graph-exploration API and the reproducible analysis pipelines behind three paper tracks (`docs/submissions/`).

## Commands

```bash
# Environment (uv manages .venv automatically)
uv sync                                  # install from uv.lock
uv sync --all-extras --dev               # + optional extras and dev deps

# Test
uv run pytest                            # all tests (~30, fully mocked, <1s)
uv run pytest tests/test_data/test_openalex.py::test_client_initialization -v  # single test
uv run pytest -k "retraction" -x         # by keyword, stop on first failure

# Lint / types
uv run ruff check src/ tests/ --fix      # the only *blocking* lint scope in CI
uv run ruff format src/ tests/
uv run mypy src/

# Full pre-commit check
uv run ruff check . --fix && uv run ruff format . && uv run mypy src/ && uv run pytest

# API server
uv run python scripts/run_api.py --reload            # dev, http://localhost:8300
uv run python scripts/ensure_neo4j_indexes.py --wait # idempotent; run after any bulk import

# Frontend
cd frontend && npm run dev               # Vite on :3000, proxies /api → :8300
scripts/build_frontend.sh                # production build (see VITE_API_URL gotcha below)
cd frontend && npm run typecheck && npm run lint

# Neo4j
docker compose up -d neo4j               # browser at :7474, bolt at :7687
```

## Architecture

### Two data paths, one API

The API is not a uniform Neo4j facade. Endpoints split into two kinds, and confusing them is the most common source of "why is this 404 / why is this slow":

1. **Live Cypher** (`api/routes/graph.py`, `search.py`) — queries Neo4j through the shared driver. Every one of these depends on a Neo4j index existing; without `Paper.openalex_id` a lookup becomes a full 479M-node scan and dies at the 120s query timeout as an HTTP 502.
2. **Precomputed artifacts** (`api/routes/export.py`, `publisher.py`, plus `/graph/retraction-stats` and `/graph/ai-diffusion`) — read Parquet/JSON straight off disk from `data/processed/`, resolved as `Path(__file__).resolve().parents[4]`. No database involved. These 404 whenever the analysis script that generates the artifact hasn't been run.

So the research pipeline is: `scripts/collect_*.py` → `data/raw/` → `scripts/etl_*.py` / `scripts/analyze_*.py` / `scripts/track*_*.py` → `data/processed/` → served by the API *and* consumed by `docs/submissions/`. `data/` is entirely gitignored; nothing there is reproducible without re-running scripts.

### Layers

- `src/scigraph/` — the only importable package. `data/` (OpenAlex, Semantic Scholar, Retraction Watch clients) · `networks/` (`CitationNetwork`, collaboration graphs) · `bibliometrics/` · `analysis/` (`retraction_propagation`, `ai_penetration` — the domain logic behind Tracks 1 and 3) · `nlp/` · `api/` · `utils/` (config, cache, logging, exceptions).
- `scripts/` — 78 CLI scripts, not importable, deliberately held to a looser lint standard. `track1_*` / `track2_*` / `track3_*` prefixes correspond to the three manuscript tracks.
- `frontend/src/views/` — each view maps ~1:1 onto an API endpoint (`CitationNetwork` → `/api/graph/citation-network`, `PublisherRisk` → `/api/publisher/risk-scores`, etc.). All network calls funnel through `src/api/graphApi.ts`; Cytoscape does the rendering.
- FastAPI also **serves the built SPA** when `frontend/dist/` exists — `/assets` is mounted and a catch-all route does SPA fallback. This is why production is single-origin.

### Configuration

`scigraph.utils.config.settings` (pydantic-settings) is the single source of truth. **Env prefix is `SCIGRAPH_`** (e.g. `SCIGRAPH_NEO4J_URI`), loaded from `.env`. Never read `os.environ` directly for these.

## Gotchas

- **The package is `scigraph`** (formerly `research`, then `palimpsest`). Imports are `from scigraph.x import y`. "Citation Palimpsests" is the Track 3 manuscript title and the GitHub repo is still `suanlab/palimpsest` — neither is the package name, so don't rename them.
- **Env prefix history: `RESEARCH_` → `PALIMPSEST_` → `SCIGRAPH_`.** `Settings` reads only `SCIGRAPH_*`; any leftover old-prefix key in a `.env` or compose file is silently ignored and the setting falls back to its default.
- **`VITE_API_URL` must be the empty string for same-origin builds**, never `"/"` — `"/" + "/api/..."` becomes `//api/...`, which browsers read as protocol-relative (host `api`) and surfaces as "Failed to fetch". Use `scripts/build_frontend.sh` for local production builds. The Pages workflow correctly sets an absolute URL because it deploys to a *different* origin.
- **CORS `"*"` does not work** — the API sets `allow_credentials=True`, so `SCIGRAPH_CORS_ORIGINS` must list origins explicitly (comma-separated).
- **The API container has no `data/` or `frontend/dist/`** — the Dockerfile copies only `pyproject.toml`, `src/`, and two scripts. Artifact-backed endpoints and SPA serving require those directories to be mounted in.
- **CI is mostly non-blocking**: only `ruff check src/ tests/` and `pytest` fail the build. Format check, mypy, and `ruff check scripts/` are `continue-on-error`. `mypy` has `disallow_untyped_defs = true` but is not enforced in CI — keep source clean anyway.
- Ruff is strict on `src/` and `tests/`, deliberately relaxed on `scripts/` and `notebooks/` (matrix names like `X1`, `E402`, etc. — see `per-file-ignores`).

## Conventions

Full style guide lives in `AGENTS.md` (root) with per-directory `AGENTS.md` files throughout the tree — read the nearest one before editing. In brief: Google-style docstrings with `Args`/`Returns`/`Raises` on every public function, type hints everywhere using modern syntax (`list[str]`, `X | None`), absolute imports only, `pathlib.Path` never `os.path`, `from __future__ import annotations` at the top of every module.

Tests mirror the source tree (`src/scigraph/data/openalex.py` → `tests/test_data/test_openalex.py`), build fixtures in `conftest.py`, and **never hit real APIs or a real Neo4j** — external clients are mocked with `unittest.mock`, graph logic is tested against small hand-built `CitationNetwork` fixtures.

Notebooks are exploration only; anything reusable moves into `src/`.
