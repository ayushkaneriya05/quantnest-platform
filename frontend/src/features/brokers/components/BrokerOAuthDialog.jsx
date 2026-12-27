import { BrokerLogo } from "@/shared/components/BrokerLogo";
import { LoaderMark } from '@/shared/components/ui/global-loader';
import { useState } from "react";
import PropTypes from "prop-types";
import { Copy, ExternalLink } from "lucide-react";
import { Button } from "@/shared/components/ui/button";
import { Input } from "@/shared/components/ui/input";
import { Label } from "@/shared/components/ui/label";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/shared/components/ui/dialog";
import { useNotifications } from "@/shared/hooks/useNotifications";
import { brokersApi } from "@/shared/services/brokersApi";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";

export default function BrokerOAuthDialog({ provider, onClose, onConnect }) {
  const { notify } = useNotifications();
  const zerodha = provider.broker_name === "ZERODHA";
  const appIdLabel = zerodha ? "API key" : "App ID";
  const secretLabel = zerodha ? "API secret" : "App Secret";
  const [clientId, setClientId] = useState(provider.client_id);
  const [secret, setSecret] = useState("");
  const [savedClientId, setSavedClientId] = useState(provider.configured ? provider.client_id : null);
  const [saving, setSaving] = useState(false);
  const needsSecret = clientId.trim() !== savedClientId;
  const configurationError = provider.connection.configuration_error;

  const submit = async (event) => {
    event.preventDefault();
    try {
      setSaving(true);
      const { data } = await brokersApi.configureBroker({
        broker_name: provider.broker_name, client_id: clientId.trim(), api_secret: secret.trim(),
      });
      setSecret("");
      setSavedClientId(data.client_id);
      await onConnect(data.id);
    } catch (error) {
      notify.error(getApiErrorMessage(error, "Could not configure your broker app."));
    } finally {
      setSaving(false);
    }
  };

  const copyCallback = async () => {
    try {
      await navigator.clipboard.writeText(provider.connection.redirect_uri);
      notify.success("Callback URL copied.");
    } catch {
      notify.error("Could not copy. Select and copy the callback URL shown below.");
    }
  };

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !saving) onClose(); }}>
      <DialogContent className="sm:max-w-xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2"><BrokerLogo broker={provider.broker_name} size={28} />Your {provider.display_name} app</DialogTitle>
          <DialogDescription>Connect your trading account using your own {provider.display_name} developer app.</DialogDescription>
        </DialogHeader>
        {configurationError && <p role="alert" className="text-sm text-loss">{configurationError}</p>}
        <div className="rounded-xl border bg-muted/30 p-3 text-sm">
          <ol className="list-decimal space-y-2 pl-4 text-muted-foreground">
            <li>{zerodha ? "Create an app in the Kite Connect Developer Console." : "Create an individual app in the FYERS API dashboard."}</li>
            <li>Register the callback URL below and your execution server’s static outbound IP{zerodha ? " in your Kite developer profile" : ""}.</li>
            <li>{zerodha ? "Copy the API key and secret into this form." : "Enable Order Placement permissions, then enter the app credentials below."}</li>
          </ol>
          <a className="mt-3 inline-flex items-center gap-1 font-medium text-primary" href={zerodha ? "https://kite.trade/docs/connect/v3/user/" : "https://fyers.in/api-docs/v3/getting-started/create-an-app/individual-app/"} target="_blank" rel="noreferrer">{provider.display_name} setup instructions<ExternalLink className="h-3.5 w-3.5" /></a>
        </div>
        <div className="space-y-2">
          <Label htmlFor="broker-callback">Callback URL</Label>
          <div className="flex gap-2">
            <Input id="broker-callback" readOnly value={provider.connection.redirect_uri || ""} className="min-w-0 font-mono text-xs" />
            <Button type="button" variant="outline" size="icon" aria-label="Copy callback URL" onClick={copyCallback} disabled={Boolean(configurationError)}><Copy className="h-4 w-4" /></Button>
          </div>
        </div>
        <form onSubmit={submit} className="space-y-3">
          <div className="space-y-2">
            <Label htmlFor="broker-app-id">{appIdLabel}</Label>
            <Input id="broker-app-id" value={clientId} onChange={(event) => setClientId(event.target.value)} required maxLength={120} autoComplete="off" spellCheck={false} disabled={saving} />
            <p className="text-xs text-muted-foreground">{zerodha ? "Use the API key from the Kite developer app." : "Use the complete App ID from your API dashboard, including its suffix."}</p>
          </div>
          <div className="space-y-2">
            <Label htmlFor="broker-app-secret">{secretLabel}</Label>
            <Input id="broker-app-secret" type="password" value={secret} onChange={(event) => setSecret(event.target.value)} required={needsSecret} maxLength={512} autoComplete="new-password" placeholder={needsSecret ? undefined : "Leave blank to keep the saved secret"} disabled={saving} />
            <p className="text-xs text-muted-foreground">QuantNest stores the secret encrypted. Enter your trading password and OTP on {provider.display_name}.</p>
          </div>
          <p className="text-xs text-muted-foreground">{provider.display_name} sessions expire at {zerodha ? "6:00" : "6:30"} am IST. Use Reconnect to sign in again.</p>
          <p className="text-xs text-muted-foreground">Changing app credentials requires stopped live sessions, no open positions and settled orders. Your next sign-in must belong to the same linked trading account.</p>
          <div className="flex justify-end gap-2 border-t pt-4">
            <Button type="button" variant="outline" onClick={onClose} disabled={saving}>Cancel</Button>
            <Button type="submit" disabled={saving || Boolean(configurationError)}>{saving && <LoaderMark className="mr-2 h-4 w-4" />}Save and connect</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

BrokerOAuthDialog.propTypes = {
  provider: PropTypes.object.isRequired,
  onClose: PropTypes.func.isRequired,
  onConnect: PropTypes.func.isRequired,
};
