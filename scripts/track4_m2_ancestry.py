#!/usr/bin/env python3
"""Track 4 M2: does the tail re-enter the frontier's knowledge base one step back?

M1 counted only direct references, and only a quarter of frontier references
land in the 1980-2008 pool; most go to 2009-2018 papers. M2 follows those
intermediates one more hop. For each citing paper the ancestry is the set of
pool papers reachable by a path of length 1 or 2 (citer -> pool, or citer ->
any paper -> pool). Pool, ranks and citer groups are those of M1
(track4_m1_robustness.py: m1_citers.parquet).

Groups (N sampled papers each, by hash order):

    frontier         top 1% of 2014-2018 eligible papers by 5-year citations
    control_matched  1:1 exact match on (field, year, outdeg bin), drawn from the
                     10x control sample: the primary comparison, since M1 showed
                     reference-list length explains about half of the raw gap
    control_fy       the M1 baseline control (field x year only)

Per citer: distinct ancestors and their core share at each k (with a random-core
reference line), the same weighted by path count (dominated by hub intermediates),
and how many tail ancestors are reached only at hop 2. CIs are a Poisson bootstrap
over citing papers.

Coverage: the share of each pool decile that is an ancestor of at least one group
member, as a curve over nested sample sizes (a union grows with N, so groups are
compared at equal N).

Validity check: the pool rank counts citations made within 5 years, so hop-1
intermediates from 2009-2013 helped define the core. `rank_overlap` reports, per
pool band, the share of indeg_5y contributed by each group's intermediates.

Writes data/processed/track4/m2_ancestry.json and m2_citers.parquet.

Usage:
    uv run python scripts/track4_m2_ancestry.py --memory-limit 14GB --threads 32
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from scigraph.utils.logging import setup_logging

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "processed" / "track4"

POOL_YEARS = (1980, 2008)
KS = [0.01, 0.05, 0.10, 0.25, 0.50]
GROUPS = ["frontier", "control_matched", "control_fy"]
BOOT_CHUNK = 50


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=20000, help="citers per group")
    parser.add_argument("--memory-limit", default="14GB")
    parser.add_argument("--threads", type=int, default=32)
    parser.add_argument("--boot", type=int, default=1000)
    return parser.parse_args()


def step(con: duckdb.DuckDBPyConnection, name: str, sql: str) -> None:
    """Run one CREATE TABLE statement and log its size and time."""
    t = time.time()
    con.execute(sql)
    row = con.execute(f"SELECT count(*) FROM {name}").fetchone()
    logger.info("%s: %s rows (%.0fs)", name, row[0] if row else 0, time.time() - t)


def build(con: duckdb.DuckDBPyConnection, n: int) -> None:
    """Create pool, sampled groups, hop tables and per-citer ancestry."""
    feats = OUT_DIR / "paper_features.parquet"
    wtypes = OUT_DIR / "work_types.parquet"
    citers = OUT_DIR / "m1_citers.parquet"

    step(con, "pool", f"""
        CREATE TABLE pool AS
        SELECT id, year, indeg_5y,
               CAST((row_number() OVER w - 1) AS FLOAT) / count(*) OVER p AS pct,
               CAST((row_number() OVER r - 1) AS FLOAT) / count(*) OVER p AS rpct
        FROM (
            SELECT f.id, f.year, coalesce(f.field, '?') AS field, f.indeg_5y
            FROM '{feats}' f JOIN '{wtypes}' w USING (id)
            WHERE f.has_doi AND f.outdeg >= 1 AND w.type = 'article'
              AND NOT coalesce(w.is_paratext, FALSE)
              AND f.year BETWEEN {POOL_YEARS[0]} AND {POOL_YEARS[1]}
        )
        WINDOW p AS (PARTITION BY field, year),
               w AS (PARTITION BY field, year ORDER BY indeg_5y DESC, hash(id)),
               r AS (PARTITION BY field, year ORDER BY hash(id + 20261206))
    """)

    # s = sample order within the group; coverage curves take the first N by s.
    step(con, "cit", f"""
        CREATE TABLE cit AS
        WITH c AS (SELECT * FROM '{citers}'),
        front AS (
            SELECT *, row_number() OVER (ORDER BY hash(id + 11)) AS s
            FROM c WHERE cpct < 0.01 QUALIFY s <= {n}
        ),
        front_cell AS (
            SELECT id, s, field, year, obin,
                   row_number() OVER (PARTITION BY field, year, obin ORDER BY s) AS j
            FROM front
        ),
        ctrl_cell AS (
            SELECT id, field, year, obin,
                   row_number() OVER (PARTITION BY field, year, obin ORDER BY ctrl_rank) AS j
            FROM c WHERE cpct >= 0.01 AND ctrl_rank IS NOT NULL
        ),
        fy AS (
            SELECT *, row_number() OVER (ORDER BY hash(id + 13)) AS s
            FROM c WHERE cpct >= 0.01 AND ctrl_rank <= n_front1 QUALIFY s <= {n}
        )
        SELECT 'frontier' AS grp, id, s, outdeg FROM front
        UNION ALL
        SELECT 'control_matched', k.id, f.s, c2.outdeg
        FROM front_cell f JOIN ctrl_cell k USING (field, year, obin, j)
        JOIN c c2 ON c2.id = k.id
        UNION ALL
        SELECT 'control_fy', id, s, outdeg FROM fy
    """)

    step(con, "h1", """
        CREATE TABLE h1 AS
        SELECT DISTINCT e.citing AS citer, e.cited AS mid
        FROM t4.edges e SEMI JOIN cit c ON e.citing = c.id
    """)
    step(con, "h2", """
        CREATE TABLE h2 AS
        SELECT e.citing AS mid, e.cited
        FROM t4.edges e
        SEMI JOIN (SELECT DISTINCT mid FROM h1) m ON e.citing = m.mid
        SEMI JOIN pool p ON e.cited = p.id
    """)
    step(con, "anc", """
        CREATE TABLE anc AS
        WITH ind AS (
            SELECT h1.citer, h2.cited, count(*) AS paths2
            FROM h1 JOIN h2 USING (mid) GROUP BY ALL
        ),
        dir AS (SELECT citer, mid AS cited FROM h1 SEMI JOIN pool p ON h1.mid = p.id)
        SELECT coalesce(i.citer, d.citer) AS citer, coalesce(i.cited, d.cited) AS cited,
               coalesce(i.paths2, 0) AS paths2, d.citer IS NOT NULL AS direct
        FROM ind i FULL JOIN dir d ON i.citer = d.citer AND i.cited = d.cited
    """)


def per_citer(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Aggregate ancestry to one row per (group, citer)."""
    cols = []
    for i, k in enumerate(KS):
        cols += [
            f"count(*) FILTER (WHERE p.pct < {k}) AS a{i}",
            f"count(*) FILTER (WHERE p.rpct < {k}) AS r{i}",
            f"sum(a.paths2 + a.direct::INT) FILTER (WHERE p.pct < {k}) AS p{i}",
        ]
    df = con.execute(f"""
        WITH agg AS (
            SELECT a.citer, count(*) AS n_anc,
                   count(*) FILTER (WHERE a.direct) AS n_direct,
                   count(*) FILTER (WHERE p.pct >= 0.5) AS n_tail,
                   count(*) FILTER (WHERE p.pct >= 0.5 AND NOT a.direct) AS n_tail_ind,
                   sum(a.paths2 + a.direct::INT) AS n_paths,
                   {", ".join(cols)}
            FROM anc a JOIN pool p ON a.cited = p.id
            GROUP BY 1
        )
        SELECT c.grp, c.id, c.s, c.outdeg, g.* EXCLUDE (citer)
        FROM cit c LEFT JOIN agg g ON g.citer = c.id
    """).df()
    num = [c for c in df.columns if c not in ("grp", "id", "s", "outdeg")]
    df[num] = df[num].fillna(0).astype(float)
    mids = con.execute("SELECT citer, count(*) FROM h1 GROUP BY 1").df()
    df["mids"] = df["id"].map(dict(zip(mids.iloc[:, 0], mids.iloc[:, 1], strict=True))).fillna(0)
    return df


