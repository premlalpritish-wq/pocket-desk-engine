"""Catalyst & Regime Agent: detects anomalies and generates strictly citation-grounded summaries."""

from __future__ import annotations

import math
from typing import Any

import httpx

from pocket_desk.config import Settings
from pocket_desk.db.models import OhlcvBar, OptionsVolSnapshot, SecCatalystFiling

from .schemas import (
    CatalystRegimeReport,
    CitationGroundingError,
    GroundedCitation,
    RegimeLabel,
    verify_zero_hallucinated_numbers,
)


class CatalystRegimeAgent:
    """Detects volume/volatility regime shifts and grounds filing catalysts to source citations."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings

    @staticmethod
    def _compute_metrics(
        bars: list[OhlcvBar],
        vol_snap: OptionsVolSnapshot | None,
        rolling_row: dict[str, Any] | None,
    ) -> dict[str, float]:
        closes = [float(b.close) for b in bars]
        vols = [float(b.volume) for b in bars]
        vwaps = [float(b.vwap_bar) for b in bars]

        latest_close = closes[-1]
        window_20_vols = vols[-20:]
        window_20_vwaps = vwaps[-20:]
        vol_sum = sum(window_20_vols)
        rolling_vwap = (
            float(rolling_row["rolling_vwap_20"])
            if rolling_row is not None
            else (
                sum(w * v for w, v in zip(window_20_vwaps, window_20_vols, strict=True)) / vol_sum
                if vol_sum > 0
                else latest_close
            )
        )
        if rolling_row is not None:
            vol_z = float(rolling_row["volume_zscore_20"])
            realized_vol = float(rolling_row["realized_vol_annualized"])
        else:
            mean_v = sum(window_20_vols) / max(1, len(window_20_vols))
            if len(window_20_vols) >= 2:
                var_v = sum((v - mean_v) ** 2 for v in window_20_vols) / (len(window_20_vols) - 1)
                std_v = math.sqrt(max(var_v, 0.0))
            else:
                std_v = 0.0
            vol_z = ((vols[-1] - mean_v) / std_v) if std_v > 1e-9 else 0.0
            log_rets = [
                math.log(closes[i] / closes[i - 1])
                for i in range(max(1, len(closes) - 20), len(closes))
                if closes[i] > 0 and closes[i - 1] > 0
            ]
            if len(log_rets) >= 2:
                m_r = sum(log_rets) / len(log_rets)
                v_r = sum((r - m_r) ** 2 for r in log_rets) / (len(log_rets) - 1)
                realized_vol = math.sqrt(max(v_r, 0.0)) * math.sqrt(252.0 * 78.0)
            else:
                realized_vol = 0.18

        implied_vol = float(vol_snap.atm_iv) if vol_snap is not None else max(0.16, realized_vol)
        iv_rv_spread = implied_vol - realized_vol

        recent_closes = closes[-20:]
        mean_p = sum(recent_closes) / len(recent_closes)
        if len(recent_closes) >= 2:
            var_p = sum((p - mean_p) ** 2 for p in recent_closes) / (len(recent_closes) - 1)
            std_p = math.sqrt(max(var_p, 0.0))
        else:
            std_p = 0.0
        price_z = ((latest_close - rolling_vwap) / std_p) if std_p > 1e-9 else 0.0

        return {
            "latest_close": round(latest_close, 4),
            "rolling_vwap": round(rolling_vwap, 4),
            "volume_zscore": round(vol_z, 3),
            "price_zscore": round(price_z, 3),
            "realized_vol": round(realized_vol, 4),
            "implied_vol": round(implied_vol, 4),
            "iv_rv_spread": round(iv_rv_spread, 4),
        }

    @staticmethod
    def _classify_regime(metrics: dict[str, float]) -> tuple[RegimeLabel, bool]:
        vol_anomaly = abs(metrics["volume_zscore"]) >= 1.5
        if metrics["realized_vol"] >= 0.40 or abs(metrics["iv_rv_spread"]) >= 0.12:
            return RegimeLabel.VOL_EXPANSION, vol_anomaly
        if vol_anomaly and abs(metrics["price_zscore"]) >= 1.4:
            return RegimeLabel.TREND_BREAKOUT, True
        if abs(metrics["price_zscore"]) >= 1.45:
            return RegimeLabel.MEAN_REVERTING, vol_anomaly
        return RegimeLabel.QUIET_NORMAL, vol_anomaly

    async def _optional_llm_polish(
        self,
        baseline_summary: str,
        citations: list[GroundedCitation],
    ) -> str:
        """Optionally polish summary via OpenAI API while enforcing strict numeric grounding."""
        if self.settings is None or not self.settings.openai_api_key:
            return baseline_summary

        facts_blob = "\n".join(
            f"- {c.metric_name}: {c.value} {c.unit} (ref: {c.reference})" for c in citations
        )
        prompt = (
            "Rewrite this two-sentence market regime note crisply for a portfolio manager. "
            "Use ONLY the exact numbers in the facts list below. Do not invent any number.\n"
            f"Facts:\n{facts_blob}\nDraft:\n{baseline_summary}"
        )
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
                    json={
                        "model": self.settings.openai_model,
                        "temperature": 0.0,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                )
                resp.raise_for_status()
                candidate = str(resp.json()["choices"][0]["message"]["content"]).strip()
                verify_zero_hallucinated_numbers(candidate, citations)
                return candidate
        except (Exception, CitationGroundingError):
            return baseline_summary

    async def analyze(
        self,
        *,
        ticker: str,
        bars: list[OhlcvBar],
        vol_snap: OptionsVolSnapshot | None,
        filings: list[SecCatalystFiling],
        rolling_row: dict[str, Any] | None = None,
    ) -> CatalystRegimeReport:
        """Analyze bar, volatility, and SEC filing inputs into a grounded CatalystRegimeReport."""
        if not bars:
            raise ValueError(f"Cannot analyze {ticker} with empty OHLCV bars")

        metrics = self._compute_metrics(bars, vol_snap, rolling_row)
        regime, vol_anomaly = self._classify_regime(metrics)
        latest_bar = bars[-1]

        citations: list[GroundedCitation] = [
            GroundedCitation(
                citation_id=f"{ticker}-CLOSE",
                source_type="market_bar",
                metric_name="latest_close",
                value=metrics["latest_close"],
                unit="USD",
                reference=f"{latest_bar.source_provider}@{latest_bar.ts.isoformat()}",
            ),
            GroundedCitation(
                citation_id=f"{ticker}-VWAP",
                source_type="market_bar",
                metric_name="rolling_vwap",
                value=metrics["rolling_vwap"],
                unit="USD",
                reference=f"rolling_vwap_20@{latest_bar.ts.isoformat()}",
            ),
            GroundedCitation(
                citation_id=f"{ticker}-VOLZ",
                source_type="market_bar",
                metric_name="volume_zscore",
                value=metrics["volume_zscore"],
                unit="sigma",
                reference=f"volume={latest_bar.volume:.0f}",
            ),
            GroundedCitation(
                citation_id=f"{ticker}-RV",
                source_type="volatility_snapshot",
                metric_name="realized_vol",
                value=round(metrics["realized_vol"] * 100.0, 2),
                unit="pct",
                reference="20-bar annualized log-return vol",
            ),
            GroundedCitation(
                citation_id=f"{ticker}-IV",
                source_type="volatility_snapshot",
                metric_name="implied_vol",
                value=round(metrics["implied_vol"] * 100.0, 2),
                unit="pct",
                reference=vol_snap.source_provider if vol_snap else "rv_fallback",
                url=vol_snap.source_url if vol_snap else "",
            ),
        ]

        filing_clause = "No recent SEC 8-K/10-Q/10-K filings indexed."
        if filings:
            top = filings[0]
            filed_date = top.filed_at.strftime("%Y-%m-%d")
            citations.append(
                GroundedCitation(
                    citation_id=f"{ticker}-SEC-1",
                    source_type="sec_filing",
                    metric_name=f"sec_{top.form_type}",
                    value=None,
                    unit="",
                    reference=top.accession_number,
                    url=top.source_url,
                )
            )
            filing_clause = (
                f"Latest SEC filing: Form {top.form_type} filed {filed_date} "
                f"(accession {top.accession_number})."
            )

        anomaly_note = (
            f"Volume anomaly detected at {metrics['volume_zscore']:.2f} sigma"
            if vol_anomaly
            else f"Volume balanced at {metrics['volume_zscore']:.2f} sigma"
        )
        baseline_summary = (
            f"{ticker} classified in {regime.value}: last close {metrics['latest_close']:.2f} "
            f"vs rolling VWAP {metrics['rolling_vwap']:.2f}. {anomaly_note}; "
            f"realized vol {metrics['realized_vol'] * 100.0:.2f}% vs implied vol "
            f"{metrics['implied_vol'] * 100.0:.2f}%. {filing_clause}"
        )

        # Enforce zero hallucinated numbers deterministically before returning
        verify_zero_hallucinated_numbers(baseline_summary, citations)
        final_summary = await self._optional_llm_polish(baseline_summary, citations)
        verify_zero_hallucinated_numbers(final_summary, citations)

        prompt_payload = {
            "ticker": ticker,
            "bar_count": len(bars),
            "latest_bar_ts": latest_bar.ts.isoformat(),
            "metrics": metrics,
            "filing_count": len(filings),
        }

        return CatalystRegimeReport(
            ticker=ticker,
            regime=regime,
            volume_anomaly=vol_anomaly,
            volume_zscore=metrics["volume_zscore"],
            realized_vol=metrics["realized_vol"],
            implied_vol=metrics["implied_vol"],
            iv_rv_spread=metrics["iv_rv_spread"],
            latest_close=metrics["latest_close"],
            rolling_vwap=metrics["rolling_vwap"],
            summary_text=final_summary,
            citations=citations,
            prompt_payload=prompt_payload,
        )
