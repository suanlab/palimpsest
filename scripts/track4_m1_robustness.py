#!/usr/bin/env python3
"""Track 4 M1 robustness: does the frontier-vs-control gap survive the obvious objections?

Same design as track4_m1_pilot.py (pool 1980-2008 ranked by 5-year citations
within field x year; citers 2014-2018), but every variant is computed from one
per-citing-paper table so they share a sample:

    baseline         frontier = top 1%; control = same-size field x year sample
                     (reproduces m1_pilot.json)
    outdeg_matched   control post-stratified to the frontier's distribution over
                     (field, year, outdeg bin): removes the reference-list-length gap
    drop_head        top 1% of each pool field x year removed; core re-ranked on the
                     remaining 99% (pct' = (pct - 0.01) / 0.99). Tests whether the
                     result rests on the methods/software papers that fill the head
    excl_methods_kw  pool papers whose title matches METHODS_RE removed and the pool
                     re-ranked; flag rates by field are reported
    frontier_0.1 / frontier_5
                     frontier = top 0.1% / top 5%; control re-weighted to match

Control draws come from a 10x field x year sample of non-frontier citers, weighted
back to the frontier's cell counts. Confidence intervals are a Poisson bootstrap
over citing papers (B = --boot), never over edges.

R = tail share (pool refs into the bottom 50%) of frontier / control.

Reads data/processed/track4/{paper_features,work_types}.parquet, the `edges`
table of track4.duckdb and the titles in data/processed/neo4j_import/papers;
writes m1_robustness.json and m1_citers.parquet.

Usage:
    uv run python scripts/track4_m1_robustness.py --memory-limit 14GB --threads 32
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
TITLES = ROOT / "data" / "processed" / "neo4j_import" / "papers"

POOL_YEARS = (1980, 2008)
CITER_YEARS = (2014, 2018)
KS = [0.01, 0.05, 0.10, 0.25, 0.50]
FRONTIERS = [0.001, 0.01, 0.05]
CTRL_MULT = 10
BOOT_CHUNK = 50
HEAD = 0.01
OUTDEG_BINS = [1, 10, 20, 30, 50, 75, 100, 150]
METHODS_RE = (
    r"(?i)\b(software|programs?|packages?|toolkits?|toolbox|tools?|algorithms?"
    r"|web ?servers?|databases?|pipelines?|suite|platform|guidelines?|protocols?"
    r"|methods? for|new method|improved method|statistical|computer)\b"
)


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--memory-limit", default="14GB")
    parser.add_argument("--threads", type=int, default=32)
    parser.add_argument("--boot", type=int, default=1000)
    return parser.parse_args()


def build_citers(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Build pool and citers, then aggregate each citer's references to one row."""
    feats = OUT_DIR / "paper_features.parquet"
    wtypes = OUT_DIR / "work_types.parquet"

    t = time.time()
    con.execute(
        f"""
        CREATE TABLE elig AS
        SELECT f.id, f.year, coalesce(f.field, '?') AS field, f.indeg_5y, f.outdeg
        FROM '{feats}' f JOIN '{wtypes}' w USING (id)
        WHERE f.has_doi AND f.outdeg >= 1 AND w.type = 'article'
          AND NOT coalesce(w.is_paratext, FALSE)
        """
    )
    logger.info("eligible: %s rows (%.0fs)", _count(con, "elig"), time.time() - t)

    t = time.time()
    con.execute(
        f"""
        CREATE TABLE pool0 AS
        SELECT e.id, e.field, e.year, e.indeg_5y,
               coalesce(regexp_matches(p.title, '{METHODS_RE}'), FALSE) AS is_methods
        FROM (
            SELECT * FROM elig WHERE year BETWEEN {POOL_YEARS[0]} AND {POOL_YEARS[1]}
        ) e
        LEFT JOIN (
            SELECT TRY_CAST(substr("openalex_id:ID(Paper)", 2) AS BIGINT) AS id, title
            FROM '{TITLES}/*.parquet'
        ) p USING (id)
        """
    )
    con.execute(
        """
        CREATE TABLE pool AS
        SELECT id, field, is_methods,
               CAST((row_number() OVER w - 1) AS FLOAT) / count(*) OVER p AS pct,
               CASE WHEN NOT is_methods THEN
                   CAST((row_number() OVER wk - 1) AS FLOAT) / count(*) OVER pk
               END AS pct_kw
        FROM pool0
        WINDOW p AS (PARTITION BY field, year),
               w AS (PARTITION BY field, year ORDER BY indeg_5y DESC, hash(id)),
               pk AS (PARTITION BY field, year, is_methods),
               wk AS (PARTITION BY field, year, is_methods
                      ORDER BY indeg_5y DESC, hash(id))
        """
    )
    con.execute("DROP TABLE pool0")
    logger.info("pool: %s rows (%.0fs)", _count(con, "pool"), time.time() - t)

    bins = " ".join(
        f"WHEN outdeg < {hi} THEN {i}" for i, hi in enumerate(OUTDEG_BINS[1:])
    )
    t = time.time()
    con.execute(
        f"""
        CREATE TABLE citers AS
        WITH ranked AS (
            SELECT id, field, year, outdeg,
                   CAST((row_number() OVER w - 1) AS FLOAT) / count(*) OVER p AS cpct,
                   row_number() OVER (PARTITION BY field, year ORDER BY hash(id + 7))
                       AS h_all
            FROM elig
            WHERE year BETWEEN {CITER_YEARS[0]} AND {CITER_YEARS[1]}
            WINDOW p AS (PARTITION BY field, year),
                   w AS (PARTITION BY field, year ORDER BY indeg_5y DESC, hash(id))
        ),
        n_front AS (
            SELECT field, year, count(*) AS n FROM ranked WHERE cpct < 0.01 GROUP BY ALL
        ),
        ctrl AS (
            SELECT id, field, year,
                   row_number() OVER (PARTITION BY field, year ORDER BY hash(id + 7)) AS h
            FROM ranked WHERE cpct >= 0.01
        )
        SELECT r.id, r.field, r.year, r.outdeg, r.cpct,
               CASE {bins} ELSE {len(OUTDEG_BINS) - 1} END AS obin,
               c.h AS ctrl_rank, n.n AS n_front1
        FROM ranked r
        JOIN n_front n USING (field, year)
        LEFT JOIN ctrl c USING (id)
        WHERE r.cpct < {max(FRONTIERS)} OR c.h <= {CTRL_MULT} * n.n
        """
    )
    logger.info("citers: %s (%.0fs)", _count(con, "citers"), time.time() - t)

    core = ", ".join(f"count(*) FILTER (WHERE p.pct < {k}) AS c{i}" for i, k in enumerate(KS))
    head = ", ".join(
        f"count(*) FILTER (WHERE p.pct >= {HEAD} AND p.pct < {HEAD + (1 - HEAD) * k}) AS d{i}"
        for i, k in enumerate(KS)
    )
    kw = ", ".join(f"count(*) FILTER (WHERE p.pct_kw < {k}) AS w{i}" for i, k in enumerate(KS))
    t = time.time()
    df = con.execute(
        f"""
        WITH agg AS (
            SELECT e.citing AS id, count(*) AS n_refs, count(p.id) AS n_pool,
                   count(*) FILTER (WHERE p.pct >= {HEAD}) AS n_nohead,
                   count(p.pct_kw) AS n_kw,
                   count(*) FILTER (WHERE p.is_methods) AS n_methods,
                   {core}, {head}, {kw}
            FROM t4.edges e
            JOIN citers c ON e.citing = c.id
            LEFT JOIN pool p ON e.cited = p.id
            GROUP BY 1
        )
        SELECT c.*, coalesce(a.n_refs, 0) AS n_refs, a.* EXCLUDE (id, n_refs)
        FROM citers c LEFT JOIN agg a USING (id)
        """
    ).df()
    df = df.fillna({c: 0 for c in df.columns if c[0] in "ncdw" and c[1:].isdigit()} | {
        "n_pool": 0, "n_nohead": 0, "n_kw": 0, "n_methods": 0,
    })
    logger.info("per-citer rows: %d (%.0fs)", len(df), time.time() - t)

    flags = con.execute(
        """
        SELECT field, avg(is_methods::INT) AS all_pool,
               avg(is_methods::INT) FILTER (WHERE pct < 0.01) AS top1,
               avg(is_methods::INT) FILTER (WHERE pct < 0.10) AS top10
        FROM pool GROUP BY 1 ORDER BY 1
        """
    ).df()
    df.attrs["methods_flag_rates"] = flags.to_dict(orient="records")
    return df


