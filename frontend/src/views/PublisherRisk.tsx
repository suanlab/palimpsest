import { useEffect, useState } from "react";
import {
  fetchPublisherRiskScores,
  fetchCitationCartels,
  type PublisherRiskResponse,
  type PublisherRiskRow,
  type CitationCartelResponse,
} from "../api/graphApi";

function riskColor(risk: number): string {
  if (risk >= 0.75) return "#ff4757";
  if (risk >= 0.4) return "#ffa502";
  if (risk >= 0.15) return "#f6c744";
  return "#2ed573";
}

function riskLabel(risk: number): string {
  if (risk >= 0.75) return "Critical";
  if (risk >= 0.4) return "Elevated";
  if (risk >= 0.15) return "Watch";
  return "Low";
}

function MetricPill({ label, value }: { label: string; value: string }) {
  return (
    <div className="bg-[#0d1b2a] border border-[#2a2a4a] rounded-lg px-4 py-3">
      <p className="font-[Outfit] text-[11px] uppercase tracking-wider text-gray-500">
        {label}
      </p>
      <p className="font-[JetBrains_Mono] text-lg font-bold text-white mt-0.5">
        {value}
      </p>
    </div>
  );
}

function RiskBar({ row }: { row: PublisherRiskRow }) {
  const pct = Math.round(row.risk_avg * 100);
  const color = riskColor(row.risk_avg);
  return (
    <div className="flex items-center gap-3">
      <span
        className="font-[Outfit] text-xs text-gray-300 w-56 truncate shrink-0"
        title={row.publisher}
      >
        {row.publisher}
      </span>
      <div className="flex-1 bg-[#0d1b2a] rounded-full h-3 overflow-hidden border border-[#2a2a4a]/50">
        <div
          className="h-full rounded-full transition-all duration-700"
          style={{ width: `${Math.max(pct, 1)}%`, backgroundColor: color }}
        />
      </div>
      <span
        className="font-[JetBrains_Mono] text-[11px] w-12 text-right shrink-0"
        style={{ color }}
      >
        {(row.risk_avg * 100).toFixed(1)}
      </span>
      <span
        className="font-[Outfit] text-[10px] uppercase tracking-wide w-16 text-right shrink-0"
        style={{ color }}
      >
        {riskLabel(row.risk_avg)}
      </span>
    </div>
  );
}

