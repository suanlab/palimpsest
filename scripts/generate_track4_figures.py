#!/usr/bin/env python3
"""Generate the Track 4 main figures from the M0-M3 result files.

Outputs (docs/submissions/track4/figures/):
    fig0  citation concentration among research articles by cohort
    fig1  M1: share of pool references captured by the top-k core; R across variants
    fig2  M1: field-level tail ratio R
    fig3  M2 pool coverage by decile; M3 survival of two-step core links under deletion

Style: 300 DPI, TrueType fonts, sans-serif. Groups keep fixed colours and markers
across figures (frontier blue/circle, matched control orange/square, field x year
control aqua/triangle); the random null is a grey dashed line. Lines are labelled
directly as well as in a legend, so identity never rests on colour alone.

Usage:
    uv run python scripts/generate_track4_figures.py
"""

# Figure labels use typographic dashes and the multiplication sign on purpose.
# ruff: noqa: RUF001

from __future__ import annotations

import json
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt
import numpy as np

mpl.rcParams.update({
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
    "font.family": "sans-serif",
    "font.sans-serif": ["Liberation Sans", "DejaVu Sans"],
    "font.size": 8,
    "axes.labelsize": 8,
    "axes.titlesize": 9,
    "axes.titleweight": "bold",
    "axes.titlelocation": "left",
    "xtick.labelsize": 7,
    "ytick.labelsize": 7,
    "legend.fontsize": 7,
    "legend.frameon": False,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.linewidth": 0.6,
    "axes.edgecolor": "#666666",
    "xtick.color": "#666666",
    "ytick.color": "#666666",
    "axes.labelcolor": "#191919",
    "text.color": "#191919",
    "axes.grid": True,
    "grid.color": "#e6e6e6",
    "grid.linewidth": 0.5,
    "axes.axisbelow": True,
    "lines.linewidth": 1.5,
    "lines.markersize": 4.5,
})
DOUBLE_W = 7.0
INK_2 = "#666666"
NULL = "#9c9c9c"
# Categorical slots 1-4 of the validated default palette, in fixed order.
BLUE, ORANGE, AQUA, YELLOW = "#257de0", "#f47230", "#00b894", "#f2a600"
GROUP_STYLE = {
    "frontier": {"color": BLUE, "marker": "o", "label": "Frontier (top 1%)"},
    "control_matched": {"color": ORANGE, "marker": "s", "label": "Matched control"},
    "control_fy": {"color": AQUA, "marker": "^", "label": "Field×year control"},
}

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "processed" / "track4"
OUT = ROOT / "docs" / "submissions" / "track4" / "figures"
OUT.mkdir(parents=True, exist_ok=True)


def load(name: str) -> dict:
    """Read one result JSON from data/processed/track4."""
    return json.loads((DATA / name).read_text())


def savefig(fig: plt.Figure, name: str) -> None:
    """Write PDF and PNG at 300 DPI."""
    for ext in ("pdf", "png"):
        fig.savefig(OUT / f"{name}.{ext}", bbox_inches="tight", dpi=300)
    plt.close(fig)
    print(f"  wrote {name}.pdf + .png")


def pct_axis(ax: plt.Axes, axis: str = "y") -> None:
    """Format an axis as percentages of a 0-1 quantity."""
    fmt = mpl.ticker.PercentFormatter(1.0, decimals=0)
    (ax.yaxis if axis == "y" else ax.xaxis).set_major_formatter(fmt)


