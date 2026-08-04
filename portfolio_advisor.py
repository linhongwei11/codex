#!/usr/bin/env python3
"""
Daily portfolio advisor for A-share ETFs/stocks.

Usage:
  python3 portfolio_advisor.py
  python3 portfolio_advisor.py --holdings holdings.csv --out reports

The script fetches latest A-share ETF/stock prices when possible, calculates
portfolio weights and target gaps, then emits a concrete rebalance suggestion.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple


TOTAL_CAPITAL = 500_000.0
MIN_CASH = 45_000.0
MAX_NORMAL_CASH = 75_000.0


@dataclass
class Holding:
    code: str
    name: str
    asset_type: str
    quantity: float
    cost_price: float
    last_value: float
    target_amount: float
    priority: str
    notes: str


@dataclass
class Quote:
    price: Optional[float]
    source: str
    premium_rate: Optional[float] = None
    change_pct: Optional[float] = None


@dataclass
class Metric:
    code: str
    name: str
    asset_type: str
    price: Optional[float]
    market_value: float
    cost_value: float
    pnl: float
    pnl_rate: Optional[float]
    weight: float
    target_amount: float
    target_gap: float
    premium_rate: Optional[float]
    action: str
    suggest_amount: float
    reason: str
    quote_source: str


def to_float(value: str, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except ValueError:
        return default


def read_holdings(path: Path) -> List[Holding]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    holdings = []
    for row in rows:
        holdings.append(
            Holding(
                code=row["code"].strip(),
                name=row["name"].strip(),
                asset_type=row["asset_type"].strip(),
                quantity=to_float(row.get("quantity", "0")),
                cost_price=to_float(row.get("cost_price", "0")),
                last_value=to_float(row.get("last_value", "0")),
                target_amount=to_float(row.get("target_amount", "0")),
                priority=row.get("priority", "").strip(),
                notes=row.get("notes", "").strip(),
            )
        )
    return holdings


def try_import_akshare():
    try:
        import akshare as ak  # type: ignore

        return ak
    except Exception:
        return None


def load_quotes(codes: Iterable[str]) -> Dict[str, Quote]:
    codes = [c for c in codes if c != "CASH"]
    quotes: Dict[str, Quote] = {}
    ak = try_import_akshare()
    if ak is None:
        return quotes

    # ETF spot is usually reliable and includes premium/discount data.
    try:
        etf_spot = ak.fund_etf_spot_em()
        for _, row in etf_spot.iterrows():
            code = str(row.get("代码", "")).strip()
            if code in codes:
                discount = safe_num(row.get("基金折价率"))
                # Eastmoney returns percentage points. Its "discount rate" is
                # usually negative when premium exists, so -(-0.83) / 100 = 0.83%.
                premium = -discount / 100 if discount is not None else None
                quotes[code] = Quote(
                    price=safe_num(row.get("最新价")),
                    premium_rate=premium,
                    change_pct=safe_num(row.get("涨跌幅")),
                    source="fund_etf_spot_em",
                )
    except Exception:
        pass

    # Last close fallback for any failed spot quote. We intentionally avoid
    # stock_zh_a_spot_em here because it downloads the whole A-share market and
    # is slow for a small personal portfolio.
    for code in [c for c in codes if c not in quotes]:
        q = fetch_latest_close(ak, code)
        if q.price is not None:
            quotes[code] = q
    return quotes


def safe_num(value) -> Optional[float]:
    try:
        if value is None:
            return None
        x = float(value)
        if math.isnan(x) or math.isinf(x):
            return None
        return x
    except Exception:
        return None


def fetch_latest_close(ak, code: str) -> Quote:
    try:
        if code.startswith(("1", "5")) and not code.startswith(("600", "601", "603", "688")):
            df = ak.fund_etf_hist_em(
                symbol=code,
                period="daily",
                start_date="20240101",
                end_date=dt.date.today().strftime("%Y%m%d"),
                adjust="",
            )
        else:
            df = ak.stock_zh_a_hist(
                symbol=code,
                period="daily",
                start_date="20240101",
                end_date=dt.date.today().strftime("%Y%m%d"),
                adjust="",
            )
        if df is not None and not df.empty:
            return Quote(price=safe_num(df.iloc[-1]["收盘"]), source="latest_daily_close")
    except Exception:
        pass
    return Quote(price=None, source="unavailable")


def recent_drawdown(code: str, days: int = 60) -> Optional[float]:
    ak = try_import_akshare()
    if ak is None or code == "CASH":
        return None
    start = (dt.date.today() - dt.timedelta(days=days * 2)).strftime("%Y%m%d")
    end = dt.date.today().strftime("%Y%m%d")
    try:
        if code.startswith(("1", "5")) and not code.startswith(("600", "601", "603", "688")):
            df = ak.fund_etf_hist_em(symbol=code, period="daily", start_date=start, end_date=end, adjust="")
        else:
            df = ak.stock_zh_a_hist(symbol=code, period="daily", start_date=start, end_date=end, adjust="")
        if df is None or df.empty:
            return None
        close = [float(x) for x in df["收盘"].tail(days).tolist()]
        high = max(close)
        last = close[-1]
        return last / high - 1.0
    except Exception:
        return None


def calculate_metrics(holdings: List[Holding], quotes: Dict[str, Quote]) -> List[Metric]:
    raw = []
    for h in holdings:
        quote = quotes.get(h.code, Quote(price=None, source="cash" if h.code == "CASH" else "csv_fallback"))
        if h.code == "CASH":
            price = h.cost_price
            value = h.last_value
            cost_value = h.last_value
        elif quote.price is not None and h.quantity > 0:
            price = quote.price
            value = quote.price * h.quantity
            cost_value = h.cost_price * h.quantity
        else:
            price = None
            value = h.last_value
            cost_value = h.cost_price * h.quantity if h.quantity > 0 else h.last_value
        pnl = value - cost_value
        pnl_rate = pnl / cost_value if cost_value > 0 and h.code != "CASH" else None
        raw.append((h, quote, price, value, cost_value, pnl, pnl_rate))

    total_value = sum(x[3] for x in raw)
    metrics = []
    for h, quote, price, value, cost_value, pnl, pnl_rate in raw:
        action, amount, reason = suggest_action(h, value, pnl_rate, quote)
        metrics.append(
            Metric(
                code=h.code,
                name=h.name,
                asset_type=h.asset_type,
                price=price,
                market_value=value,
                cost_value=cost_value,
                pnl=pnl,
                pnl_rate=pnl_rate,
                weight=value / total_value if total_value else 0.0,
                target_amount=h.target_amount,
                target_gap=h.target_amount - value,
                premium_rate=quote.premium_rate,
                action=action,
                suggest_amount=amount,
                reason=reason,
                quote_source=quote.source,
            )
        )
    return metrics


def suggest_action(h: Holding, value: float, pnl_rate: Optional[float], quote: Quote) -> Tuple[str, float, str]:
    gap = h.target_amount - value
    premium = quote.premium_rate

    if h.code == "CASH":
        if value < MIN_CASH:
            return "提高现金", MIN_CASH - value, "现金低于最低安全垫"
        if value > MAX_NORMAL_CASH:
            return "可用于分批配置", min(value - MIN_CASH, 20_000), "现金较多，按触发规则分批投入"
        return "持有", 0, "现金处于合理区间"

    if h.asset_type == "bank_abc":
        if pnl_rate is not None and pnl_rate >= -0.005 and value > h.target_amount:
            return "减仓", min(value - h.target_amount, 10_000), "农业银行亏损收窄到-0.5%以内，按计划优先降银行集中度"
        return "不补仓", 0, "农业银行目标仓位低于当前，等待反弹或相对走弱触发减仓"

    if h.asset_type == "bank_cmb":
        if pnl_rate is not None and pnl_rate >= -0.01 and value > h.target_amount:
            return "减仓", min(value - h.target_amount, 5_000), "招商银行亏损收窄到-1%以内，逐步降到目标"
        return "不补仓", 0, "招商银行保留质量仓，但银行总仓已偏高"

    if h.asset_type == "dividend":
        if pnl_rate is not None:
            if pnl_rate >= -0.01 and value > h.target_amount:
                return "减仓", min(value - h.target_amount, 5_000), "红利300亏损收窄到-1%以内，降到目标"
            if pnl_rate <= -0.08 and value < h.target_amount and bank_exposure_ok_placeholder():
                return "小额补仓", min(gap, 5_000), "红利300深跌且低于目标，可小额补"
        return "不补仓", 0, "红利、银行、电力风格重叠，当前先不补"

    if h.asset_type == "sp500":
        dd = recent_drawdown(h.code, 60)
        if gap <= 0:
            return "持有", 0, "已达到或超过目标"
        if dd is not None:
            if dd <= -0.08:
                return "加仓", min(gap, 30_000), f"近60日回撤{dd:.1%}，触发8%级别加仓"
            if dd <= -0.05:
                return "加仓", min(gap, 20_000), f"近60日回撤{dd:.1%}，触发5%级别加仓"
            if dd <= -0.03:
                return "加仓", min(gap, 12_000), f"近60日回撤{dd:.1%}，触发3%级别加仓"
            if dd <= -0.02:
                return "加仓", min(gap, 8_000), f"近60日回撤{dd:.1%}，触发2%级别加仓"
            if dd <= -0.01:
                return "加仓", min(gap, 5_000), f"近60日回撤{dd:.1%}，触发1%级别加仓"
        return "月定投", min(gap, 8_000), "标普为核心仓；未出现明显回调时只小额定投"

    if h.asset_type == "nasdaq":
        if premium is not None and premium > 0.03:
            return "可小减/不买", min(value - h.target_amount, 5_000) if value > h.target_amount else 0, "纳指ETF溢价超过3%，停止买入"
        if premium is not None and premium > 0.01:
            return "暂停买入", 0, "纳指ETF溢价超过1%"
        dd = recent_drawdown(h.code, 60)
        if gap > 0 and dd is not None and dd <= -0.08:
            return "加仓", min(gap, 10_000), f"纳指近60日回撤{dd:.1%}且溢价可接受"
        if gap > 0 and dd is not None and dd <= -0.03:
            return "小额加仓", min(gap, 5_000), f"纳指近60日回撤{dd:.1%}且溢价可接受"
        return "持有", 0, "纳指只在低溢价和回调/强势确认时加"

    if h.asset_type == "gold":
        if gap <= 0:
            return "持有", 0, "黄金已达到目标"
        dd = recent_drawdown(h.code, 60) if h.quantity > 0 else None
        if value == 0:
            return "建仓", min(gap, 15_000), "当前无黄金，对冲仓先建1万-1.5万"
        if dd is not None and dd <= -0.06:
            return "加仓", min(gap, 10_000), f"黄金近60日回撤{dd:.1%}，触发第二档"
        if dd is not None and dd <= -0.03:
            return "加仓", min(gap, 10_000), f"黄金近60日回撤{dd:.1%}，触发第一档"
        return "小额定投", min(gap, 5_000), "黄金作为对冲仓，分批补齐"

    if h.asset_type == "a_share_broad":
        if gap > 20_000:
            return "加仓", 10_000, "A股宽基严重低配，替代部分银行/红利单一风险"
        if gap > 0:
            return "小额加仓", min(gap, 5_000), "继续补齐A股宽基目标"
        return "持有", 0, "达到目标"

    if gap > 5_000:
        return "观察加仓", min(gap, 5_000), "低于目标"
    if gap < -5_000:
        return "观察减仓", min(-gap, 5_000), "高于目标"
    return "持有", 0, "接近目标"


def bank_exposure_ok_placeholder() -> bool:
    # Conservative default: until banks are reduced, do not add dividend exposure.
    return False


def pct(x: Optional[float]) -> str:
    if x is None:
        return ""
    return f"{x * 100:.2f}%"


def money(x: float) -> str:
    return f"{x:,.2f}"


def write_csv(metrics: List[Metric], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "code",
        "name",
        "asset_type",
        "price",
        "market_value",
        "pnl",
        "pnl_rate",
        "weight",
        "target_amount",
        "target_gap",
        "premium_rate",
        "action",
        "suggest_amount",
        "reason",
        "quote_source",
    ]
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for m in metrics:
            writer.writerow(
                {
                    "code": m.code,
                    "name": m.name,
                    "asset_type": m.asset_type,
                    "price": "" if m.price is None else f"{m.price:.4f}",
                    "market_value": f"{m.market_value:.2f}",
                    "pnl": f"{m.pnl:.2f}",
                    "pnl_rate": "" if m.pnl_rate is None else f"{m.pnl_rate:.4%}",
                    "weight": f"{m.weight:.4%}",
                    "target_amount": f"{m.target_amount:.2f}",
                    "target_gap": f"{m.target_gap:.2f}",
                    "premium_rate": "" if m.premium_rate is None else f"{m.premium_rate:.4%}",
                    "action": m.action,
                    "suggest_amount": f"{m.suggest_amount:.2f}",
                    "reason": m.reason,
                    "quote_source": m.quote_source,
                }
            )


def write_markdown(metrics: List[Metric], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = sum(m.market_value for m in metrics)
    lines = [
        f"# Portfolio Daily Report",
        "",
        f"- Generated: {now}",
        f"- Total market value: {money(total)}",
        f"- Target total capital: {money(TOTAL_CAPITAL)}",
        "",
        "| 代码 | 名称 | 市值 | 盈亏率 | 仓位 | 目标差额 | 溢价率 | 今日动作 | 建议金额 | 原因 |",
        "|---|---|---:|---:|---:|---:|---:|---|---:|---|",
    ]
    for m in metrics:
        lines.append(
            "| {code} | {name} | {value} | {pnl_rate} | {weight} | {gap} | {premium} | {action} | {amount} | {reason} |".format(
                code=m.code,
                name=m.name,
                value=money(m.market_value),
                pnl_rate=pct(m.pnl_rate),
                weight=pct(m.weight),
                gap=money(m.target_gap),
                premium=pct(m.premium_rate),
                action=m.action,
                amount=money(m.suggest_amount),
                reason=m.reason,
            )
        )
    lines.extend(
        [
            "",
            "## 执行纪律",
            "",
            "- 银行和红利当前不补仓；农业银行优先等待亏损收窄到-0.5%以内减仓。",
            "- 标普ETF是主加仓方向；没有明显回调时只做小额月定投。",
            "- 纳指ETF只在低溢价、回调或相对强势确认时加仓。",
            "- 黄金ETF作为对冲仓分批建立，不追地缘风险导致的急涨。",
        ]
    )
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def print_summary(metrics: List[Metric]) -> None:
    print("\n今日建议")
    print("-" * 96)
    for m in metrics:
        if m.suggest_amount > 0 or m.action not in {"持有"}:
            print(f"{m.code:>6} {m.name:<10} {m.action:<8} {money(m.suggest_amount):>12}  {m.reason}")
    print("-" * 96)
    csv_path = Path("reports") / f"daily_advice_{dt.date.today():%Y%m%d}.csv"
    md_path = Path("reports") / f"daily_report_{dt.date.today():%Y%m%d}.md"
    print(f"报告已生成: {csv_path} 和 {md_path}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--holdings", default="holdings.csv", help="Path to holdings CSV")
    parser.add_argument("--out", default="reports", help="Output directory")
    args = parser.parse_args()

    holdings_path = Path(args.holdings)
    out_dir = Path(args.out)
    holdings = read_holdings(holdings_path)
    quotes = load_quotes(h.code for h in holdings)
    metrics = calculate_metrics(holdings, quotes)

    date_tag = dt.date.today().strftime("%Y%m%d")
    csv_out = out_dir / f"daily_advice_{date_tag}.csv"
    md_out = out_dir / f"daily_report_{date_tag}.md"
    write_csv(metrics, csv_out)
    write_markdown(metrics, md_out)
    print_summary(metrics)


if __name__ == "__main__":
    main()
