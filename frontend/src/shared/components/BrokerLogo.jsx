import PropTypes from "prop-types";
import angel from "@/assets/brokers/angel-one.png";
import fyers from "@/assets/brokers/fyers.png";
import kotak from "@/assets/brokers/kotak-neo.png";
import zerodha from "@/assets/brokers/zerodha.png";
import { formatBrokerAccount } from "@/shared/utils/formatters";

const logos = { ANGEL: angel, FYERS: fyers, KOTAK_NEO: kotak, ZERODHA: zerodha };

export function BrokerLogo({ broker, size = 18 }) {
  const src = logos[broker];
  if (!src) return null;
  return (
    <img
      src={src}
      alt=""
      width={size}
      height={size}
      className="inline-block shrink-0 bg-white object-contain align-middle ring-1 ring-inset ring-black/10"
      style={{ padding: size * 0.12, borderRadius: size * 0.22 }}
    />
  );
}

BrokerLogo.propTypes = { broker: PropTypes.string, size: PropTypes.number };

export function BrokerLabel({ broker, account, children }) {
  return (
    <span className="inline-flex max-w-full items-center gap-1.5 align-middle">
      <BrokerLogo broker={broker} />
      <span className="truncate">{children ?? formatBrokerAccount(broker, account)}</span>
    </span>
  );
}

BrokerLabel.propTypes = { broker: PropTypes.string, account: PropTypes.string, children: PropTypes.node };