def coverage(con: duckdb.DuckDBPyConnection, n: int) -> list[dict[str, object]]:
    """Share of each pool decile reached by the first N citers of each group."""
    sizes = [x for x in (1000, 2000, 5000, 10000, 20000, 50000) if x <= n]
    if n not in sizes:
        sizes.append(n)
    rows = con.execute(f"""
        WITH first_hit AS (
            SELECT c.grp, a.cited, min(c.s) AS s
            FROM anc a JOIN cit c ON a.citer = c.id GROUP BY ALL
        ),
        dec AS (SELECT id, least(CAST(floor(pct * 10) AS INT), 9) AS d FROM pool),
        dsize AS (SELECT d, count(*) AS n_pool FROM dec GROUP BY 1),
        sizes AS (SELECT unnest({sizes}) AS n)
        SELECT f.grp, sizes.n, dec.d, count(*) AS reached, any_value(ds.n_pool) AS n_pool
        FROM first_hit f JOIN dec ON f.cited = dec.id JOIN dsize ds ON ds.d = dec.d
        JOIN sizes ON f.s <= sizes.n
        GROUP BY ALL ORDER BY ALL
    """).fetchall()
    return [
        {"grp": g, "n": int(m), "decile": int(d), "reached": int(r), "n_pool": int(p),
         "share": r / p}
        for g, m, d, r, p in rows
    ]


