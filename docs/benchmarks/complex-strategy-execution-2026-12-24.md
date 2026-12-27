# Complex Strategy Execution Benchmark

## Summary

The benchmark exercises a deliberately dense strategy through the shared evaluator and both execution owners. It includes strategy compilation, market updates, rule evaluation, setup transitions, order admission, simulated paper matching, synthetic live broker reports, persistence, IPC, automatic contract selection, daily square-off, and a backtest replay. Broker API submission and network latency are excluded.

The 25-cycle run completed on Windows 11, Python 3.12.14, 12 logical CPUs, using an isolated temporary PostgreSQL 17 cluster. It did not use the configured QuantNest database or running services.

## Strategy workload

| Dimension | Workload |
| --- | ---: |
| Rule groups | 32 |
| Flattened comparisons | 745 |
| Compiled feature nodes | 47 |
| Registered indicator and candle plugins included | 32 |
| Sequential setup confirmation steps | 8 |
| Timeframes | 1m, 5m, 15m |
| Indicator warm-up requirements | 1m: 3,753 bars; 5m: 753; 15m: 101 |
| Routes | Fixed stock; fixed future with a separate signal underlying; automatic option selection (ITM, 3 strikes) |

The document also exercises captured setup values, arm and invalidate conditions, expiration, position operands, stop-loss/target/exit groups, nested arithmetic, named expressions, rolling windows, comparison and logical operators, shifted candles, route-specific fixed/capital/risk sizing, a no-trade window, and daily square-off.

Each of the six combinations—paper/live × stock/future/automatic option—produced 31 intents and verified five each of target, stop-loss, rule exit, setup invalidation, and setup expiry, plus one daily square-off. The benchmark asserted that the account and working-order state were flat after each close.

Backtest replay processed 53,625 market bars and generated 156 trades: 52 per route. Its diagnostics reported 312 accepted intents and 312 fills, corresponding to entry and exit intents for those trades.

## Measured latency

All values are microseconds (µs). Percentiles are computed from the sample count shown. The full replay and backtest compile each have one sample, so their p50/p95/p99 columns are that single elapsed duration rather than a statistically useful percentile.

