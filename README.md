# Fund Portfolio Advisor

这个小工具用于每天收盘后检查你的 ETF/股票组合，输出仓位、盈亏、目标差距和“今日是否需要调仓”的建议。

## 使用

```bash
python3 portfolio_advisor.py
```

输出文件会生成在 `reports/`：

- `daily_advice_YYYYMMDD.csv`
- `daily_report_YYYYMMDD.md`

## 持仓文件

编辑 `holdings.csv` 即可更新持仓。字段说明：

- `code`: 证券代码，现金写 `CASH`
- `name`: 名称
- `asset_type`: 规则分类，不建议随意改
- `quantity`: 持仓数量
- `cost_price`: 成本价
- `last_value`: 行情失败时使用的兜底市值
- `target_amount`: 50万元稳健方案目标金额
- `priority`: 优先级
- `notes`: 备注

默认黄金 ETF 用 `518880`，如果你实际购买的是 `159937` 或其他黄金 ETF，把代码和名称改掉即可。

## 依赖

行情抓取使用 AKShare：

```bash
python3 -m pip install akshare
```

如果 AKShare 临时拉不到行情，脚本会用 `holdings.csv` 的 `last_value` 兜底，并在报告的 `quote_source` 中标注。

## 银行股息率监控

每天检查国有六大行和重点商业银行股息率：

```bash
python3 bank_dividend_monitor.py
```

关注清单在 `bank_watchlist.csv`，可以调整银行、分组、目标股息率和观察阈值。输出文件会生成在 `reports/`：

- `bank_dividend_yield_YYYYMMDD.csv`
- `bank_dividend_yield_YYYYMMDD.md`

脚本使用“近 12 个月已实施现金分红 / 最新收盘价”计算 TTM 股息率。若 AKShare 接口临时失败，报告中的 `data_source` 会标注失败原因。

macOS 上可以用 `cron` 每个交易日傍晚自动运行，例如每天 18:10：

```cron
10 18 * * 1-5 cd /Users/linge/code/codex/fund && /usr/bin/python3 bank_dividend_monitor.py >> reports/bank_dividend_monitor.log 2>&1
```
