import { useCallback, useEffect, useRef, useState } from "react";
import { Bell, Mail } from "lucide-react";

import { Card, CardContent, CardHeader, CardTitle } from "@/shared/components/ui/card";
import { Switch } from "@/shared/components/ui/switch";
import { useNotifications } from "@/shared/hooks/useNotifications";
import { notificationApi } from "@/shared/services/notificationApi";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";
import WorkspaceState from '@/shared/components/WorkspaceState';

const labels = {
  INFO: { title: "Information", hint: "Order fills, backtest completions, and status updates." },
  WARNING: { title: "Warnings", hint: "Low margin, skipped orders, and recoverable warnings." },
  CRITICAL: { title: "Critical alerts", hint: "Broker token expiry, live errors, feed drops, and position drift." },
};

export default function NotificationsTab() {
  const [preferences, setPreferences] = useState([]);
  const [loading, setLoading] = useState(true);
  const [savingKey, setSavingKey] = useState("");
  const [error, setError] = useState('');
  const locked = useRef(false);
  const { notify } = useNotifications();

  const loadPreferences = useCallback(async () => {
    try {
      setLoading(true);
      setError('');
      const response = await notificationApi.getPreferences();
      setPreferences(response.data);
    } catch (error) {
      setError(getApiErrorMessage(error, "Failed to load notification preferences"));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadPreferences();
  }, [loadPreferences]);

  const handleToggle = async (preference, field, enabled) => {
    if (locked.current) return;
    locked.current = true;
    const key = `${preference.type}:${field}`;
    setSavingKey(key);
    const prevValue = preference[field];
    setPreferences((current) => current.map((item) => item.id === preference.id ? { ...item, [field]: enabled } : item));
    try {
      await notificationApi.updatePreference(preference.id, { [field]: enabled });
      const channel = field === "email_enabled" ? "email alerts" : "in-app notifications";
      const meta = labels[preference.type]?.title || preference.type;
      notify.success(`${meta} ${channel} ${enabled ? "enabled" : "disabled"}`);
    } catch (error) {
      setPreferences((current) => current.map((item) => item.id === preference.id ? { ...item, [field]: prevValue } : item));
      notify.error(getApiErrorMessage(error, "Failed to update notification preference"));
    } finally {
      locked.current = false;
      setSavingKey("");
    }
  };

  if (loading || error) return <WorkspaceState loading={loading} error={error} title={loading ? 'Loading notification preferences' : undefined} onRetry={error ? loadPreferences : undefined} />;

  return (
    <div className="space-y-3">
      <div>
        <h2 className="text-xl font-semibold text-foreground">Notification Preferences</h2>
        <p className="mt-1 text-sm text-muted-foreground">Choose how you receive alerts in-app and via email. Critical live alerts default to Email ON.</p>
      </div>
      <div className="grid gap-3 md:grid-cols-3">
        {preferences.map((preference) => {
          const meta = labels[preference.type] || { title: preference.type, hint: "" };
          return (
            <Card key={preference.id} className="border-border bg-card">
              <CardHeader className="py-3">
                <CardTitle className="text-base text-foreground">{meta.title}</CardTitle>
                {meta.hint && <p className="text-xs text-muted-foreground">{meta.hint}</p>}
              </CardHeader>
              <CardContent className="divide-y divide-border border-t border-border py-0">
                <div className="flex items-center justify-between gap-3 py-3">
                  <div className="flex items-center gap-2 text-foreground">
                    <Bell className="h-4 w-4 shrink-0 text-brand" />
                    <span className="text-sm">In-app feed &amp; bell</span>
                  </div>
                  <Switch
                    aria-label={`${meta.title} in-app notifications`}
                    checked={Boolean(preference.in_app_enabled)}
                    onCheckedChange={(enabled) => handleToggle(preference, "in_app_enabled", enabled)}
                    disabled={Boolean(savingKey)}
                  />
                </div>
                <div className="flex items-center justify-between gap-3 py-3">
                  <div className="flex items-center gap-2 text-foreground">
                    <Mail className="h-4 w-4 shrink-0 text-brand" />
                    <span className="text-sm">Email alerts</span>
                  </div>
                  <Switch
                    aria-label={`${meta.title} email alerts`}
                    checked={Boolean(preference.email_enabled)}
                    onCheckedChange={(enabled) => handleToggle(preference, "email_enabled", enabled)}
                    disabled={Boolean(savingKey)}
                  />
                </div>
              </CardContent>
            </Card>
          );
        })}
        {!preferences.length && <div className="rounded-lg border border-border bg-card p-8 text-center text-muted-foreground">No notification preferences are available.</div>}
      </div>
    </div>
  );
}
