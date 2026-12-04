"""Quantitative Signal Agent: computes Z-score, momentum breakout, and IV-RV spread edge."""

from __future__ import annotations

import math

from pocket_desk.db.models import OhlcvBar

from .schemas import CatalystRegimeReport, RegimeLabel, TradeProposal


class QuantSignalAgent:
    """Computes statistical edge and produces a structured Pydantic TradeProposal."""

    @staticmethod
    def _compute_atr(bars: list[OhlcvBar], window: int = 14) -> float:
        recent = bars[-(window + 1) :]
        if len(recent) < 2:
            last = bars[-1]
            return max(last.close * 0.005, abs(last.high - last.low), 0.05)
        trs: list[float] = []
        for idx in range(1, len(recent)):
            curr = recent[idx]
            prev_c = recent[idx - 1].close
            tr = max(
                curr.high - curr.low,
                abs(curr.high - prev_c),
                abs(curr.low - prev_c),
            )
            trs.append(tr)
        return max(sum(trs) / len(trs), bars[-1].close * 0.0035, 0.05)

    @staticmethod
    def _compute_price_zscore(bars: list[OhlcvBar], rolling_vwap: float) -> float:
        closes = [float(b.close) for b in bars[-20:]]
        mean_c = sum(closes) / len(closes)
        if len(closes) < 2:
            return 0.0
        var_c = sum((c - mean_c) ** 2 for c in closes) / (len(closes) - 1)
        std_c = math.sqrt(max(var_c, 0.0))
        if std_c < 1e-9:
            return 0.0
        return (closes[-1] - rolling_vwap) / std_c

    def evaluate(
        self,
        *,
        bars: list[OhlcvBar],
        catalyst: CatalystRegimeReport,
    ) -> TradeProposal:
        """Compute statistical signal and return a TradeProposal."""
        if len(bars) < 5:
            last_close = float(bars[-1].close)
            return TradeProposal(
                ticker=catalyst.ticker,
                side="HOLD",
                strategy="NONE",
                entry_price=round(last_close, 4),
                stop_loss=round(last_close * 0.99, 4),
                take_profit=round(last_close * 1.01, 4),
                confidence=0.35,
                win_prob_est=0.50,
                reward_risk_ratio=1.0,
                price_zscore=0.0,
                iv_rv_spread=catalyst.iv_rv_spread,
                rationale="Insufficient bar history (<5 bars) for statistical edge.",
            )

        entry = round(float(bars[-1].close), 4)
        atr = self._compute_atr(bars)
        price_z = round(self._compute_price_zscore(bars, catalyst.rolling_vwap), 3)

        prior_window = bars[-21:-1] if len(bars) >= 21 else bars[:-1]
        prior_high = max(float(b.high) for b in prior_window)
        prior_low = min(float(b.low) for b in prior_window)

        # 1. Momentum breakout when volume anomaly confirms a 20-bar range break
        if catalyst.volume_zscore >= 1.35 and entry > prior_high:
            stop_loss = round(max(0.01, entry - max(1.4 * atr, entry * 0.004)), 4)
            risk_dist = entry - stop_loss
            take_profit = round(entry + 2.1 * risk_dist, 4)
            conf = round(min(0.84, 0.56 + 0.06 * min(catalyst.volume_zscore, 3.0)), 3)
            win_p = round(min(0.64, 0.51 + 0.03 * min(catalyst.volume_zscore, 3.0)), 3)
            return TradeProposal(
                ticker=catalyst.ticker,
                side="BUY",
                strategy="MOMENTUM_BREAKOUT",
                entry_price=entry,
                stop_loss=stop_loss,
                take_profit=take_profit,
                confidence=conf,
                win_prob_est=win_p,
                reward_risk_ratio=round((take_profit - entry) / risk_dist, 3),
                price_zscore=price_z,
                iv_rv_spread=catalyst.iv_rv_spread,
                rationale=(
                    f"Upside range breakout above {prior_high:.2f} with "
                    f"volume Z={catalyst.volume_zscore:.2f} in {catalyst.regime.value}."
                ),
            )

        if catalyst.volume_zscore >= 1.35 and entry < prior_low:
            stop_loss = round(entry + max(1.4 * atr, entry * 0.004), 4)
            risk_dist = stop_loss - entry
            take_profit = round(max(0.01, entry - 2.1 * risk_dist), 4)
            conf = round(min(0.84, 0.56 + 0.06 * min(catalyst.volume_zscore, 3.0)), 3)
            win_p = round(min(0.64, 0.51 + 0.03 * min(catalyst.volume_zscore, 3.0)), 3)
            return TradeProposal(
                ticker=catalyst.ticker,
                side="SELL",
                strategy="MOMENTUM_BREAKOUT",
                entry_price=entry,
                stop_loss=stop_loss,
                take_profit=take_profit,
                confidence=conf,
                win_prob_est=win_p,
                reward_risk_ratio=round((entry - take_profit) / risk_dist, 3),
                price_zscore=price_z,
                iv_rv_spread=catalyst.iv_rv_spread,
                rationale=(
                    f"Downside range breakdown below {prior_low:.2f} with "
                    f"volume Z={catalyst.volume_zscore:.2f} in {catalyst.regime.value}."
                ),
            )

        # 2. Z-score mean reversion toward session VWAP
        if abs(price_z) >= 1.40 and catalyst.regime != RegimeLabel.VOL_EXPANSION:
            side = "BUY" if price_z < 0 else "SELL"
            risk_dist = max(1.35 * atr, entry * 0.0045)
            target_dist = max(abs(catalyst.rolling_vwap - entry), 1.85 * risk_dist)
            if side == "BUY":
                stop_loss = round(max(0.01, entry - risk_dist), 4)
                take_profit = round(entry + target_dist, 4)
            else:
                stop_loss = round(entry + risk_dist, 4)
                take_profit = round(max(0.01, entry - target_dist), 4)
            iv_bonus = 0.04 if catalyst.iv_rv_spread > 0.04 else 0.0
            conf = round(min(0.82, 0.54 + 0.05 * min(abs(price_z), 3.0) + iv_bonus), 3)
            win_p = round(min(0.63, 0.50 + 0.03 * min(abs(price_z), 3.0)), 3)
            return TradeProposal(
                ticker=catalyst.ticker,
                side=side,
                strategy="ZSCORE_MEAN_REVERSION",
                entry_price=entry,
                stop_loss=stop_loss,
                take_profit=take_profit,
                confidence=conf,
                win_prob_est=win_p,
                reward_risk_ratio=round(target_dist / risk_dist, 3),
                price_zscore=price_z,
                iv_rv_spread=catalyst.iv_rv_spread,
                rationale=(
                    f"VWAP deviation Z={price_z:.2f} fading toward {catalyst.rolling_vwap:.2f} "
                    f"(IV-RV spread {catalyst.iv_rv_spread * 100.0:+.1f} vol pts)."
                ),
            )

        # 3. Implied vs. realized volatility dispersion edge
        if catalyst.iv_rv_spread >= 0.06 and abs(price_z) >= 0.90:
            side = "BUY" if price_z < 0 else "SELL"
            risk_dist = max(1.5 * atr, entry * 0.005)
            target_dist = 1.9 * risk_dist
            if side == "BUY":
                stop_loss = round(max(0.01, entry - risk_dist), 4)
                take_profit = round(entry + target_dist, 4)
            else:
                stop_loss = round(entry + risk_dist, 4)
                take_profit = round(max(0.01, entry - target_dist), 4)
            return TradeProposal(
                ticker=catalyst.ticker,
                side=side,
                strategy="IV_RV_DISPERSION",
                entry_price=entry,
                stop_loss=stop_loss,
                take_profit=take_profit,
                confidence=0.61,
                win_prob_est=0.55,
                reward_risk_ratio=round(target_dist / risk_dist, 3),
                price_zscore=price_z,
                iv_rv_spread=catalyst.iv_rv_spread,
                rationale=(
                    f"Implied vol exceeds realized vol by "
                    f"{catalyst.iv_rv_spread * 100.0:.1f} vol pts at VWAP Z={price_z:.2f}."
                ),
            )

        return TradeProposal(
            ticker=catalyst.ticker,
            side="HOLD",
            strategy="NONE",
            entry_price=entry,
            stop_loss=round(max(0.01, entry - atr), 4),
            take_profit=round(entry + 1.5 * atr, 4),
            confidence=0.42,
            win_prob_est=0.49,
            reward_risk_ratio=1.5,
            price_zscore=price_z,
            iv_rv_spread=catalyst.iv_rv_spread,
            rationale=(
                f"No actionable statistical edge (price Z={price_z:.2f}, "
                f"volume Z={catalyst.volume_zscore:.2f})."
            ),
        )
