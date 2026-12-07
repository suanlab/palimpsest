#!/usr/bin/env python3
"""Track 4: audit what no-DOI "articles" actually are.

43M works typed `article` by OpenAlex (2000-2013) have no DOI; 87% are uncited
and 93% have no indexed references. Whether they are genuine low-impact research
or citation-index blind spots decides how Track 4 is framed, so this draws a
fixed random sample and classifies each record from the raw OpenAlex snapshot.

Steps (each resumable, outputs under data/processed/track4/audit/):

    sample    300 works, simple random (deterministic hash order) from the frame
              year 2000-2013, NOT has_doi, type='article', NOT is_paratext
    fetch     locate each id's newest raw partition via work_types_parts and
              pull the full JSON record from the NAS (zcat | grep -F, then exact
              id match)
    classify  apply the rubric below and print shares with Wilson 95% CIs

Rubric, fixed before reading any record; first matching rule wins:

    stale_doi     raw record carries a DOI -> the snapshot's has_doi is stale
    duplicate     normalised title (>= 20 chars) + year +-1 matches a DOI'd work
                  in papers.parquet -> a version of an indexed paper
    non_article   title looks like front/back matter (erratum, abstract, editorial,
                  book review, contents, ...), title < 20 chars, or the source is a
                  repository / conference / ebook platform
    stub          no source, no abstract, no authorships with an institution
                  -> metadata stub (typically MAG-only), not assessable
    gap_article   journal article, but non-English or not indexed in Crossref /
                  PubMed -> real paper whose uncitedness reflects index coverage
    covered       English journal article indexed in Crossref or PubMed -> the
                  only bin consistent with "genuine low impact"

The rules turned out too coarse (Crossref indexing nearly implies a DOI, so
`covered` is structurally empty, and `journal` sources include trade magazines and
meeting abstracts), so every record was also hand-coded from its metadata into
docs/submissions/track4/nodoi_audit_hand_codes.txt (R research article, M meeting abstract, T thesis, G grey
literature, N non-scholarly periodical, F front matter/book, D copy of an indexed
paper, U undeterminable). `classify` tallies those codes when the file exists.

Usage:
    uv run python scripts/track4_nodoi_audit.py sample
    uv run python scripts/track4_nodoi_audit.py fetch [--workers 10]
    uv run python scripts/track4_nodoi_audit.py classify
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import re
import subprocess
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import duckdb
import pandas as pd

from scigraph.utils.logging import setup_logging

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
T4 = ROOT / "data" / "processed" / "track4"
AUDIT = T4 / "audit"
RAW_ROOT = Path("/mnt/nas/research_backup/raw/openalex/works")
PAPERS = ROOT / "data" / "processed" / "graph" / "papers.parquet"
SEED = 20261031
N = 300

NON_ARTICLE_TITLE = re.compile(
    r"\b(erratum|errata|corrigendum|correction|retraction|abstracts?|poster|editorial"
    r"|book reviews?|reviews? of|preface|foreword|introduction to the|table of contents"
    r"|contents|index|front matter|back matter|proceedings|letter to the editor"
    r"|obituary|in memoriam|news|meeting|symposium|conference|announcement|calendar"
    r"|masthead|cover|author index|subject index|acknowledg|reviewers)\b",
    re.IGNORECASE,
)
NON_JOURNAL_SOURCES = {"repository", "conference", "ebook platform", "book series"}


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["sample", "fetch", "classify"])
    parser.add_argument("--workers", type=int, default=10)
    return parser.parse_args()


def step_sample() -> None:
    """Draw and freeze the sample; never overwrites an existing one."""
    out = AUDIT / "sample.parquet"
    if out.exists():
        logger.info("%s exists; not resampling", out)
        return
    con = duckdb.connect()
    con.execute("SET memory_limit='24GB'; SET threads=32")
    frame = f"""
        FROM '{T4 / "paper_features.parquet"}' f
        JOIN '{T4 / "work_types.parquet"}' t USING (id)
        WHERE f.year BETWEEN 2000 AND 2013 AND NOT f.has_doi
          AND t.type = 'article' AND NOT coalesce(t.is_paratext, false)
    """
    n, uncited, norefs, nofield = con.execute(
        f"""SELECT count(*), avg((indeg_10y = 0)::INT), avg((outdeg = 0)::INT),
                   avg((field IS NULL)::INT) {frame}"""
    ).fetchone()
    logger.info("frame: %d works, uncited %.1f%%, no refs %.1f%%, no field %.1f%%",
                n, 100 * uncited, 100 * norefs, 100 * nofield)
    con.execute(
        f"""COPY (SELECT f.* {frame} ORDER BY hash(f.id + {SEED}) LIMIT {N})
            TO '{out}' (FORMAT parquet)"""
    )
    (AUDIT / "frame.json").write_text(json.dumps(
        {"n": n, "uncited": uncited, "no_refs": norefs, "no_field": nofield}, indent=2))
    logger.info("wrote %s", out)


def grep_file(src: Path, ids: list[int], dst: Path) -> int:
    """Pull the full records for ``ids`` out of one gzip JSONL partition."""
    wanted = {f"https://openalex.org/W{i}" for i in ids}
    patterns = "\n".join(f'"{w}"' for w in wanted)
    # grep exits 1 when nothing matches; that is not an error here.
    proc = subprocess.run(
        ["bash", "-c", f"pigz -dc -p 2 '{src}' | grep -F -f <(printf '%s' \"$P\")"],
        capture_output=True, text=True, check=False,
        env={"P": patterns, "PATH": "/usr/bin:/bin"},
    )
    hits = [rec for line in proc.stdout.splitlines()
            if (rec := json.loads(line)).get("id") in wanted]
    tmp = dst.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in hits))
    tmp.rename(dst)
    return len(hits)


def step_fetch(workers: int) -> None:
    """Locate each sampled id's newest raw partition and pull its record."""
    sample = pd.read_parquet(AUDIT / "sample.parquet")
    con = duckdb.connect()
    con.register("s", sample[["id"]])
    loc = con.execute(
        f"""SELECT id, arg_max(filename, updated_date) AS part
            FROM read_parquet('{T4 / "work_types_parts"}/*.parquet', filename=true)
            WHERE id IN (SELECT id FROM s) GROUP BY id"""
    ).df()
    logger.info("located %d / %d ids", len(loc), len(sample))
    by_file: dict[Path, list[int]] = defaultdict(list)
    for row in loc.itertuples():
        date, part = Path(row.part).stem.split("_", 1)
        by_file[RAW_ROOT / f"updated_date={date}" / f"{part}.gz"].append(int(row.id))

    raw_dir = AUDIT / "raw"
    raw_dir.mkdir(exist_ok=True)
    jobs = [(src, ids, raw_dir / f"{src.parent.name.split('=')[1]}_{src.stem}.jsonl")
            for src, ids in by_file.items()]
    jobs = [j for j in jobs if not j[2].exists()]
    logger.info("%d partitions, %d to fetch", len(by_file), len(jobs))
    done = found = 0
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(grep_file, *j) for j in jobs]
        for fut in as_completed(futures):
            found += fut.result()
            done += 1
            if done % 10 == 0 or done == len(jobs):
                logger.info("progress %d/%d partitions, %d records", done, len(jobs), found)


