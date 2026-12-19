---
title: Market Screener
description: Find stocks that match technical, price, volume and liquidity filters across timeframes.
order: 3
---

## Choose where to look

In **Market Screener**, choose an exchange stock universe for active NSE stocks,
active BSE stocks or futures-eligible NSE stocks. Exchange-wide scans use the
candles already stored in QuantNest. Stocks without enough usable history appear
under **Unavailable instruments**.

For a focused scan, choose a curated list, search for stocks manually, or select
a Terminal watchlist or saved strategy. Focused scans can request missing
historical ranges from the market-data provider.

## Build a scan

1. Choose the default candle timeframe.
2. Use **Add filter** for common price, momentum, trend, volatility, or liquidity
   checks. Use each input’s settings to change the value or timeframe.
3. Select **Condition** or **Nested group** to make a custom rule. A group can
   require all, any, or a minimum number of its conditions. You can also invert
   a group.
4. Choose **Run screen** to capture a new observation or **Save screen** to keep
   the setup for later.

For example, use **All conditions** with two children:

- **Daily trend**. Daily Close is greater than Daily EMA 50.
- **15-minute activity**. In an **Any condition** group, 15-minute RSI exceeds
  55 or 15-minute volume exceeds 1.5 times its average over the previous
  20 completed 15-minute candles.

Each input uses completed candles at its own timeframe. A cross compares the
latest input values with their preceding observation. Relative volume divides
the current completed candle’s volume by the average across the previous
20 completed candles. Average traded value uses close multiplied by volume as
an estimate over those previous candles.

## Read results

Use **Matches**, **Did not match**, **All evaluated**, or **Unavailable**.
Search by stock name or symbol, switch between the overview, volume and
performance columns, and expand conditions to see the actual values used.
The result timestamp identifies the scan. Individual values can come from
different candle completion times when the scan combines timeframes.

Select results to add the stocks to a Terminal watchlist or use **Ask AI** to
send their recorded evidence to AI Research.

The available filters use price and volume history. Market cap, earnings and
valuation ratios require a separate fundamentals source.
