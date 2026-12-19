from execution.consumers import ExecutionUpdatesConsumer


class LiveTradingConsumer(ExecutionUpdatesConsumer):
    stream_suffix = "live"
    stream_label = "Live Trading"