def rank_overlap(con: duckdb.DuckDBPyConnection) -> list[dict[str, object]]:
    """Share of pool papers' indeg_5y that comes from each group's intermediates."""
    rows = con.execute("""
        WITH gm AS (SELECT DISTINCT c.grp, h1.mid FROM h1 JOIN cit c ON h1.citer = c.id),
        win AS (
            SELECT gm.grp, h2.cited, count(*) AS n_win
            FROM gm JOIN h2 USING (mid)
            JOIN t4.p_all y ON y.id = gm.mid
            JOIN pool p ON p.id = h2.cited
            WHERE y.year - p.year BETWEEN 0 AND 5
            GROUP BY ALL
        ),
        band AS (
            SELECT id, indeg_5y,
                   CASE WHEN pct < 0.01 THEN 'top1' WHEN pct < 0.10 THEN 'top1-10'
                        WHEN pct < 0.50 THEN 'top10-50' ELSE 'tail' END AS band
            FROM pool
        )
        SELECT g.grp, b.band, sum(coalesce(w.n_win, 0)) AS n_win, sum(b.indeg_5y) AS indeg
        FROM band b CROSS JOIN (SELECT DISTINCT grp FROM cit) g
        LEFT JOIN win w ON w.cited = b.id AND w.grp = g.grp
        GROUP BY ALL ORDER BY ALL
    """).fetchall()
    return [
        {"grp": g, "band": b, "window_edges": int(w), "indeg_5y": int(i),
         "share": w / i if i else None}
        for g, b, w, i in rows
    ]


def boot_stats(sub: pd.DataFrame, w: np.ndarray) -> np.ndarray:
    """Group statistics under (B, n) weights; see STAT_NAMES for the columns."""
    def ratio(num: str, den: str) -> np.ndarray:
        return (w @ sub[num].to_numpy()) / (w @ sub[den].to_numpy())

    has = sub["n_anc"].to_numpy() > 0
    wh = w * has
    out = [w @ sub[c].to_numpy() / w.sum(axis=1) for c in ("n_anc", "n_direct", "mids")]
    for i in range(len(KS)):
        out.append(ratio(f"a{i}", "n_anc"))
        frac = np.divide(sub[f"a{i}"].to_numpy(), sub["n_anc"].to_numpy(),
                         out=np.zeros(len(sub)), where=has)
        out.append((wh @ frac) / wh.sum(axis=1))
        out.append(ratio(f"r{i}", "n_anc"))
        out.append(ratio(f"p{i}", "n_paths"))
    out.append(ratio("n_tail", "n_anc"))
    out.append(ratio("n_tail_ind", "n_tail"))
    out.append(1 - ratio("n_direct", "n_anc"))
    return np.stack(out, axis=1)


STAT_NAMES = (
    ["mean_ancestors", "mean_direct_ancestors", "mean_refs_indexed"]
    + [f"{m}@{k}" for k in KS for m in ("distinct_share", "paper_mean", "random_core",
                                        "path_share")]
    + ["tail_share", "tail_indirect_only", "indirect_only"]
)


