# backend/marketdata/urls.py
from django.urls import path

from . import oauth, views

urlpatterns = [
    path("fyers/login/", oauth.fyers_login, name="fyers_login"),
    path("fyers/callback/", oauth.fyers_callback, name="fyers_callback"),
    path("fyers/token/status/", oauth.fyers_token_status, name="fyers_token_status"),
    path("<str:provider_name>/login/", oauth.provider_login, name="marketdata_provider_login"),
    path("<str:provider_name>/callback/", oauth.provider_callback, name="marketdata_provider_callback"),
    path("<str:provider_name>/token/status/", oauth.provider_token_status, name="marketdata_provider_token_status"),
    path("candles/", views.candles, name="candles"),
    path("quotes/", views.quote_snapshots, name="quote_snapshots"),
]