def _norm(title: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def _short_title(title: str | None) -> bool:
    """Too short to be a research-article title.

    CJK / Cyrillic titles normalise to (almost) nothing under ``_norm``, so they
    are judged on their raw length with a lower bar instead.
    """
    raw = (title or "").strip()
    if len(_norm(raw)) < 0.5 * len(raw):
        return len(raw) < 6
    return len(_norm(raw)) < 20


def _features(rec: dict) -> dict[str, object]:
    """Flatten the rubric-relevant fields of one raw record."""
    loc = rec.get("primary_location") or {}
    src = loc.get("source") or rec.get("host_venue") or {}
    auths = rec.get("authorships") or []
    return {
        "id": int(rec["id"].rsplit("W", 1)[1]),
        "title": rec.get("display_name") or rec.get("title"),
        "year": rec.get("publication_year"),
        "doi": rec.get("doi"),
        "language": rec.get("language"),
        "type_crossref": rec.get("type_crossref"),
        "indexed_in": ",".join(rec.get("indexed_in") or []),
        "id_keys": ",".join(sorted((rec.get("ids") or {}).keys())),
        "source": src.get("display_name"),
        "source_type": src.get("type"),
        "issn": bool(src.get("issn_l") or src.get("issn")),
        "landing": loc.get("landing_page_url"),
        "has_abstract": bool(rec.get("abstract_inverted_index")),
        "n_auth": len(auths),
        "n_auth_inst": sum(1 for a in auths if a.get("institutions")),
        "refs": rec.get("referenced_works_count", len(rec.get("referenced_works") or [])),
        "cited": rec.get("cited_by_count"),
        "biblio": bool({k: v for k, v in (rec.get("biblio") or {}).items() if v}),
    }


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion."""
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return centre - half, centre + half


def step_classify() -> None:
    """Apply the rubric and report shares."""
    recs = [json.loads(line) for f in sorted((AUDIT / "raw").glob("*.jsonl"))
            for line in f.read_text().splitlines()]
    df = pd.DataFrame([_features(r) for r in recs]).drop_duplicates("id")
    df["norm"] = df["title"].map(_norm)

    con = duckdb.connect()
    con.execute("SET memory_limit='24GB'; SET threads=32")
    probe = df.loc[df["norm"].str.len() >= 20, ["id", "norm", "year"]]
    con.register("probe", probe)
    dups = con.execute(
        f"""SELECT DISTINCT q.id FROM probe q
            JOIN (SELECT trim(regexp_replace(lower(title), '[^a-z0-9]+', ' ', 'g')) AS norm,
                         year
                  FROM '{PAPERS}'
                  WHERE doi IS NOT NULL AND year BETWEEN 1999 AND 2014
                    AND length(title) >= 20) p
              ON p.norm = q.norm AND abs(p.year - q.year) <= 1"""
    ).df()
    df["dup_title"] = df["id"].isin(set(dups["id"]))

    def label(r: pd.Series) -> str:
        if r["doi"]:
            return "stale_doi"
        if r["dup_title"]:
            return "duplicate"
        if (_short_title(r["title"]) or NON_ARTICLE_TITLE.search(r["title"] or "")
                or r["source_type"] in NON_JOURNAL_SOURCES):
            return "non_article"
        if not r["source"] and not r["has_abstract"] and r["n_auth_inst"] == 0:
            return "stub"
        indexed = any(x in r["indexed_in"] for x in ("crossref", "pubmed"))
        if r["language"] != "en" or not indexed:
            return "gap_article"
        return "covered"

    df["label"] = df.apply(label, axis=1)
    df.drop(columns="norm").to_parquet(AUDIT / "classified.parquet", index=False)

    n = len(df)
    print(f"\nclassified {n} records")
    for lab in ["stale_doi", "duplicate", "non_article", "stub", "gap_article", "covered"]:
        k = int((df["label"] == lab).sum())
        lo, hi = wilson(k, n)
        print(f"  {lab:<12} {k:>4}  {k / n:>6.1%}  [{lo:.1%}, {hi:.1%}]")
    print("\nlanguage:", df["language"].fillna("?").value_counts().head(8).to_dict())
    print("source_type:", df["source_type"].fillna("none").value_counts().to_dict())
    print("indexed_in:", df["indexed_in"].replace("", "none").value_counts().head(8).to_dict())
    print("id_keys:", df["id_keys"].value_counts().head(6).to_dict())

    codes_file = ROOT / "docs" / "submissions" / "track4" / "nodoi_audit_hand_codes.txt"
    if codes_file.exists():
        codes = pd.read_csv(codes_file, sep=" ", comment="#", names=["id", "code"])
        df = df.merge(codes, on="id", how="left")
        print(f"\nhand codes ({df['code'].notna().sum()} / {n} coded)")
        for code in "RMTGNFDU":
            k = int((df["code"] == code).sum())
            lo, hi = wilson(k, n)
            print(f"  {code}  {k:>4}  {k / n:>6.1%}  [{lo:.1%}, {hi:.1%}]")


def main() -> None:
    """Entry point."""
    args = parse_args()
    setup_logging("INFO")
    AUDIT.mkdir(parents=True, exist_ok=True)
    if args.step == "sample":
        step_sample()
    elif args.step == "fetch":
        step_fetch(args.workers)
    else:
        step_classify()


if __name__ == "__main__":
    main()
