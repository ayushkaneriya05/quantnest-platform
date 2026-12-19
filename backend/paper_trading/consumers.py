from execution.consumers import ExecutionUpdatesConsumer


class PaperTradingConsumer(ExecutionUpdatesConsumer):
    stream_suffix = "paper"
    stream_label = "Paper Trading"