def fig0() -> None:
    """Concentration trend (Table 0) and sample dependence, 10-year window."""
    d = load("concentration_pilot.json")["indeg_10y"]
    main = d["main"]
    cohorts = [r["cohort"] for r in main]
    ticks = [1980, 1990, 2000, 2010]
    fig, axes = plt.subplots(1, 3, figsize=(DOUBLE_W, 3.3), layout="constrained",
                             gridspec_kw={"width_ratios": [1, 1.2, 1.1]})

    ax = axes[0]
    series = [("top1", "Top 1%", BLUE, "o"), ("top1_fieldnorm", "Top 1% (field-norm.)",
              ORANGE, "s"), ("bottom50", "Bottom 50%", AQUA, "^")]
    for key, lab, col, mk in series:
        y = [r[key] for r in main]
        ax.plot(cohorts, y, color=col, marker=mk, label=lab)
    ax.set_ylim(0, 0.25)
    pct_axis(ax)
    ax.set_ylabel("Share of 10-year citations")
    ax.set_title("a  Concentration")
    ax.set_xticks(ticks)
    ax.set_xlabel("Publication cohort (start year)")
    ax.legend(loc="center left", bbox_to_anchor=(0.0, 0.47), fontsize=6.5, handlelength=1.6)

    ax = axes[1]
    samples = [("type_article", "All articles", YELLOW, "D"),
               ("type_article_doi", "+ DOI", AQUA, "^"),
               ("main", "+ ≥1 ref (main)", BLUE, "o"),
               ("main_strict", "+ ≥10 refs", ORANGE, "s")]
    for key, lab, col, mk in samples:
        y = [r["uncited"] for r in d[key]]
        ax.plot(cohorts, y, color=col, marker=mk)
        ax.annotate(lab, (cohorts[-1], y[-1]), xytext=(5, 0), textcoords="offset points",
                    va="center", fontsize=6.5)
    ax.set_ylim(0, 0.75)
    pct_axis(ax)
    ax.set_ylabel("Uncited after 10 years")
    ax.set_title("b  Uncited share by sample")
    ax.set_xticks(ticks)
    ax.set_xlabel("Publication cohort (start year)")
    ax.set_xlim(cohorts[0] - 1.5, cohorts[-1] + 14)

    ax = axes[2]
    rows = []
    for field, rs in d["main_by_field"].items():
        m = {r["cohort"]: r for r in rs}
        if field != "?" and 1995 in m and 2010 in m:
            rows.append((field, m[2010]["top1"] - m[1995]["top1"]))
    rows.sort(key=lambda r: r[1])
    y = np.arange(len(rows))
    vals = np.array([r[1] for r in rows])
    ax.hlines(y, 0, vals, color=np.where(vals > 0, BLUE, ORANGE), lw=1.2)
    ax.scatter(vals, y, color=np.where(vals > 0, BLUE, ORANGE), s=12, zorder=3)
    ax.axvline(0, color=INK_2, lw=0.6)
    ax.set_yticks(y, [_short(r[0]) for r in rows], fontsize=6)
    ax.set_xticks([-0.02, 0, 0.02, 0.04, 0.06])
    ax.set_xlabel("Change in top-1% share (pts)\n1995–99 vs 2010–13 cohort")
    ax.xaxis.set_major_formatter(mpl.ticker.FuncFormatter(lambda v, _: f"{v * 100:+.0f}"))
    ax.grid(axis="y", visible=False)
    ax.set_title(f"c  By field ({int((vals > 0).sum())} of {len(vals)} rise)")
    savefig(fig, "fig0_concentration_trend")


def _short(field: str) -> str:
    """Abbreviate long OpenAlex field names for tick labels."""
    subs = {"Biochemistry, Genetics and Molecular Biology": "Biochem., Genetics & Mol. Biol.",
            "Pharmacology, Toxicology and Pharmaceutics": "Pharmacology & Toxicology",
            "Business, Management and Accounting": "Business & Management",
            "Economics, Econometrics and Finance": "Economics & Finance",
            "Agricultural and Biological Sciences": "Agricultural & Biol. Sci.",
            "Earth and Planetary Sciences": "Earth & Planetary Sci.",
            "Immunology and Microbiology": "Immunology & Microbiol.",
            "?": "Unassigned"}
    return subs.get(field, field)


