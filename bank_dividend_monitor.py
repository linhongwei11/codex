#!/usr/bin/env python3
"""
Daily A-share bank dividend yield monitor.

Usage:
  python3 bank_dividend_monitor.py
  python3 bank_dividend_monitor.py --watchlist bank_watchlist.csv --out reports

The script focuses on the six large state-owned banks and selected commercial
banks. It calculates a trailing-twelve-month cash dividend yield from implemented
dividend events and the latest available close price.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional


@dataclass
class Bank:
    code: str
    name: str
    category: str
    target_yield: float
    alert_yield: float
    notes: str


@dataclass
class BankMetric:
    code: str
    name: str
    category: str
    price: Optional[float]
    price_date: str
    dividend_per_share_ttm: Optional[float]
    dividend_yield_ttm: Optional[float]
    latest_dividend_per_10: Optional[float]
    latest_ex_date: str
    target_yield: float
    alert_yield: float
    signal: str
    data_source: str
    notes: str


def try_import_akshare():
    try:
        import akshare as ak  # type: ignore

        return ak
    except Exception:
        return None


def safe_float(value) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        x = float(value)
        if math.isnan(x) or math.isinf(x):
            return None
        return x
    except Exception:
        return None


def parse_date(value) -> Optional[dt.date]:
    if value is None or value == "" or str(value) == "NaT":
        return None
    try:
        return dt.datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def pct(value: Optional[float]) -> str:
    if value is None:
        return ""
    return f"{value * 100:.2f}%"


def money(value: Optional[float]) -> str:
    if value is None:
        return ""
    return f"{value:.3f}"


def read_watchlist(path: Path) -> List[Bank]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    banks: List[Bank] = []
    for row in rows:
        code = str(row.get("code", "")).strip()
        if not code:
            continue
        banks.append(
            Bank(
                code=code.zfill(6),
                name=str(row.get("name", "")).strip(),
                category=str(row.get("category", "")).strip() or "银行",
                target_yield=safe_float(row.get("target_yield")) or 0.05,
                alert_yield=safe_float(row.get("alert_yield")) or 0.04,
                notes=str(row.get("notes", "")).strip(),
            )
        )
    return banks


def latest_close(ak, code: str) -> tuple[Optional[float], str, str]:
    start = (dt.date.today() - dt.timedelta(days=30)).strftime("%Y%m%d")
    end = dt.date.today().strftime("%Y%m%d")
    errors: List[str] = []

    try:
        df = ak.stock_zh_a_hist(
            symbol=code,
            period="daily",
            start_date=start,
            end_date=end,
            adjust="",
        )
        if df is not None and not df.empty:
            row = df.iloc[-1]
            return safe_float(row.get("收盘")), str(row.get("日期", ""))[:10], "stock_zh_a_hist"
    except Exception as exc:
        errors.append(f"stock_zh_a_hist:{type(exc).__name__}")

    prefixed_code = f"sh{code}" if code.startswith("6") else f"sz{code}"
    try:
        df = ak.stock_zh_a_daily(symbol=prefixed_code, start_date=start, end_date=end, adjust="")
        if df is not None and not df.empty:
            row = df.iloc[-1]
            price = safe_float(row.get("close"))
            date_value = row.get("date")
            if hasattr(date_value, "strftime"):
                date_text = date_value.strftime("%Y-%m-%d")
            else:
                date_text = str(date_value)[:10]
            return price, date_text, "stock_zh_a_daily"
    except Exception as exc:
        errors.append(f"stock_zh_a_daily:{type(exc).__name__}")

    if errors:
        return None, "", "price_unavailable:" + ",".join(errors)
    return None, "", "price_unavailable:empty"


def dividend_info(ak, code: str, today: dt.date) -> tuple[Optional[float], Optional[float], str, str]:
    errors: List[str] = []
    try:
        df = ak.stock_history_dividend_detail(symbol=code, indicator="分红")
    except Exception as exc:
        errors.append(f"stock_history_dividend_detail:{type(exc).__name__}")
        df = None

    if df is not None and not df.empty:
        events = []
        for _, row in df.iterrows():
            cash_per_10 = safe_float(row.get("派息"))
            ex_date = parse_date(row.get("除权除息日"))
            status = str(row.get("进度", ""))
            if cash_per_10 is None or cash_per_10 <= 0 or ex_date is None:
                continue
            if "实施" not in status or ex_date > today:
                continue
            events.append((ex_date, cash_per_10))

        if events:
            dps_ttm, latest_dividend, latest_ex_date = summarize_dividend_events(events, today)
            return dps_ttm, latest_dividend, latest_ex_date, "stock_history_dividend_detail"
        errors.append("stock_history_dividend_detail:no_implemented_event")
    else:
        errors.append("stock_history_dividend_detail:empty")

    try:
        df = ak.stock_dividend_cninfo(symbol=code)
    except Exception as exc:
        errors.append(f"stock_dividend_cninfo:{type(exc).__name__}")
        return None, None, "", "dividend_unavailable:" + ",".join(errors)

    if df is None or df.empty:
        errors.append("stock_dividend_cninfo:empty")
        return None, None, "", "dividend_unavailable:" + ",".join(errors)

    events = []
    for _, row in df.iterrows():
        cash_per_10 = safe_float(row.get("派息比例"))
        ex_date = parse_date(row.get("除权日"))
        if cash_per_10 is None or cash_per_10 <= 0 or ex_date is None:
            continue
        if ex_date > today:
            continue
        events.append((ex_date, cash_per_10))

    if not events:
        errors.append("stock_dividend_cninfo:no_implemented_event")
        return None, None, "", "dividend_unavailable:" + ",".join(errors)

    dps_ttm, latest_dividend, latest_ex_date = summarize_dividend_events(events, today)
    return dps_ttm, latest_dividend, latest_ex_date, "stock_dividend_cninfo"


def summarize_dividend_events(
    events: List[tuple[dt.date, float]], today: dt.date
) -> tuple[Optional[float], Optional[float], str]:
    events.sort(reverse=True)
    cutoff = today - dt.timedelta(days=365)
    ttm_per_share = sum(cash_per_10 / 10 for ex_date, cash_per_10 in events if ex_date >= cutoff)
    if ttm_per_share <= 0:
        ttm_per_share = events[0][1] / 10

    latest_ex_date, latest_cash_per_10 = events[0]
    return ttm_per_share, latest_cash_per_10, latest_ex_date.isoformat()


def classify_signal(yield_ttm: Optional[float], target: float, alert: float) -> str:
    if yield_ttm is None:
        return "数据不足"
    if yield_ttm >= target:
        return "重点关注"
    if yield_ttm >= alert:
        return "进入观察"
    return "偏低"


def collect_metrics(banks: Iterable[Bank]) -> List[BankMetric]:
    ak = try_import_akshare()
    today = dt.date.today()
    metrics: List[BankMetric] = []

    for bank in banks:
        if ak is None:
            price, price_date, price_source = None, "", "akshare_not_installed"
            dps_ttm, latest_dividend, latest_ex_date, dividend_source = None, None, "", "akshare_not_installed"
        else:
            price, price_date, price_source = latest_close(ak, bank.code)
            dps_ttm, latest_dividend, latest_ex_date, dividend_source = dividend_info(ak, bank.code, today)

        yield_ttm = dps_ttm / price if dps_ttm is not None and price and price > 0 else None
        metrics.append(
            BankMetric(
                code=bank.code,
                name=bank.name,
                category=bank.category,
                price=price,
                price_date=price_date,
                dividend_per_share_ttm=dps_ttm,
                dividend_yield_ttm=yield_ttm,
                latest_dividend_per_10=latest_dividend,
                latest_ex_date=latest_ex_date,
                target_yield=bank.target_yield,
                alert_yield=bank.alert_yield,
                signal=classify_signal(yield_ttm, bank.target_yield, bank.alert_yield),
                data_source=f"{price_source};{dividend_source}",
                notes=bank.notes,
            )
        )
        time.sleep(0.25)

    return sorted(
        metrics,
        key=lambda m: (
            0 if m.category == "国有六大行" else 1,
            -(m.dividend_yield_ttm or -1),
        ),
    )


def write_csv(metrics: List[BankMetric], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "code",
        "name",
        "category",
        "price",
        "price_date",
        "dividend_per_share_ttm",
        "dividend_yield_ttm",
        "latest_dividend_per_10",
        "latest_ex_date",
        "target_yield",
        "alert_yield",
        "signal",
        "data_source",
        "notes",
    ]
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for m in metrics:
            writer.writerow(
                {
                    "code": m.code,
                    "name": m.name,
                    "category": m.category,
                    "price": money(m.price),
                    "price_date": m.price_date,
                    "dividend_per_share_ttm": money(m.dividend_per_share_ttm),
                    "dividend_yield_ttm": pct(m.dividend_yield_ttm),
                    "latest_dividend_per_10": money(m.latest_dividend_per_10),
                    "latest_ex_date": m.latest_ex_date,
                    "target_yield": pct(m.target_yield),
                    "alert_yield": pct(m.alert_yield),
                    "signal": m.signal,
                    "data_source": m.data_source,
                    "notes": m.notes,
                }
            )


def write_markdown(metrics: List[BankMetric], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    generated_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    top = [m for m in metrics if m.signal == "重点关注"]
    watch = [m for m in metrics if m.signal == "进入观察"]

    lines = [
        "# Bank Dividend Yield Daily Monitor",
        "",
        f"- Generated: {generated_at}",
        "- Dividend yield: trailing 12-month implemented cash dividend per share / latest close price.",
        f"- Signals: {len(top)}重点关注, {len(watch)}进入观察.",
        "",
    ]

    for category in ["国有六大行", "重点商业银行"]:
        rows = [m for m in metrics if m.category == category]
        if not rows:
            continue
        lines.extend(
            [
                f"## {category}",
                "",
                "| 代码 | 名称 | 收盘价 | 价格日期 | 近12月每股分红 | 股息率 | 最近10股派息 | 除权日 | 信号 | 备注 |",
                "|---|---|---:|---|---:|---:|---:|---|---|---|",
            ]
        )
        for m in rows:
            lines.append(
                "| {code} | {name} | {price} | {price_date} | {dps} | {yield_ttm} | {dividend10} | {ex_date} | {signal} | {notes} |".format(
                    code=m.code,
                    name=m.name,
                    price=money(m.price),
                    price_date=m.price_date,
                    dps=money(m.dividend_per_share_ttm),
                    yield_ttm=pct(m.dividend_yield_ttm),
                    dividend10=money(m.latest_dividend_per_10),
                    ex_date=m.latest_ex_date,
                    signal=m.signal,
                    notes=m.notes,
                )
            )
        lines.append("")

    lines.extend(
        [
            "## 数据说明",
            "",
            "- 股息率不是投资建议，只用于每日筛选和估值温度计。",
            "- 若 `data_source` 出现 `unavailable`，说明当日行情或分红接口临时失败，请以交易软件公告数据复核。",
            "- 银行股常有中期和年度分红，本脚本使用近12个月已实施现金分红，能更好反映 TTM 口径。",
        ]
    )
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def print_summary(metrics: List[BankMetric], csv_out: Path, md_out: Path) -> None:
    print("\n银行股息率监控")
    print("-" * 92)
    for m in metrics:
        if m.signal in {"重点关注", "进入观察"} or m.category == "国有六大行":
            print(
                f"{m.code:>6} {m.name:<8} {m.category:<10} "
                f"{pct(m.dividend_yield_ttm):>8} {m.signal:<8} "
                f"价:{money(m.price):>7} 分红/股:{money(m.dividend_per_share_ttm):>6}"
            )
    print("-" * 92)
    print(f"报告已生成: {csv_out} 和 {md_out}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--watchlist", default="bank_watchlist.csv", help="Path to bank watchlist CSV")
    parser.add_argument("--out", default="reports", help="Output directory")
    args = parser.parse_args()

    banks = read_watchlist(Path(args.watchlist))
    metrics = collect_metrics(banks)

    date_tag = dt.date.today().strftime("%Y%m%d")
    out_dir = Path(args.out)
    csv_out = out_dir / f"bank_dividend_yield_{date_tag}.csv"
    md_out = out_dir / f"bank_dividend_yield_{date_tag}.md"

    write_csv(metrics, csv_out)
    write_markdown(metrics, md_out)
    print_summary(metrics, csv_out, md_out)


if __name__ == "__main__":
    main()