def _count(con: duckdb.DuckDBPyConnection, table: str) -> int:
    row = con.execute(f"SELECT count(*) FROM {table}").fetchone()
    return int(row[0]) if row else 0


def variant_sets(
    df: pd.DataFrame, coverage: dict[str, float]
) -> dict[str, tuple[pd.DataFrame, str, str]]:
    """Return {variant: (rows with weight column `w`, denominator, numerator prefix)}.

    Fills ``coverage`` with the share of frontier papers that found a control cell.
    """
    out: dict[str, tuple[pd.DataFrame, str, str]] = {}

    def groups(thr: float, cells: list[str]) -> pd.DataFrame:
        front = df[df["cpct"] < thr].assign(grp="frontier", w=1.0)
        ctrl = df[(df["cpct"] >= thr) & df["ctrl_rank"].notna()].assign(grp="control")
        nf = front.groupby(cells).size().rename("nf")
        nc = ctrl.groupby(cells).size().rename("nc")
        ctrl = ctrl.join(nf, on=cells).join(nc, on=cells)
        ctrl = ctrl[ctrl["nf"].notna()]
        ctrl["w"] = ctrl["nf"] / ctrl["nc"]
        # Frontier papers in a cell with no control cannot be matched; drop and report.
        matched = front.join(nc, on=cells)["nc"].notna().to_numpy()
        coverage[f"{thr}:{'/'.join(cells)}"] = float(matched.mean())
        front = front[matched]
        return pd.concat([front, ctrl.drop(columns=["nf", "nc"])], ignore_index=True)

    fy = ["field", "year"]
    exact = df[df["cpct"] < 0.01].assign(grp="frontier", w=1.0)
    ctrl1 = df[(df["cpct"] >= 0.01) & (df["ctrl_rank"] <= df["n_front1"])]
    base = pd.concat([exact, ctrl1.assign(grp="control", w=1.0)], ignore_index=True)
    out["baseline"] = (base, "n_pool", "c")
    out["outdeg_matched"] = (groups(0.01, [*fy, "obin"]), "n_pool", "c")
    out["drop_head"] = (base, "n_nohead", "d")
    out["excl_methods_kw"] = (base, "n_kw", "w")
    out["frontier_0.1"] = (groups(0.001, fy), "n_pool", "c")
    out["frontier_5"] = (groups(0.05, fy), "n_pool", "c")
    return out


