export const overviewModes = [
  { key: "live", source: "LIVE", label: "Live Trading", shortLabel: "Live", basis: "Broker execution · before fees", href: "/live/portfolio", workHref: "/live/strategies" },
  { key: "paper", source: "PAPER", label: "Paper Trading", shortLabel: "Paper", basis: "Strategy simulation · after recorded charges", href: "/paper/portfolio", workHref: "/paper" },
  { key: "terminal", source: "TERMINAL", label: "Trading Terminal", shortLabel: "Terminal", basis: "Manual simulation · after recorded charges", href: "/terminal" },
];

export const modesBySource = Object.fromEntries(overviewModes.map((mode) => [mode.source, mode]));
