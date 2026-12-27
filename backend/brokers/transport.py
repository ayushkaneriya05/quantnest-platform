"""Pooled HTTP for broker calls with no cookie sharing or automatic retries."""
from http.cookiejar import DefaultCookiePolicy

import requests
from requests.adapters import HTTPAdapter


class RejectCookies(DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return False


http = requests.Session()
http.cookies.set_policy(RejectCookies())
http.mount("https://", HTTPAdapter(pool_connections=16, pool_maxsize=32, max_retries=0))