def summarize(df: pd.DataFrame, n_boot: int) -> dict[str, object]:
    """Point estimates, bootstrap CIs and frontier-minus-control differences."""
    rng = np.random.default_rng(20261206)
    est, boot = {}, {}
    for g in GROUPS:
        sub = df[df["grp"] == g]
        est[g] = boot_stats(sub, np.ones((1, len(sub))))[0]
        boot[g] = np.concatenate([
            boot_stats(sub, rng.poisson(1.0, size=(min(BOOT_CHUNK, n_boot - b), len(sub))))
            for b in range(0, n_boot, BOOT_CHUNK)
        ])

    def table(point: np.ndarray, b: np.ndarray) -> dict[str, dict[str, float]]:
        lo, hi = np.quantile(b, [0.025, 0.975], axis=0)
        return {s: {"est": float(point[i]), "lo": float(lo[i]), "hi": float(hi[i])}
                for i, s in enumerate(STAT_NAMES)}

    out: dict[str, object] = {
        g: {"n_papers": int((df["grp"] == g).sum()),
            "mean_outdeg": float(df.loc[df["grp"] == g, "outdeg"].mean()),
            **table(est[g], boot[g])}
        for g in GROUPS
    }
    tail = STAT_NAMES.index("tail_share")
    for c in GROUPS[1:]:
        out[f"frontier_minus_{c}"] = table(est["frontier"] - est[c], boot["frontier"] - boot[c])
        r = boot["frontier"][:, tail] / boot[c][:, tail]
        out[f"R_tail_vs_{c}"] = {
            "est": float(est["frontier"][tail] / est[c][tail]),
            "lo": float(np.quantile(r, 0.025)), "hi": float(np.quantile(r, 0.975)),
        }
    return out


def main() -> None:
    """Entry point."""
    args = parse_args()
    setup_logging("INFO")
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{args.memory_limit}'; SET threads={args.threads}")
    con.execute(f"SET temp_directory='{OUT_DIR / 'duckdb_tmp'}'")
    con.execute(f"ATTACH '{OUT_DIR / 'track4.duckdb'}' AS t4 (READ_ONLY)")

    started = time.time()
    build(con, args.n)
    df = per_citer(con)
    df.to_parquet(OUT_DIR / "m2_citers.parquet", index=False)
    result: dict[str, object] = {
        "config": {"n_per_group": args.n, "pool_years": POOL_YEARS, "ks": KS,
                   "boot": args.boot, "hops": "1 or 2 (citer -> any -> pool)"},
        "matched_share": float((df["grp"] == "control_matched").sum() / args.n),
    }
    t = time.time()
    result["coverage"] = coverage(con, args.n)
    result["rank_overlap"] = rank_overlap(con)
    logger.info("coverage + rank overlap (%.0fs)", time.time() - t)
    # Release DuckDB's buffer pool before the bootstrap; holding both got the
    # first run OOM-killed on the shared host.
    con.close()
    result["summary"] = summarize(df, args.boot)

    out = OUT_DIR / "m2_ancestry.json"
    out.write_text(json.dumps(result, indent=2, default=str))
    logger.info("DONE in %.1f min: wrote %s", (time.time() - started) / 60, out)

    s = result["summary"]
    print(f"\nmatched share: {result['matched_share']:.3f}")
    for name in ["mean_outdeg"]:
        print(f"{name:<26}" + "".join(f"{s[g][name]:>18.1f}" for g in GROUPS))  # type: ignore[index]
    for name in STAT_NAMES:
        cells = []
        for g in GROUPS:
            v = s[g][name]  # type: ignore[index]
            fmt = ".1f" if name.startswith("mean") else ".1%"
            cells.append(f"{v['est']:>9{fmt}} ±{(v['hi'] - v['lo']) / 2:{fmt}}")
        print(f"{name:<26}" + "".join(f"{c:>18}" for c in cells))
    for c in GROUPS[1:]:
        r = s[f"R_tail_vs_{c}"]  # type: ignore[index]
        print(f"R_tail vs {c}: {r['est']:.2f} ({r['lo']:.2f}-{r['hi']:.2f})")


if __name__ == "__main__":
    main()