def stats(sub: pd.DataFrame, den: str, pre: str, weights: np.ndarray) -> np.ndarray:
    """Edge shares for each k, then per-paper means, under bootstrap weights.

    Args:
        sub: rows of one group.
        den: column with the number of refs into the (variant's) pool.
        pre: prefix of the per-k core count columns.
        weights: (B, n) array of total weights (bootstrap x post-strat).

    Returns:
        (B, 2 * len(KS)) array: edge share then per-paper mean for each k.
    """
    d = sub[den].to_numpy(float)
    num = np.stack([sub[f"{pre}{i}"].to_numpy(float) for i in range(len(KS))], axis=1)
    edge = (weights @ num) / (weights @ d)[:, None]
    has = d > 0
    frac = np.divide(num, d[:, None], out=np.zeros_like(num), where=has[:, None])
    wh = weights * has
    paper = (wh @ frac) / wh.sum(axis=1)[:, None]
    return np.concatenate([edge, paper], axis=1)


def summarize_variant(
    rows: pd.DataFrame, den: str, pre: str, n_boot: int, seed: int
) -> dict[str, object]:
    """Point estimates and bootstrap CIs for one variant, overall and by field."""

    def run(part: pd.DataFrame) -> dict[str, object]:
        res: dict[str, object] = {}
        est: dict[str, np.ndarray] = {}
        rng = np.random.default_rng(seed)
        for g in ("frontier", "control"):
            sub = part[part["grp"] == g]
            if sub.empty:
                return {}
            w = sub["w"].to_numpy(np.float32)
            point = stats(sub, den, pre, w[None, :])[0]
            # Chunked so a (B, n) weight matrix never holds more than BOOT_CHUNK rows.
            est[g] = np.concatenate([
                stats(sub, den, pre,
                      rng.poisson(1.0, size=(min(BOOT_CHUNK, n_boot - b), len(sub))) * w)
                for b in range(0, n_boot, BOOT_CHUNK)
            ])
            res[g] = {
                "n_papers": len(sub),
                "n_pool_refs": int(sub[den].sum()),
                "mean_outdeg_weighted": float(np.average(sub["outdeg"], weights=w)),
                "edge_share": _ci(point[: len(KS)], est[g][:, : len(KS)]),
                "paper_mean": _ci(point[len(KS):], est[g][:, len(KS):]),
            }
        diff_pt = np.array([res["frontier"]["edge_share"][str(k)]["est"]  # type: ignore[index]
                            - res["control"]["edge_share"][str(k)]["est"] for k in KS])  # type: ignore[index]
        diff_b = est["frontier"][:, : len(KS)] - est["control"][:, : len(KS)]
        res["diff_edge_share"] = _ci(diff_pt, diff_b)
        tail_f = 1 - res["frontier"]["edge_share"][str(KS[-1])]["est"]  # type: ignore[index]
        tail_c = 1 - res["control"]["edge_share"][str(KS[-1])]["est"]  # type: ignore[index]
        r_b = (1 - est["frontier"][:, len(KS) - 1]) / (1 - est["control"][:, len(KS) - 1])
        res["R_tail"] = {
            "frontier_tail": tail_f, "control_tail": tail_c, "est": tail_f / tail_c,
            "lo": float(np.quantile(r_b, 0.025)), "hi": float(np.quantile(r_b, 0.975)),
        }
        return res

    out: dict[str, object] = {"overall": run(rows)}
    out["by_field"] = {f: run(part) for f, part in rows.groupby("field")}
    return out


