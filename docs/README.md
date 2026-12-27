# QuantNest documentation

**Current-state documentation consolidated: 7 November 2026; index and acceptance links reviewed: 23 November 2026.** Each topic below
has one current guide. Mode guides own execution; Strategy Studio owns authoring
and shared rule meanings. Authentication, site/workspace, Commercial and Support
each own their current workflows. Retired plans and dated execution reviews are
no longer separate implementation references.

## Backend responsibilities

| App | Owns | Boundary |
| --- | --- | --- |
| `strategies` | Strategy specification, authoring, validation, sharing and saved versions | A deployment or backtest uses a selected version. Editing a draft does not rewrite an active program. |
| `instruments` | Instrument identity, contract specifications, derivative families, expiry and strike selection | Resolves what can be traded. Broker-specific routing belongs to the adapter. |
| `marketdata` | Provider authorization, historical coverage, confirmed candles, live observations, calendars and chart delivery | Supplies market facts. It does not choose trades or update accounts. |
| `execution` | Compilation, indicators, rule evaluation, sizing, simulated matching, financial transitions, checkpoints and recovery | The worker consumes local observations. The controller coordinates preparation, persistence and dispatch. |
| `backtesting` | Historical workload estimates, run lifecycle and results | Uses execution replay over historical observations. Simulated intrabar events cannot establish real exchange fill timing. |
| `trading` | Manual simulated Terminal, watchlists and account commands | Manual orders use simulated matching. No broker submission. |
| `paper_trading` | Simulated portfolios, allocations, deployments and read models | Uses live observations and simulated fills. |
| `live_trading` | Live allocations, deployments, order dispatch, broker observations and reconciliation | An order is persisted before submission. An uncertain response requires reconciliation. |
| `brokers` | Credentials, sessions, adapter protocols, broker instruments, order normalization and charge profiles | Translates provider requests and responses. Execution applies the resulting financial changes. |
| `trade_journal` | Common closed-trade query, source and account filters, reviews and tags | Reads the original trade records. A user review cannot change a fill. |
| `analytics` | Overview, reports, exports and execution review evidence | Consumes the journal query. Keeps live and simulated balances separate. |
| `research` | Research conversations, tools, screening, evidence and user-confirmed actions | Reads authorized data through existing services. Does not submit live orders. |
| `users` | Identity, authentication, session checks and account lifecycle | Applies the same session rules to HTTP and authenticated streams. |
| `commercial` | Product catalog, entitlements, usage and billing | Product credits are separate from trading capital. |
| `customer_support` | Enquiries, tickets and support conversations | Uses scoped account context. |
| `notifications` | Notification preferences, delivery and read state | Domain services decide when an event merits an alert. |
| `audit` | Change history and actor attribution | Records changes without maintaining a second order ledger. |
| `common` | Shared framework utilities, exchange configuration, valuation and cost calculations | Keep mode-specific decisions in the owning app. |

`quantnest_runtime` wires the long-running services. The feed control thread receives
subscription demand from `execution.demand` and disconnect handling from
`live_trading`. Strategy evaluation does not query those services on each tick.
The browser receives chart and quote updates separately from the execution stream.

## Strategy creation and use

Start with [Strategy Studio: complete current guide](strategy-configuration.md).
It covers every current operand/operator, fixed and automatic markets, sizing,
formulas, capture/re-entry, schedules, validation, versions, sharing, worked
strategies, document/API examples and implementation ownership.

