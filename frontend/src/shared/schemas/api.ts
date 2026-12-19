import { z } from "zod";

const nullablePositiveNumber = z
  .preprocess(
    (v) => (v === null || v === undefined || v === "" ? null : Number(v)),
    z.number().finite().positive().nullable(),
  )
  .optional();

const nullableFiniteNumber = z
  .preprocess(
    (v) => (v === null || v === undefined || v === "" ? null : Number(v)),
    z.number().finite().nullable(),
  )
  .optional();

const nullableNonNegativeNumber = z
  .preprocess(
    (v) => (v === null || v === undefined || v === "" ? null : Number(v)),
    z.number().finite().nonnegative().nullable(),
  )
  .optional();

export const QuoteTickSchema = z
  .object({
    symbol: z.string().min(1),
    price: nullablePositiveNumber,
    timestamp: z.string().nullable().optional(),
    updated_at: z.string().nullable().optional(),
    source: z.string().optional(),
    available: z.boolean().optional(),
    change_percent: nullableFiniteNumber,
    volume: nullableNonNegativeNumber,
  })
  .passthrough();

export type QuoteTick = z.infer<typeof QuoteTickSchema>;

export const ChartCandleSchema = z
  .object({
    time: z.number().finite(),
    open: z.number().finite(),
    high: z.number().finite(),
    low: z.number().finite(),
    close: z.number().finite(),
    volume: z.number().finite().nonnegative().optional(),
    revision: z.number().finite().optional(),
    session_open: z.number().finite().nullable().optional(),
    session_start: z.boolean().optional(),
  })
  .passthrough();

export const ExecutionEventSchema = z
  .object({
    type: z.undefined().optional(),
    event_type: z.enum([
      "SESSION_UPDATE",
      "ORDER_UPDATE",
      "POSITION_UPDATE",
      "ACCOUNT_UPDATE",
      "RECONNECTED",
    ]),
    data: z.record(z.string(), z.unknown()).optional(),
  })
  .passthrough();

const MarketDataTypedFrameSchema = z.discriminatedUnion("type", [
  z.object({ type: z.literal("pong") }).passthrough(),
  z.object({ type: z.literal("tick"), data: QuoteTickSchema }).passthrough(),
  z
    .object({
      type: z.literal("chart.candle"),
      symbol: z.string(),
      interval: z.string(),
      candle: ChartCandleSchema,
    })
    .passthrough(),
  z
    .object({
      type: z.literal("subscription.error"),
      symbol: z.string().optional(),
      message: z.string(),
    })
    .passthrough(),
  z
    .object({
      type: z.literal("request.error"),
      message: z.string(),
    })
    .passthrough(),
  z
    .object({
      type: z.literal("auth.revoked"),
      session_id: z.string().optional(),
    })
    .passthrough(),
]);
export const MarketDataFrameSchema = z.union([
  MarketDataTypedFrameSchema,
  ExecutionEventSchema,
]);

export const BacktestProgressEventSchema = z
  .object({
    run_id: z.union([z.number(), z.string()]).optional(),
    monte_carlo_run_id: z.union([z.number(), z.string()]).optional(),
    status: z.string(),
    progress_pct: z.number().optional(),
    message: z.string().optional(),
    error: z.string().optional(),
  })
  .passthrough()
  .refine((v) => v.run_id !== undefined || v.monte_carlo_run_id !== undefined, {
    message: "Either run_id or monte_carlo_run_id is required",
  });

export const NotificationEventSchema = z.discriminatedUnion("type", [
  z.object({ type: z.literal("pong") }).passthrough(),
  z
    .object({
      type: z.literal("auth.revoked"),
      session_id: z.string().optional(),
    })
    .passthrough(),
  z
    .object({
      type: z.literal("notification"),
      data: z
        .object({
          id: z.union([z.number(), z.string()]).optional(),
          title: z.string().optional(),
          message: z.string().optional(),
          type: z.string().optional(),
        })
        .passthrough(),
    })
    .passthrough(),
]);