def _ci(point: np.ndarray, boot: np.ndarray) -> dict[str, dict[str, float]]:
    lo, hi = np.quantile(boot, [0.025, 0.975], axis=0)
    return {
        str(k): {"est": float(point[i]), "lo": float(lo[i]), "hi": float(hi[i])}
        for i, k in enumerate(KS)
    }


def main() -> None:
    """Entry point."""
    args = parse_args()
    setup_logging("INFO")
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{args.memory_limit}'; SET threads={args.threads}")
    con.execute(f"SET temp_directory='{OUT_DIR / 'duckdb_tmp'}'")
    con.execute(f"ATTACH '{OUT_DIR / 'track4.duckdb'}' AS t4 (READ_ONLY)")

    started = time.time()
    df = build_citers(con)
    df.to_parquet(OUT_DIR / "m1_citers.parquet", index=False)

    result: dict[str, object] = {
        "config": {
            "pool_years": POOL_YEARS, "citer_years": CITER_YEARS, "ks": KS,
            "head": HEAD, "ctrl_mult": CTRL_MULT, "outdeg_bins": OUTDEG_BINS,
            "methods_re": METHODS_RE, "boot": args.boot,
        },
        "methods_flag_rates": df.attrs["methods_flag_rates"],
        "variants": {},
    }
    coverage: dict[str, float] = {}
    variants = variant_sets(df, coverage)
    result["frontier_match_coverage"] = coverage
    for i, (name, (rows, den, pre)) in enumerate(variants.items()):
        t = time.time()
        result["variants"][name] = summarize_variant(  # type: ignore[index]
            rows, den, pre, args.boot, seed=20261206 + i
        )
        logger.info("variant %s done (%.0fs)", name, time.time() - t)

    out = OUT_DIR / "m1_robustness.json"
    out.write_text(json.dumps(result, indent=2, default=str))
    logger.info("DONE in %.1f min: wrote %s", (time.time() - started) / 60, out)

    print(f"\n{'variant':<16} {'grp':<9} {'outdeg':>6} "
          + " ".join(f"{'k=' + str(k):>15}" for k in KS) + f" {'R_tail':>18}")
    for name, v in result["variants"].items():  # type: ignore[union-attr]
        ov = v["overall"]
        for g in ("frontier", "control"):
            e = ov[g]["edge_share"]
            cells = " ".join(
                f"{e[str(k)]['est']:>6.1%}[{e[str(k)]['hi'] - e[str(k)]['lo']:>5.1%}]"
                for k in KS
            )
            r = ov["R_tail"]
            tail = f"{r['est']:.2f} ({r['lo']:.2f}-{r['hi']:.2f})" if g == "frontier" else ""
            print(f"{name:<16} {g:<9} {ov[g]['mean_outdeg_weighted']:>6.1f} {cells} {tail:>18}")
        fields = [f for f, fv in v["by_field"].items() if fv]
        wins = sum(
            all(v["by_field"][f]["diff_edge_share"][str(k)]["lo"] > 0 for k in KS)
            for f in fields
        )
        print(f"{'':<16} fields with frontier > control at every k (CI excl. 0): "
              f"{wins}/{len(fields)}")


if __name__ == "__main__":
    main()