| Stage | Samples | p50 | p95 | p99 | Max |
| --- | ---: | ---: | ---: | ---: | ---: |
| Feed normalized tick → shared-memory write | 10,000 | 16.9 | 22.5 | 68.4 | 515.5 |
| Shared-memory observation read | 10,000 | 7.2 | 9.6 | 21.5 | 1,967.0 |
| Cold strategy compile | 6 | 185,621.1 | 316,803.0 | 346,861.4 | 354,376.0 |
| Cold feature-graph preparation | 10 | 824,027.1 | 1,233,503.2 | 1,260,390.7 | 1,267,112.6 |
| Market tick observation | 2,370 | 47.0 | 84.5 | 226.4 | 699.8 |
| Market bar-close observation | 905 | 274.0 | 615.7 | 1,168.2 | 7,097.1 |
| Automatic option catalog selection | 8,000 | 3.4 | 4.1 | 5.5 | 515.8 |
| Paper matcher | 984 | 4.1 | 724.9 | 1,068.0 | 2,827.2 |
| Paper evaluator: stock, idle | 73 | 239.6 | 1,882.3 | 2,786.3 | 3,851.0 |
| Paper evaluator: stock, armed | 209 | 1,172.5 | 2,116.3 | 3,237.0 | 4,430.0 |
| Paper evaluator: stock, owned position | 46 | 5,134.5 | 22,747.8 | 26,962.8 | 28,574.6 |
| Paper evaluator: future, idle | 135 | 199.3 | 1,726.6 | 2,274.1 | 2,557.2 |
| Paper evaluator: future, armed | 413 | 1,299.6 | 2,228.8 | 3,329.8 | 4,135.6 |
| Paper evaluator: future, fired | 16 | 183.3 | 198.3 | 212.6 | 216.2 |
| Paper evaluator: future, owned position | 92 | 5,590.1 | 7,581.8 | 9,851.5 | 11,642.1 |
| Paper evaluator: auto option, idle | 135 | 219.8 | 1,572.2 | 2,785.0 | 3,023.8 |
| Paper evaluator: auto option, armed | 413 | 1,284.7 | 2,167.0 | 3,307.7 | 4,057.1 |
| Paper evaluator: auto option, fired | 16 | 198.6 | 249.0 | 257.1 | 259.1 |
| Paper evaluator: auto option, owned position | 92 | 5,691.0 | 7,795.0 | 14,351.8 | 19,156.6 |
| Paper in-memory admission | 93 | 669.6 | 957.2 | 1,370.8 | 1,447.6 |
| Paper DB admission persistence | 96 | 32,513.3 | 58,456.5 | 148,420.0 | 154,882.8 |
| Paper event → accepted admission, including persistence | 93 | 37,444.6 | 62,645.4 | 96,730.5 | 156,903.7 |
| Paper DB fill persistence | 96 | 63,257.1 | 94,575.4 | 225,333.3 | 264,535.2 |
| Live evaluator: stock, idle | 72 | 283.0 | 1,583.5 | 1,730.6 | 1,773.6 |
| Live evaluator: stock, armed | 209 | 1,204.4 | 1,979.8 | 3,439.8 | 3,889.1 |
| Live evaluator: stock, owned position | 46 | 5,182.3 | 25,912.4 | 104,094.4 | 157,730.6 |
| Live evaluator: future, idle | 149 | 218.1 | 1,576.9 | 1,795.0 | 1,971.6 |
| Live evaluator: future, armed | 413 | 1,247.0 | 2,276.6 | 3,597.4 | 5,558.7 |
| Live evaluator: future, owned position | 92 | 5,437.1 | 7,598.5 | 9,904.7 | 9,924.7 |
| Live evaluator: auto option, idle | 149 | 228.4 | 1,585.8 | 2,336.9 | 3,956.7 |
| Live evaluator: auto option, armed | 413 | 1,275.2 | 2,052.8 | 3,178.4 | 5,829.3 |
| Live evaluator: auto option, owned position | 92 | 5,494.6 | 7,309.0 | 7,614.4 | 7,632.1 |
| Live in-memory admission | 93 | 649.2 | 1,333.7 | 1,528.3 | 1,561.2 |
| Live DB admission persistence | 96 | 33,576.3 | 56,131.9 | 60,433.7 | 66,562.8 |
| Live event → accepted admission, including persistence | 93 | 38,747.7 | 66,452.9 | 85,013.4 | 200,393.0 |
| Synthetic live report application, no broker call | 93 | 816.5 | 998.0 | 1,238.7 | 1,308.2 |
| Live DB fill persistence | 96 | 65,141.5 | 91,582.9 | 119,434.7 | 232,940.6 |
| In-memory live funds snapshot application | 78 | 11.1 | 14.9 | 17.4 | 19.9 |
| Live funds snapshot DB persistence | 78 | 7,444.4 | 8,724.3 | 11,267.2 | 14,857.5 |
| Daily square-off decision | 3 | 1,194.4 | 1,272.4 | 1,279.4 | 1,281.1 |
| Spawned-process intent IPC round trip | 3,000 | 442.0 | 746.2 | 1,082.1 | 2,289.9 |
| Backtest strategy compile | 1 | 188,798.8 | 188,798.8 | 188,798.8 | 188,798.8 |
| Backtest intent → fill processing | 312 | 1,165.8 | 1,814.7 | 2,492.0 | 4,943.1 |
| Full backtest replay, 53,625 bars | 1 | 45,677,230.9 | 45,677,230.9 | 45,677,230.9 | 45,677,230.9 |

## Interpretation

- The dense armed-rule evaluation path measured about 2.0–2.3 ms p95 across the six paper/live route combinations. Idle evaluation measured about 1.6–1.9 ms p95. Automatic contract selection itself was about 4.1 µs p95 in the prebuilt catalog; this does not include a broker lookup or a network call.
- DB writes dominate admission and fill latency in this local run. Paper admission persistence was 58.5 ms p95 and fill persistence 94.6 ms p95; live was 56.1 ms and 91.6 ms. The in-memory admission and report-application portions were around 1 ms p95. This points to database commit/storage configuration as the largest measured latency cost in this setup.
- The owned-position evaluator has higher variance, especially the live stock case (25.9 ms p95, 157.7 ms maximum). It warrants profiling on the intended deployment host before setting a latency objective; this sample includes Python and OS scheduling noise.
- The 45.7-second full replay is one local wall-clock measurement, not a backtest throughput guarantee. It includes this fixture’s long indicator warm-up and 53,625 bars.
- Live mode used injected local fill reports. No broker adapter was called, so these figures do not measure broker order acceptance, network RTT, exchange routing, or actual fill time.

## Validation and rerun

The benchmark script compiled with `py_compile`. The 25-cycle run completed all six paper/live route combinations and produced the expected scenario counts and 156 replay trades. It starts a disposable PostgreSQL cluster in a temporary directory, closes Django connections, and removes the temporary directory at exit.

Run from the repository root (PostgreSQL 17 `initdb` and `pg_ctl` binaries must be installed):

```powershell
.\.venv\Scripts\python.exe backend\benchmarks\bench_complex_strategy.py `
  --postgres-bin "C:\Program Files\PostgreSQL\17\bin" `
  --cycles 25 `
  --output docs\benchmarks\complex-strategy-execution-2026-12-24.json
```

The raw run output is in [complex-strategy-execution-2026-12-24.json](complex-strategy-execution-2026-12-24.json). The harness is [bench_complex_strategy.py](../../backend/benchmarks/bench_complex_strategy.py).
