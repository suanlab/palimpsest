#!/usr/bin/env python3
"""Track 4: second-coder check for the no-DOI audit (inter-rater agreement).

Two steps:

    packet   write a blind coding sheet for the 30 records in
             data/processed/track4/audit/irr_pick.csv: OpenAlex metadata only,
             without the first coder's codes or the automatic rubric label.
             Output: docs/submissions/track4/audit_irr/irr_packet.csv (local only;
             it contains titles, so it must never be published or sent anywhere).
    kappa    compare the second coder's codes (column `code` of the filled sheet)
             with the first coder's hand codes, and print raw agreement, Cohen's
             kappa with a bootstrap 95% interval, agreement on the binary
             "research article (R) or not" call, and the confusion table.

Codes (from nodoi_audit_hand_codes.txt): R research article, M meeting abstract,
T thesis, G grey literature, N non-scholarly periodical, F front matter / book /
review, D copy of an indexed paper, U undeterminable.

Usage:
    uv run python scripts/track4_audit_irr.py packet
    uv run python scripts/track4_audit_irr.py kappa [--sheet PATH]
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
AUDIT = ROOT / "data" / "processed" / "track4" / "audit"
DOC = ROOT / "docs" / "submissions" / "track4"
HAND = DOC / "nodoi_audit_hand_codes.txt"
SHEET = DOC / "audit_irr" / "irr_packet.csv"
CODES = list("RMTGNFDU")
COLUMNS = ["no", "id", "title", "year", "language", "source", "source_type", "issn",
           "landing", "has_abstract", "n_auth", "n_auth_inst", "refs", "cited", "biblio"]


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["packet", "kappa"])
    parser.add_argument("--sheet", type=Path, default=SHEET, help="filled coding sheet")
    parser.add_argument("--boot", type=int, default=2000)
    return parser.parse_args()


def first_coder() -> pd.Series:
    """Return the first coder's codes indexed by work id."""
    rows = [ln.split() for ln in HAND.read_text().splitlines()
            if ln.strip() and not ln.startswith("#")]
    return pd.Series({int(i): c for i, c in rows}, name="code1")


def cohen_kappa(a: np.ndarray, b: np.ndarray) -> float:
    """Unweighted Cohen's kappa for two label arrays."""
    labels = np.union1d(a, b)
    po = float(np.mean(a == b))
    pe = float(sum(np.mean(a == k) * np.mean(b == k) for k in labels))
    return (po - pe) / (1 - pe) if pe < 1 else 1.0


def packet() -> None:
    """Write the blind coding sheet."""
    pick = pd.read_csv(AUDIT / "irr_pick.csv")
    meta = pd.read_parquet(AUDIT / "classified.parquet").drop(columns=["label"])
    sheet = pick.merge(meta, on="id", how="left")
    if sheet["title"].isna().any():
        raise SystemExit("some picked ids have no metadata in classified.parquet")
    sheet = sheet[COLUMNS].assign(code="", note="")
    SHEET.parent.mkdir(exist_ok=True)
    sheet.to_csv(SHEET, index=False)
    print(f"wrote {SHEET} ({len(sheet)} records). Fill `code` with one of {''.join(CODES)}.")


def kappa(sheet_path: Path, n_boot: int) -> None:
    """Print agreement statistics between the two coders."""
    sheet = pd.read_csv(sheet_path, dtype={"code": str})
    sheet["code"] = sheet["code"].str.strip().str.upper()
    bad = sheet[~sheet["code"].isin(CODES)]
    if len(bad):
        raise SystemExit(f"{len(bad)} rows without a valid code: rows {bad['no'].tolist()}")
    df = sheet[["id", "code"]].join(first_coder(), on="id")
    if df["code1"].isna().any():
        raise SystemExit("some ids are missing from the first coder's hand codes")
    a, b = df["code1"].to_numpy(), df["code"].to_numpy()
    rng = np.random.default_rng(20261210)
    idx = rng.integers(0, len(df), size=(n_boot, len(df)))
    ks = np.array([cohen_kappa(a[i], b[i]) for i in idx])
    lo, hi = np.quantile(ks, [0.025, 0.975])
    ar, br = a == "R", b == "R"
    print(f"n = {len(df)}; raw agreement {np.mean(a == b):.1%}")
    print(f"Cohen's kappa (8 codes) {cohen_kappa(a, b):.2f} [bootstrap 95% {lo:.2f}-{hi:.2f}]")
    print(f"research article or not: agreement {np.mean(ar == br):.1%}, "
          f"kappa {cohen_kappa(ar, br):.2f}; R share coder 1 {ar.mean():.1%}, coder 2 {br.mean():.1%}")
    print(pd.crosstab(pd.Series(a, name="coder 1"), pd.Series(b, name="coder 2")))


def main() -> None:
    """Dispatch to the chosen step."""
    args = parse_args()
    if args.step == "packet":
        packet()
    else:
        kappa(args.sheet, args.boot)


if __name__ == "__main__":
    main()