def fig1() -> None:
    """M1 core-capture curves and robustness of R."""
    r = load("m1_robustness.json")["variants"]
    ks = [0.01, 0.05, 0.10, 0.25, 0.50]
    fig, axes = plt.subplots(1, 2, figsize=(DOUBLE_W, 2.7),
                             gridspec_kw={"width_ratios": [1, 1.1]})

    ax = axes[0]
    curves = [("frontier", r["baseline"]["overall"]["frontier"]),
              ("control_matched", r["outdeg_matched"]["overall"]["control"]),
              ("control_fy", r["baseline"]["overall"]["control"])]
    for grp, rec in curves:
        st = GROUP_STYLE[grp]
        y = [rec["edge_share"][str(k)]["est"] for k in ks]
        ax.plot(ks, y, color=st["color"], marker=st["marker"], label=st["label"])
    ax.plot(ks, ks, color=NULL, ls="--", lw=1.2, label="Random k% of pool")
    ax.set_xscale("log")
    ax.set_xticks(ks, ["1%", "5%", "10%", "25%", "50%"])
    ax.xaxis.set_minor_locator(mpl.ticker.NullLocator())
    ax.set_ylim(0, 1)
    pct_axis(ax)
    ax.set_xlabel("Core size k (top k% of field-year, 1980–2008 pool)")
    ax.set_ylabel("Share of pool references in core")
    ax.set_title("a  How much of the reference list the core captures")
    ax.legend(loc="upper left")

    ax = axes[1]
    variants = [("baseline", "Baseline (field×year control)"),
                ("outdeg_matched", "Matched on reference count"),
                ("drop_head", "Top 1% of pool removed"),
                ("excl_methods_kw", "Title-keyword methods screen*"),
                ("frontier_0.1", "Frontier = top 0.1%"),
                ("frontier_5", "Frontier = top 5%")]
    rows = [(lab, r[v]["overall"]["R_tail"]) for v, lab in variants]
    rev = {o["grp"]: 1 - o["edge_share"]["0.5"]
           for o in load("m1_pilot_with_reviews.json")["overall"]}
    rows.append(("Reviews included (no CI)", {"est": rev["frontier"] / rev["control"]}))
    y = np.arange(len(rows))[::-1]
    for yi, (lab, rt) in zip(y, rows, strict=True):
        primary = lab.startswith("Matched")
        col = ORANGE if primary else BLUE
        if "lo" in rt:
            ax.hlines(yi, rt["lo"], rt["hi"], color=col, lw=2)
        ax.plot(rt["est"], yi, marker="s" if primary else "o", color=col,
                mfc=col if "lo" in rt else "white", ms=5)
        ax.annotate(f"{rt['est']:.2f}", (rt["est"], yi), xytext=(0, 5),
                    textcoords="offset points", ha="center", fontsize=6.5)
    ax.axvline(1, color=NULL, ls="--", lw=1)
    ax.annotate("no difference", (1, y[0] + 0.35), ha="right", xytext=(-3, 0),
                textcoords="offset points", fontsize=6.5, color=INK_2)
    ax.set_yticks(y, [lab for lab, _ in rows])
    ax.set_xlim(0, 1.05)
    ax.set_ylim(-0.6, len(rows) - 0.2)
    ax.grid(axis="y", visible=False)
    ax.set_xlabel("R = frontier tail share ÷ control tail share")
    ax.set_title("b  Tail ratio across definitions")
    fig.text(0.53, -0.04, "* Uninformative screen: flags 3% of papers, no enrichment in the "
             "top 1%. Bars: 95% bootstrap CI over citing papers.", fontsize=6, color=INK_2)
    fig.tight_layout(w_pad=1.5)
    savefig(fig, "fig1_core_capture")


