import hashlib

from common.channels import publish_channel_message_now


class MarketDataStreamer:
    @classmethod
    def chart_group(cls, symbol, interval):
        return 'chart.' + cls.symbol_group(symbol) + '.' + interval

    @staticmethod
    def publish(group, message):
        """Send JSON-native display data via bounded non-blocking Channels publisher."""
        publish_channel_message_now(group, {'type': 'marketdata.message', 'message': message})

    @classmethod
    def symbol_group(cls, symbol):
        return 'market.' + hashlib.sha256(symbol.encode()).hexdigest()
