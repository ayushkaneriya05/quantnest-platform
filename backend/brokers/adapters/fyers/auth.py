"""FYERS OAuth used by both trading credentials and the market-data source."""
from datetime import datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

import requests
from fyers_apiv3 import fyersModel

from ...transport import http

FYERS_API_URL = "https://api-t1.fyers.in/api/v3"


class FyersAuth:
    """Individual-app OAuth, parameterized for the source or an owner's trading app."""
    def __init__(self, client_id: str, secret: str, redirect_uri: str):
        if not client_id or not secret or not redirect_uri:
            raise ValueError("Configure the FYERS App ID, App Secret and redirect URI before connecting.")
        self.client_id = client_id
        self.secret = secret
        self.redirect_uri = redirect_uri

    def _session_model(self, state: str):
        return fyersModel.SessionModel(
            client_id=self.client_id, secret_key=self.secret, redirect_uri=self.redirect_uri,
            response_type="code", grant_type="authorization_code", state=state,
        )

    def authorization_url(self, state: str) -> str:
        return self._session_model(state).generate_authcode()

    def exchange_code(self, auth_code: str) -> dict:
        # The SDK's token exchange has no network timeout. Use its exact V3
        # request contract with bounded transport for both source and broker OAuth.
        try:
            reply = http.post(FYERS_API_URL + "/validate-authcode", json={
                "grant_type": "authorization_code",
                "appIdHash": sha256(f"{self.client_id}:{self.secret}".encode()).hexdigest(),
                "code": auth_code,
            }, timeout=(5, 10), allow_redirects=False)
            reply.raise_for_status()
            response = reply.json()
        except (requests.RequestException, ValueError) as exc:
            raise ValueError("FYERS authorization is temporarily unavailable. Start a new sign-in and retry.") from exc
        if not isinstance(response, dict) or response.get("s") != "ok":
            raise ValueError("FYERS did not accept the authorization code. Start a new sign-in.")
        token = response.get("access_token")
        if not isinstance(token, str) or not token:
            raise ValueError("FYERS did not return an access token. Start a new sign-in.")
        # FYERS documents a daily 06:30 IST boundary, not an expires_in field.
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        expiry = now.replace(hour=6, minute=30, second=0, microsecond=0)
        if expiry <= now:
            expiry += timedelta(days=1)
        return {"access_token": token, "expires_at": expiry}
