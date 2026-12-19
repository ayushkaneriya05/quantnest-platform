const input = (type, params = {}, timeframe) => ({ op: "input", type, params, ...(timeframe ? { timeframe } : {}) });
const constant = value => input("CONSTANT", { value });
const compare = (left, comparison, right) => ({ op: "compare", left, comparison, right });
const rolling = (op, bars, value) => ({ op, bars, args: [value] });
const math = (op, left, right) => ({ op, args: [left, right] });
const priorAverage = value => rolling("lag", 1, rolling("rolling_mean", 20, value));

export const screenFilters = [
  { key: "price", label: "Price above ₹100", condition: () => compare(input("CLOSE"), "GT", constant(100)) },
  { key: "return", label: "Price change above 1%", condition: () => compare(rolling("return_pct", 1, input("CLOSE")), "GT", constant(1)) },
  { key: "volume", label: "Volume above 100,000", condition: () => compare(input("VOLUME"), "GT", constant(100000)) },
  { key: "relative_volume", label: "Relative volume above 1.5×", condition: () => compare(
    math("divide", input("VOLUME"), priorAverage(input("VOLUME"))), "GT", constant(1.5)) },
  { key: "traded_value", label: "Average traded value above ₹1 crore", condition: () => compare(
    priorAverage(math("multiply", input("CLOSE"), input("VOLUME"))), "GT", constant(10000000)) },
  { key: "trend", label: "Price above EMA 50", condition: () => compare(input("CLOSE"), "GT", input("EMA", { period: 50, source: "CLOSE" })) },
  { key: "momentum", label: "RSI above 55", condition: () => compare(input("RSI", { period: 14, source: "CLOSE" }), "GT", constant(55)) },
  { key: "oversold", label: "RSI below 30", condition: () => compare(input("RSI", { period: 14, source: "CLOSE" }), "LT", constant(30)) },
  { key: "volatility", label: "ATR below 3% of price", condition: () => compare(
    math("divide", input("ATR", { period: 14 }), input("CLOSE")), "LT", constant(0.03)) },
];

export const screenPresets = [
  { key: "active", label: "Active stocks", timeframe: "1D", filters: ["price", "volume", "relative_volume"] },
  { key: "trend", label: "Trend with volume", timeframe: "1D", filters: ["trend", "momentum", "relative_volume"] },
  { key: "pullback", label: "Oversold pullback", timeframe: "1D", filters: ["trend", "oversold", "traded_value"] },
];

export function appendScreenCondition(tree, condition) {
  if (tree.op === "all" || tree.op === "any") return { ...tree, args: [...tree.args, condition] };
  return { op: "all", args: [tree, condition] };
}

export function screenFromSaved(saved) {
  if (!saved) return { timeframe: "1D", condition: { op: "all", args: [] } };
  if (saved.condition) return { timeframe: saved.timeframe, condition: saved.condition };
  const args = (saved.conditions || []).filter(item => item.is_active !== false).map(item => compare(
    input(item.operand_a_type, item.operand_a_params, item.operand_a_timeframe),
    item.comparison,
    input(item.operand_b_type, item.operand_b_params, item.operand_b_timeframe),
  ));
  return { timeframe: saved.timeframe, condition: { op: saved.logical_operator === "OR" ? "any" : "all", args } };
}
