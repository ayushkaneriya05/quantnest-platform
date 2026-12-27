import { BrokerLogo } from "@/shared/components/BrokerLogo";
import { useState } from "react";
import PropTypes from "prop-types";
import { ExternalLink } from "lucide-react";
import { Button } from "@/shared/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/shared/components/ui/dialog";
import { LoaderMark } from "@/shared/components/ui/global-loader";
import { Input } from "@/shared/components/ui/input";
import { Label } from "@/shared/components/ui/label";
import { brokersApi } from "@/shared/services/brokersApi";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";

export default function BrokerPinDialog({ provider, signInOnly, onClose, onConfigured, onConnected }) {
  const angel = provider.broker_name === "ANGEL";
  const brokerName = provider.display_name;
  const pinLabel = angel ? "Trading PIN" : "MPIN";
  const keyLabel = angel ? "SmartAPI API key" : "Trade API access token";
  const [credentialId, setCredentialId] = useState(signInOnly ? provider.credential_id : null);
  const [ucc, setUcc] = useState(provider.client_id || "");
  const [mobile, setMobile] = useState("");
  const [token, setToken] = useState("");
  const [totp, setTotp] = useState("");
  const [mpin, setMpin] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const signingIn = credentialId !== null;
  const needsToken = !provider.configured || ucc.trim().toUpperCase() !== provider.client_id;

  const submit = async (event) => {
    event.preventDefault();
    setPending(true);
    setError("");
    try {
      if (signingIn) {
        await brokersApi.connectBroker(credentialId, { totp, mpin });
        await onConnected();
      } else {
        const { data } = await brokersApi.configureBroker({
          broker_name: provider.broker_name,
          client_id: ucc.trim().toUpperCase(),
          ...(!angel && mobile ? { mobile_number: `+91${mobile}` } : {}),
          ...(token ? { api_secret: token.trim() } : {}),
        });
        setToken("");
        setMobile("");
        setCredentialId(data.id);
        onConfigured();
      }
    } catch (requestError) {
      setError(getApiErrorMessage(requestError, `Could not connect to ${brokerName}.`));
    } finally {
      setTotp("");
      setMpin("");
      setPending(false);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !pending) onClose(); }}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2"><BrokerLogo broker={provider.broker_name} size={28} />{signingIn ? `Sign in to ${brokerName}` : `Configure ${brokerName}`}</DialogTitle>
          <DialogDescription>
            {signingIn
              ? `Enter a current authenticator code and your ${brokerName} ${pinLabel}. QuantNest uses both only for this sign-in.`
              : angel
                ? "Register the server’s static public IPv4 address in SmartAPI. QuantNest detects the address automatically when you sign in."
                : "In Kotak Neo, open More → Trade API. Enable TOTP and add the static public IP used by the QuantNest server before placing orders."}
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-3">
          {signingIn ? (
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor="broker-authenticator-code">Authenticator code</Label>
                <Input id="broker-authenticator-code" type="text" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}"
                  maxLength={6} value={totp} onChange={(event) => setTotp(event.target.value)} required disabled={pending} />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="broker-pin">{pinLabel}</Label>
                <Input id="broker-pin" type="password" inputMode="numeric" autoComplete="off" pattern={angel ? "[0-9]{4,6}" : "[0-9]{6}"}
                  maxLength={6} value={mpin} onChange={(event) => setMpin(event.target.value)} required disabled={pending} />
              </div>
            </div>
          ) : (
            <>
              <a className="inline-flex items-center gap-1 text-sm font-medium text-primary"
                href={angel ? "https://smartapi.angelone.in/exchange-regulations" : "https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/getting-started.md"} target="_blank" rel="noreferrer">
                {brokerName} setup instructions <ExternalLink className="h-3.5 w-3.5" />
              </a>
              <div className={`grid gap-3 ${angel ? "" : "sm:grid-cols-2"}`}>
                <div className="space-y-1.5">
                  <Label htmlFor="broker-client-code">Client code (UCC)</Label>
                  <Input id="broker-client-code" value={ucc} onChange={(event) => setUcc(event.target.value)} maxLength={24}
                    autoComplete="off" required readOnly={Boolean(provider.account_reference)} disabled={pending} />
                </div>
                {!angel && <div className="space-y-1.5">
                  <Label htmlFor="broker-mobile">Registered mobile (+91)</Label>
                  <Input id="broker-mobile" type="tel" inputMode="numeric" autoComplete="off" pattern="[6-9][0-9]{9}"
                    maxLength={10} value={mobile} onChange={(event) => setMobile(event.target.value)}
                    required={needsToken || Boolean(token)} disabled={pending}
                    placeholder={provider.configured ? "Leave blank to keep saved" : "10-digit number"} />
                </div>}
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="broker-api-credential">{keyLabel}</Label>
                <Input id="broker-api-credential" type="password" value={token} onChange={(event) => setToken(event.target.value)}
                  maxLength={angel ? 256 : 4096} autoComplete="new-password" spellCheck={false} required={needsToken} disabled={pending}
                  placeholder={provider.configured ? "Leave blank to keep saved" : undefined} />
                <p className="text-xs text-muted-foreground">{angel ? "The API key is stored encrypted." : "The access token and mobile number are stored encrypted."}</p>
              </div>
            </>
          )}
          {error && <p role="alert" className="text-sm text-loss">{error}</p>}
          <div className="flex justify-end gap-2 border-t pt-3">
            <Button type="button" variant="outline" onClick={onClose} disabled={pending}>Cancel</Button>
            <Button type="submit" disabled={pending}>
              {pending && <LoaderMark className="mr-2 h-4 w-4" />}
              {signingIn ? "Connect" : "Save and continue"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

BrokerPinDialog.propTypes = {
  provider: PropTypes.object.isRequired,
  signInOnly: PropTypes.bool,
  onClose: PropTypes.func.isRequired,
  onConfigured: PropTypes.func.isRequired,
  onConnected: PropTypes.func.isRequired,
};