- [Create and manage a strategy](strategy-configuration.md#2-create-and-manage-a-strategy)
- [Fixed instruments and automatic ATM/ITM/OTM selection](strategy-configuration.md#4-markets-fixed-instruments-and-automatic-contracts)
- [Sizing and initial risk](strategy-configuration.md#5-direction-sizing-and-initial-risk)
- [All 48 inputs and their parameters](strategy-configuration.md#7-all-rule-inputs-and-indicator-parameters)
- [Operators and rolling calculations](strategy-configuration.md#8-comparisons-arithmetic-and-rolling-calculations)
- [Capture, confirmation and re-entry](strategy-configuration.md#10-capture-and-confirmation)
- [Worked strategies](strategy-configuration.md#14-worked-strategies)
- [Backend/frontend specification ownership](strategy-configuration.md#19-implementation-ownership-and-maintenance)

## Trading and execution guides

| Functionality | Guide | Main topics |
| --- | --- | --- |
| Historical strategy testing | [Backtesting](backtesting.md) | Snapshots, allowances, history/warmup, expired derivatives, OHLC replay, signal-time fills, charges, results and Monte Carlo |
| Automated simulation | [Paper trading](paper-trading.md) | Wallet, fixed allocations, saved-version deployments, live observations, simulated fills, session controls and runtime operation |
| Automated broker trading | [Live trading](live-trading.md) | Broker setup/funds, allocations, submission, cumulative fills, reconciliation and recovery |
| Manual simulation | [Trading Terminal](trading-terminal.md) | Watchlists, contracts/lots, charts, tickets, manual order types, position actions, costs and calendars |
| AI Research and Market Screener | [AI Research](ai-research.md) | Conversations/context, deterministic evidence, confirmed actions, screens, token credits, providers and deployment |

The mode guides also cover their Journal and Reports workflows. For runtime
commands/scaling, start with [Paper runtime operations](paper-trading.md#runtime-operations-and-scaling).
For the shared rule-to-order path use [Saved strategy to execution](strategy-configuration.md#15-from-saved-strategy-to-execution).
For chart delivery use [Terminal chart flow](trading-terminal.md#chart-history-and-live-candles).

Shared live-data acquisition and realtime valuation are documented in the mode
guides. [Reviewed derivative settlement](paper-trading.md#derivative-settlement)
is part of the Paper guide and is linked from Backtesting/Terminal/Live. The
separate settlement document and dated data/P&L reviews are retired; their
current behavior and operational limits are retained in these guides.

## Other guides

| Your task | Guide | Responsibility |
| --- | --- | --- |
| Understand product direction | [Business plan](business-plan.md) | Customers, positioning, subscriptions and priorities |
| Plan quantitative capabilities | [Quantitative research roadmap](quantitative-research-roadmap.md) | Data quality, validation, portfolio analytics, ML, architecture and learning |
| Verify a release | [Acceptance checklist](../infra/START-HERE.md#7-acceptance-and-release-checklist) | User journeys, execution controls, mode policies, integration evidence and recovery |
| Assess Private operation | [Private deployment](../infra/private/README.md) | Instance isolation, broker setup, service periods and supported Live boundaries |
| First deployment as a beginner | [Start here](../infra/START-HERE.md) | Development/Public/Private walkthroughs, tools, first user and operations |
| Install or upgrade | [Infrastructure](../infra/README.md) | Service commands, environment, migrations and backups |
| Configure integrations | [Integration setup](../infra/shared/INTEGRATIONS.md) | Provider dashboards, keys, callbacks and acceptance |
| Review wire contracts | [Third-party reference](third-party-setup.md) | Provider/broker implementation notes |
| Manage subscriptions and allowances | [Commercial operations](commercial-operations.md) | Catalogues, quota admission/completion, checkout, renewal, invoices, refunds and reconciliation |
| Handle customer requests and account records | [Customer Support](customer-support.md) | Public enquiries, owned replies, staff inbox, SMTP, custom enquiries, exports and retention |
| Understand sign-in/security | [Authentication](authentication.md) | Sessions, CSRF, 2FA, OAuth and recovery |
| Maintain the frontend/site | [Customer site](customer-site.md) | Routing, content, shared UI and feature structure |
| Maintain lists | [Implemented pagination](customer-site.md#shared-pagination-and-resource-selectors) | Shared controls, URL state, server filters/summaries, resource selectors and evidence boundaries |
| Start the AI service | [Research service](../research_service/README.md) | Native/Compose configuration and verification |

## Documentation ownership and updates

- Strategy configuration owns current authoring behavior, examples and metadata maintenance.
- The four mode guides own data/financial adapters and session operation; avoid competing runtime plans.
- AI Research owns current assistant/screener behavior, evidence, confirmed actions and provider/accounting contracts.
- Infrastructure owns exact installation commands and environment files.
- Commercial operations owns catalogues, allowance policy, payment and renewal state.
- Customer Support owns enquiries/replies, outbound email and account-record/retention workflows.
- Authentication owns sessions, credentials and administrator access; Customer site owns shared frontend/pagination contracts.
- Backend specification/validation remains authoritative for allowed inputs and defaults.
- Application `/docs/` articles are concise user-facing help; this folder provides technical/operator depth.
- Future quantitative/product research remains explicitly separate from implemented features.

Trace changes through UI, API validation, saved version, prepared inputs, numerical
decision and financial result. Update examples and relative links together. Code
inspection is not a latency guarantee or proof of a real broker fill. Historical
database migrations remain necessary even when retired plans/docs are deleted.

## Managed Private offering

QuantNest Private is available through direct quotation for a separately managed
customer instance, and the same mode supports the operator's personal use.
It includes supported broker connections and Live strategies, no public-plan
quotas and no public subscription checkout or automatic licence expiry.
See [Private deployment](../infra/private/README.md) and
[commercial operation](commercial-operations.md#managed-private-offer).