def fig2() -> None:
    """Field-level R against the matched and field x year controls."""
    r = load("m1_robustness.json")["variants"]
    m, b = r["outdeg_matched"]["by_field"], r["baseline"]["by_field"]
    fields = sorted((f for f in m if m[f]), key=lambda f: m[f]["R_tail"]["est"])
    fig, ax = plt.subplots(figsize=(3.6, 4.6))
    y = np.arange(len(fields))
    for off, src, grp in ((0.17, m, "control_matched"), (-0.17, b, "control_fy")):
        st = GROUP_STYLE[grp]
        est = np.array([src[f]["R_tail"]["est"] for f in fields])
        lo = np.array([src[f]["R_tail"]["lo"] for f in fields])
        hi = np.array([src[f]["R_tail"]["hi"] for f in fields])
        ax.hlines(y + off, lo, hi, color=st["color"], lw=1.2)
        ax.plot(est, y + off, ls="none", marker=st["marker"], color=st["color"], ms=3.5,
                label=f"vs {st['label'].lower()}")
    ax.axvline(1, color=NULL, ls="--", lw=1)
    ax.set_yticks(y, [_short(f) for f in fields], fontsize=6)
    ax.set_xlim(0.2, 1.1)
    ax.grid(axis="y", visible=False)
    ax.set_xlabel("R = frontier tail share ÷ control tail share")
    ax.legend(loc="lower right")
    ax.set_title("Tail ratio by field")
    savefig(fig, "fig2_field_R")


def fig3() -> None:
    """M2 coverage by pool decile and M3 survival curves."""
    m2 = load("m2_ancestry.json")["coverage"]
    m3 = load("m3_breakage.json")["summary"]
    qs = [0.10, 0.25, 0.50, 0.75, 0.90]
    fig, axes = plt.subplots(1, 2, figsize=(DOUBLE_W, 2.7))

    ax = axes[0]
    for grp, st in GROUP_STYLE.items():
        rows = sorted((c for c in m2 if c["grp"] == grp and c["n"] == 20000),
                      key=lambda c: c["decile"])
        ax.plot([c["decile"] + 1 for c in rows], [c["share"] for c in rows],
                color=st["color"], marker=st["marker"], label=st["label"])
    ax.axvspan(5.5, 10.5, color="#f3f3f3", zorder=0)
    ax.annotate("tail", (8, 0.92), ha="center", fontsize=7, color=INK_2)
    ax.set_xlim(0.5, 10.5)
    ax.set_xticks(range(1, 11), ["Top\n10%"] + [str(i) for i in range(2, 10)] + ["Bottom\n10%"])
    ax.set_ylim(0, 1)
    pct_axis(ax)
    ax.set_xlabel("Pool decile (1980–2008, within field-year)")
    ax.set_ylabel("Share reached within two steps")
    ax.set_title("a  Pool covered by 20,000 citing papers")
    ax.legend(loc="upper right", bbox_to_anchor=(1.0, 0.88))

    ax = axes[1]
    for grp, st in GROUP_STYLE.items():
        for sc, ls, mfc in (("tail", "-", st["color"]), ("top", ":", "white")):
            y = [m3[grp][f"survive_{sc}_core10@{q}"]["est"] for q in qs]
            ax.plot(qs, y, color=st["color"], ls=ls, marker=st["marker"], mfc=mfc)
    y = [m3["frontier"][f"survive_random_core10@{q}"]["est"] for q in qs]
    ax.plot(qs, y, color=NULL, ls="--", lw=1.2)
    f = m3["frontier"]
    ax.annotate("Delete bottom q (solid)", (0.5, f["survive_tail_core10@0.5"]["est"]),
                xytext=(0, -12), textcoords="offset points", ha="center", fontsize=7)
    ax.annotate("Delete random q (dashed)", (0.5, f["survive_random_core10@0.5"]["est"]),
                xytext=(6, 4), textcoords="offset points", fontsize=7, color=INK_2)
    ax.annotate("Delete top q (dotted)", (0.25, m3["control_fy"]["survive_top_core10@0.25"]["est"]),
                xytext=(6, 4), textcoords="offset points", fontsize=7)
    ax.set_xticks(qs, ["10%", "25%", "50%", "75%", "90%"])
    ax.set_ylim(0, 1.02)
    pct_axis(ax)
    ax.set_xlabel("Share q of intermediate papers deleted")
    ax.set_ylabel("Two-step links to top-10% core kept")
    ax.set_title("b  Deleting intermediates")
    # Group colours and markers are keyed by the legend in panel a.
    fig.tight_layout(w_pad=1.5)
    savefig(fig, "fig3_reach_and_deletion")


def main() -> None:
    """Render all figures."""
    for fn in (fig0, fig1, fig2, fig3):
        fn()


if __name__ == "__main__":
    main()
