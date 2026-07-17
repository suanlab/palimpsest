# Reviewer Guide — Live Platform Companion

**Manuscript:** *Citation Palimpsests: Hindawi 2023 as a Natural Experiment for the Publisher-Mediated Paper-Mill Citation Crisis*

**Live platform:** https://scigraph.suanlab.com/
**Source code:** https://github.com/suanlab/palimpsest

This guide points reviewers to the interactive platform that hosts the full
dataset behind the manuscript (479M papers, 107M authors, 2.87B citation edges,
101,581 Retraction Watch records in Neo4j). The platform is an *exploration and
verification* companion — it lets a reviewer inspect the underlying graph and
re-derive the headline numbers, not a per-figure regeneration tool. Every
number in the paper is additionally deposited as a flat TSV/JSON in the repo
(`data/processed/track3/`).

## Quick map: manuscript element → where to verify it live

| Manuscript element | Live route | What you can check |
|---|---|---|
| **Fig. 1–2** matched-control zombie rates & MH decomposition | `/contamination` | Retraction contamination cascade over the real citation graph; retraction-by-field rates via `/api/graph/retraction-stats` |
| **Fig. 3** lag → zombie mechanism (Hindawi) | `/api/graph/retraction-stats` | Pre/post-retraction citation distribution and citation-persistence curve |
| **Fig. 4** cross-publisher rate ratios | `/publisher-risk` | Publisher-level panel; the cross-publisher comparison table (F2 tab) |
| **Fig. 5** citation event-study | `/contamination`, `/citation?paper=<id>` | Per-paper citation network; expand nodes to trace citing papers |
| **Early-warning system** (Discussion, SI §12) | **`/publisher-risk`** | **Live F2 model**: hold-out ROC-AUC 0.958 (LR) / 0.879 (GB) and the forward-2025 risk ranking, served from `/api/publisher/risk-scores` |
| **Citation cartel signature** (SI §11) | **`/publisher-risk`** (lower panel) | **Live F1 analysis**: 0.66× mill/non-mill density but 20 vs 9 cartel communities, served from `/api/publisher/cartels` |

## Direct API endpoints (no UI needed)

All are GET, JSON, same-origin, no auth:

```
https://scigraph.suanlab.com/api/health                      # liveness + Neo4j status
https://scigraph.suanlab.com/api/graph/stats                 # corpus totals
https://scigraph.suanlab.com/api/graph/retraction-stats      # zombie / persistence data (Figs 1,3,5)
https://scigraph.suanlab.com/api/publisher/risk-scores       # F2 early-warning model + 2025 ranking
https://scigraph.suanlab.com/api/publisher/cartels           # F1 within-Hindawi cartel network
https://scigraph.suanlab.com/api/export/retraction-summary?format=csv   # download underlying table
```

## Reproducing the headline numbers

The forward-2025 risk ranking (SI Table S12) is served verbatim from the
trained model output. To confirm the top of the ranking:

```bash
curl -s https://scigraph.suanlab.com/api/publisher/risk-scores \
  | python3 -c "import sys,json; d=json.load(sys.stdin); \
      print('hold-out ROC-AUC LR/GB:', round(d['lr_test_roc_auc'],3), round(d['gb_test_roc_auc'],3)); \
      [print(r['publisher'], round(r['risk_avg'],3)) for r in d['top_15_risk_2025'][:8]]"
```

Expected (matches SI §12): LR 0.958 / GB 0.879; established mega-publishers
saturate on cumulative volume, and the actionable Elevated-band risers are
MDPI (0.47), Taylor & Francis (0.44), Frontiers (0.26), Spandidos (0.19).

The cartel counts (SI §11) come from:

```bash
curl -s https://scigraph.suanlab.com/api/publisher/cartels \
  | python3 -c "import sys,json; d=json.load(sys.stdin); \
      print('density ratio mill/non-mill:', round(d['density_ratio_mill_to_nonmill'],2)); \
      print('cartels mill vs non-mill:', d['n_cartels_mill'], 'vs', d['n_cartels_nonmill'])"
```

Expected: density ratio 0.66×, 20 vs 9 cartel communities — the paper's core
claim that the mill signature is *localised in cartels*, not a uniformly denser
self-citation web.

## Notes for reviewers

- The platform runs on a single self-hosted node; if a route is briefly
  unavailable, `curl /api/health` reports status and the operator is alerted.
- No reviewer login is required and no personal data is collected.
- The graph is read-only; nothing a reviewer does modifies the corpus.