export function PublisherRisk() {
  const [risk, setRisk] = useState<PublisherRiskResponse | null>(null);
  const [cartels, setCartels] = useState<CitationCartelResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      fetchPublisherRiskScores(controller.signal),
      fetchCitationCartels(controller.signal),
    ])
      .then(([r, c]) => {
        setRisk(r);
        setCartels(c);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Failed to load data");
          setLoading(false);
        }
      });
    return () => controller.abort();
  }, []);

  if (loading) {
    return (
      <div className="flex-1 flex items-center justify-center">
        <div className="w-10 h-10 border-2 border-[#ffa502]/30 border-t-[#ffa502] rounded-full animate-spin" />
      </div>
    );
  }

  if (error || !risk) {
    return (
      <div className="flex-1 flex items-center justify-center">
        <p className="font-[Outfit] text-sm text-gray-400">
          {error ?? "No data available"}
        </p>
      </div>
    );
  }

  return (
    <div className="flex-1 overflow-y-auto p-8">
      <div className="max-w-5xl mx-auto">
        <div className="mb-6">
          <h1 className="font-[Outfit] text-2xl font-bold text-white tracking-tight">
            Publisher Risk — Paper-Mill Early Warning
          </h1>
          <p className="font-[Outfit] text-sm text-gray-500 mt-1">
            Forward {risk.definitions.event.includes("retraction") ? "2025" : ""} risk
            of a mass-retraction event, from a classifier trained on{" "}
            {risk.definitions.train_window[0]}–{risk.definitions.train_window[1]}{" "}
            publisher-years and tested on {risk.definitions.test_window[0]}–
            {risk.definitions.test_window[1]}. Track 3 follow-up F2.
          </p>
        </div>

        {/* Model metrics */}
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-8">
          <MetricPill
            label="Hold-out ROC-AUC (LR)"
            value={risk.lr_test_roc_auc.toFixed(3)}
          />
          <MetricPill
            label="Hold-out ROC-AUC (GB)"
            value={risk.gb_test_roc_auc.toFixed(3)}
          />
          <MetricPill
            label="Publishers Evaluated"
            value={String(risk.n_publishers_evaluated)}
          />
          <MetricPill
            label="Hold-out Events"
            value={String(risk.n_test_events)}
          />
        </div>

        {/* Risk ranking */}
        <div className="bg-[#16213e] border border-[#2a2a4a] rounded-xl p-6 mb-6">
          <div className="flex items-center justify-between mb-5">
            <h2 className="font-[Outfit] text-base font-semibold text-gray-300">
              Forward 2025 Risk Ranking
            </h2>
            <div className="flex items-center gap-3 text-[10px] font-[Outfit] uppercase tracking-wide">
              <span className="flex items-center gap-1 text-[#ff4757]">
                <span className="w-2 h-2 rounded-full bg-[#ff4757]" />
                Critical
              </span>
              <span className="flex items-center gap-1 text-[#ffa502]">
                <span className="w-2 h-2 rounded-full bg-[#ffa502]" />
                Elevated
              </span>
              <span className="flex items-center gap-1 text-[#2ed573]">
                <span className="w-2 h-2 rounded-full bg-[#2ed573]" />
                Low
              </span>
            </div>
          </div>
          <div className="space-y-2.5">
            {risk.top_15_risk_2025.map((row) => (
              <RiskBar key={row.publisher} row={row} />
            ))}
          </div>
          <p className="font-[Outfit] text-[11px] text-gray-600 mt-4">
            Score = mean of logistic-regression and gradient-boosting model
            probabilities. Established mega-publishers (Elsevier, Wiley, Springer)
            saturate the model on cumulative retraction volume; the actionable
            signal is fast-rising open-access outlets in the Elevated band.
          </p>
        </div>

        {/* Cartel signature */}
        {cartels && (
          <div className="bg-[#16213e] border border-[#2a2a4a] rounded-xl p-6 mb-6">
            <h2 className="font-[Outfit] text-base font-semibold text-gray-300 mb-4">
              Citation Cartel Signature (Hindawi) — Track 3 follow-up F1
            </h2>
            <div className="grid grid-cols-2 md:grid-cols-3 gap-3 mb-4">
              <MetricPill
                label="Mill / Non-mill Density"
                value={`${cartels.density_ratio_mill_to_nonmill.toFixed(2)}×`}
              />
              <MetricPill
                label="Mill Cartels (≥5 nodes)"
                value={String(cartels.n_cartels_mill)}
              />
              <MetricPill
                label="Non-mill Cartels"
                value={String(cartels.n_cartels_nonmill)}
              />
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left">
                <thead>
                  <tr className="font-[Outfit] text-[10px] uppercase tracking-wider text-gray-500">
                    <th className="pb-2 pr-4">Community</th>
                    <th className="pb-2 pr-4">Size</th>
                    <th className="pb-2 pr-4">Density</th>
                    <th className="pb-2">Edges</th>
                  </tr>
                </thead>
                <tbody className="font-[JetBrains_Mono] text-xs text-gray-300">
                  {cartels.cartels_mill_top10.slice(0, 6).map((c) => (
                    <tr key={c.community_id} className="border-t border-[#2a2a4a]/40">
                      <td className="py-1.5 pr-4">#{c.community_id}</td>
                      <td className="py-1.5 pr-4">{c.size}</td>
                      <td className="py-1.5 pr-4">{c.density.toFixed(3)}</td>
                      <td className="py-1.5">{c.edges}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="font-[Outfit] text-[11px] text-gray-600 mt-4 leading-relaxed">
              {cartels.interpretation}
            </p>
          </div>
        )}

        <p className="font-[Outfit] text-[11px] text-gray-600 leading-relaxed">
          {risk.interpretation}
        </p>
      </div>
    </div>
  );
}
