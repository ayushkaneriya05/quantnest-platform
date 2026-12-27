"""QuantNest base settings shared across development, public, and private modes."""
import os
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

from celery.schedules import crontab
from common.enums import ExecutionScope
from corsheaders.defaults import default_headers
from decouple import Csv, config

BASE_DIR = Path(__file__).resolve().parent.parent.parent

SECRET_KEY = config("SECRET_KEY")
DEBUG = config("DEBUG", default=False, cast=bool)
FRONTEND_URL = str(config("FRONTEND_URL", default="http://localhost:5173"))
BACKEND_URL = str(config("BACKEND_URL", default="http://localhost:8000"))
ALLOWED_HOSTS = config("ALLOWED_HOSTS", default="127.0.0.1,localhost", cast=Csv())

REDIS_URL = config("REDIS_URL", default="redis://127.0.0.1:6379/0")
CELERY_BROKER_URL = REDIS_URL
RUNTIME_REDIS_URL = config("RUNTIME_REDIS_URL", default=REDIS_URL)
CHANNEL_REDIS_URL = config("CHANNEL_REDIS_URL", default=config("CACHE_URL", default=REDIS_URL))
REDIS_MAX_CONNECTIONS = config("REDIS_MAX_CONNECTIONS", default=128, cast=int)

EXECUTION_WORKERS = config("EXECUTION_WORKERS", default=4, cast=int)
if EXECUTION_WORKERS < 1:
    raise ValueError("EXECUTION_WORKERS must be positive.")

EXECUTION_ENABLED_SCOPES = set(Csv()(config("EXECUTION_ENABLED_SCOPES", default=ExecutionScope.PAPER)))
if not EXECUTION_ENABLED_SCOPES or not EXECUTION_ENABLED_SCOPES <= set(ExecutionScope.values):
    raise ValueError("EXECUTION_ENABLED_SCOPES must contain paper, live or both")

MARKET_DATA_PROVIDER = config("MARKET_DATA_PROVIDER", default="fyers")

# One execution bound shared by admission, worker and tool gateway.
RESEARCH_TIMEOUT_SECONDS = 600
RESEARCH_CONTEXT_CHARACTERS = config("RESEARCH_CONTEXT_CHARACTERS", default=100000, cast=int)
RESEARCH_SERVICE_URL = config("RESEARCH_SERVICE_URL", default="http://127.0.0.1:8001")
RESEARCH_SERVICE_TOKEN = config("RESEARCH_SERVICE_TOKEN", default="")

INSTALLED_APPS = [
    "backend.admin_config.QuantNestAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "users",
    "django_otp",
    "django_otp.plugins.otp_totp",
    "django.contrib.sites",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
    "dj_rest_auth",
    "dj_rest_auth.registration",
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework.authtoken",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "channels",
    # QuantNest domain apps
    "trading",
    "marketdata",
    "common",
    "strategies",
    "instruments",
    "backtesting",
    "execution",
    "paper_trading",
    "brokers",
    "live_trading",
    "analytics",
    "trade_journal",
    "notifications",
    "research",
    "audit",
    "commercial",
    "customer_support",
]

QUANTNEST_DEPLOYMENT_MODE = config("QUANTNEST_DEPLOYMENT_MODE", default="public")
if QUANTNEST_DEPLOYMENT_MODE not in {"development", "public", "private"}:
    raise ValueError("QUANTNEST_DEPLOYMENT_MODE must be development, public or private")
if QUANTNEST_DEPLOYMENT_MODE == "public" and ExecutionScope.LIVE in EXECUTION_ENABLED_SCOPES:
    raise ValueError("Public deployment requires EXECUTION_ENABLED_SCOPES=paper")

QUANTNEST_LEGAL_NAME = config("QUANTNEST_LEGAL_NAME", default="QuantNest")
QUANTNEST_SUPPORT_EMAIL = config("QUANTNEST_SUPPORT_EMAIL", default="support@quantnest.local")
QUANTNEST_SUPPORT_HOURS = config(
    "QUANTNEST_SUPPORT_HOURS",
    default="Monday–Friday, 10:00–18:00 Asia/Kolkata; no response-time SLA",
)
BILLING_ENABLED = QUANTNEST_DEPLOYMENT_MODE != "private" and config("BILLING_ENABLED", default=False, cast=bool)
BILLING_TAX_BPS = config("BILLING_TAX_BPS", default=0, cast=int)
BILLING_TAX_ID = config("BILLING_TAX_ID", default="")
RAZORPAY_KEY_ID = config("RAZORPAY_KEY_ID", default="")
RAZORPAY_KEY_SECRET = config("RAZORPAY_KEY_SECRET", default="")
RAZORPAY_WEBHOOK_SECRET = config("RAZORPAY_WEBHOOK_SECRET", default="")
RAZORPAY_PREVIOUS_WEBHOOK_SECRET = config("RAZORPAY_PREVIOUS_WEBHOOK_SECRET", default="")
TURNSTILE_SECRET_KEY = config("TURNSTILE_SECRET_KEY", default="")
TURNSTILE_HOSTNAMES = config("TURNSTILE_HOSTNAMES", default=urlparse(FRONTEND_URL).hostname or "localhost", cast=Csv())
QUANTNEST_PROXY_TOKEN = config("QUANTNEST_PROXY_TOKEN", default="")
if QUANTNEST_DEPLOYMENT_MODE == "public" and not QUANTNEST_PROXY_TOKEN:
    raise ValueError("Public deployment requires QUANTNEST_PROXY_TOKEN to authenticate edge ingress.")
CREDENTIAL_ENCRYPTION_KEYS = config("CREDENTIAL_ENCRYPTION_KEYS", default="", cast=Csv())

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "backend.middleware.ingress.TrustedIngressMiddleware",
    "audit.middleware.AuditContextMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django_otp.middleware.OTPMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ASGI_APPLICATION = "backend.asgi.application"

# FYERS market-data & broker OAuth config
FYERS_CLIENT_ID = config("FYERS_CLIENT_ID", default="")
FYERS_SECRET = config("FYERS_SECRET", default="")
FYERS_REDIRECT_URI = config("FYERS_REDIRECT_URI", default=f"{BACKEND_URL.rstrip('/')}/api/v1/market/fyers/callback/")
BROKER_FYERS_REDIRECT_URI = config(
    "BROKER_FYERS_REDIRECT_URI",
    default=f"{BACKEND_URL.rstrip('/')}/api/v1/brokers/credentials/fyers/callback/",
)
BROKER_ZERODHA_REDIRECT_URI = config(
    "BROKER_ZERODHA_REDIRECT_URI",
    default=f"{BACKEND_URL.rstrip('/')}/api/v1/brokers/credentials/zerodha/callback/",
)

# PubSub channel layer on volatile redis-cache avoids polling lists & protects persistent Redis.
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.pubsub.RedisPubSubChannelLayer",
        "CONFIG": {
            "hosts": [CHANNEL_REDIS_URL],
            "capacity": 2000,
        },
    }
}

SITE_ID = config("SITE_ID", default=1, cast=int)
AUTH_USER_MODEL = "users.User"

SOCIALACCOUNT_PROVIDERS = {
    "google": {
        "SCOPE": ["profile", "email"],
        "AUTH_PARAMS": {"access_type": "online"},
    }
}

CORS_ALLOWED_ORIGINS = [FRONTEND_URL]
CORS_ALLOW_HEADERS = [*default_headers, "idempotency-key"]
CSRF_TRUSTED_ORIGINS = [FRONTEND_URL]

SECURE_SSL_REDIRECT = not DEBUG
SECURE_REDIRECT_EXEMPT = [r"^api/v1/research/tools/$", r"^health/", r"^livez$", r"^readyz$", r"^metrics/$"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https") if QUANTNEST_PROXY_TOKEN else None
USE_X_FORWARDED_HOST = bool(QUANTNEST_PROXY_TOKEN)
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG

SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True

_DRF_RENDERERS = ("backend.middleware.api_responses.APIJSONRenderer",)
if DEBUG:
    _DRF_RENDERERS += ("backend.middleware.api_responses.APIBrowsableRenderer",)

REST_FRAMEWORK = {
    "NUM_PROXIES": 0,
    "DEFAULT_RENDERER_CLASSES": _DRF_RENDERERS,
    "DEFAULT_PARSER_CLASSES": (
        "backend.middleware.api_responses.ObjectJSONParser",
        "rest_framework.parsers.FormParser",
        "rest_framework.parsers.MultiPartParser",
    ),
    "EXCEPTION_HANDLER": "backend.middleware.api_responses.api_exception_handler",
    "DEFAULT_AUTHENTICATION_CLASSES": ("users.authentication.SafeJWTAuthentication",),
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "1000/hour",
        "user": "10000/hour",
    },
}

REST_AUTH = {
    "SESSION_LOGIN": False,
    "USE_JWT": True,
    "JWT_AUTH_HTTPONLY": True,
    "JWT_AUTH_COOKIE": "quantnest-auth",
    "JWT_AUTH_REFRESH_COOKIE": "quantnest-refresh-session",
    "JWT_AUTH_SAMESITE": "Lax",
    "JWT_AUTH_SECURE": not DEBUG,
    "JWT_AUTH_REFRESH_COOKIE_PATH": "/api/v1/users/",
    "JWT_AUTH_COOKIE_USE_CSRF": True,
    "JWT_TOKEN_CLAIMS_SERIALIZER": "users.serializers.CustomTokenObtainPairSerializer",
    "OLD_PASSWORD_FIELD_ENABLED": True,
    "REGISTER_SERIALIZER": "users.serializers.CustomRegisterSerializer",
}

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]

ACCOUNT_LOGIN_METHODS = {"username", "email"}
ACCOUNT_SIGNUP_FIELDS = ["first_name*", "last_name*", "username*", "email*", "password1*", "password2*"]
ACCOUNT_EMAIL_VERIFICATION = "optional"
ACCOUNT_CONFIRM_EMAIL_ON_GET = False
ACCOUNT_EMAIL_SUBJECT_PREFIX = "[QuantNest] "
LOGIN_URL = FRONTEND_URL + "/login"

EMAIL_BACKEND = config("EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = config("EMAIL_HOST", default="smtp-relay.brevo.com")
EMAIL_PORT = config("EMAIL_PORT", default=587, cast=int)
EMAIL_HOST_USER = config("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = config("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = config("EMAIL_USE_TLS", default=True, cast=bool)
EMAIL_TIMEOUT = 15
DEFAULT_FROM_EMAIL = config("DEFAULT_FROM_EMAIL", default="")
ACCOUNT_ADAPTER = "users.adapters.CustomAccountAdapter"

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "AUTH_HEADER_TYPES": ("Bearer",),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "CHECK_REVOKE_TOKEN": True,
    "TOKEN_OBTAIN_SERIALIZER": "users.serializers.CustomTokenObtainPairSerializer",
}

_REDIS_POOL_OPTS = {
    "socket_connect_timeout": 3,
    "socket_timeout": 5,
    "retry_on_timeout": True,
    "max_connections": REDIS_MAX_CONNECTIONS,
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": config("CACHE_URL", default=REDIS_URL),
        "TIMEOUT": 300,
        "OPTIONS": dict(_REDIS_POOL_OPTS),
    },
    "marketdata": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": config("MARKET_CACHE_URL", default="redis://localhost:6379/2"),
        "TIMEOUT": 60,
        "OPTIONS": dict(_REDIS_POOL_OPTS),
    },
    "research": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": config("RESEARCH_CACHE_URL", default="redis://localhost:6379/3"),
        "TIMEOUT": 660,
        "OPTIONS": dict(_REDIS_POOL_OPTS),
    },
}

CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_TASK_IGNORE_RESULT = True
CELERY_RESULT_EXPIRES = None
CELERY_TIMEZONE = "Asia/Kolkata"
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BROKER_TRANSPORT_OPTIONS = {
    "visibility_timeout": 3600,
    "max_retries": 3,
}
CELERY_WORKER_POOL = "prefork"
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_TASK_SOFT_TIME_LIMIT = 60 * 25
CELERY_TASK_TIME_LIMIT = 60 * 30
CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_TASK_ROUTES = {
    "backtesting.*": {"queue": "compute"},
    "marketdata.*": {"queue": "marketdata"},
    "instruments.*": {"queue": "marketdata"},
    "live_trading.*": {"queue": "live"},
    "research.start_research": {"queue": "research"},
}
CELERY_BEAT_SCHEDULE = {
    "customer-content-retention": {"task": "customer_support.retention", "schedule": 300.0},
    "commercial-reconcile": {"task": "commercial.reconcile", "schedule": 300.0},
    "runtime-retention": {"task": "common.prune_execution_commands", "schedule": crontab(hour=2, minute=15)},
    "brokers-prune-stale-logs": {"task": "common.prune_broker_telemetry", "schedule": crontab(hour=2, minute=45)},
    "users-cleanup-expired-sessions": {"task": "users.cleanup_expired_sessions", "schedule": crontab(hour=3, minute=0)},
    "research-expire-abandoned-runs": {"task": "research.expire_runs", "schedule": 60.0},
    "backtesting-reap-orphaned-runs": {"task": "backtesting.reap_orphaned_runs", "schedule": 300.0},
    "instruments-sync-fyers-master-nightly": {"task": "instruments.sync_fyers_master", "schedule": crontab(hour=6, minute=0)},
    "live-trading-reconcile-oms": {"task": "live_trading.reconcile_all_active_accounts", "schedule": 60},
    "brokers-remind-expired-sessions": {
        "task": "brokers.remind_expired_sessions",
        "schedule": crontab(hour=8, minute=30, day_of_week="1-5"),
    },
    "marketdata-reconcile-daily-market-data": {
        "task": "marketdata.reconcile_daily_market_data",
        "schedule": crontab(hour=23, minute=55),
    },
    "common-sync-market-holidays-daily": {
        "task": "common.sync_market_holidays",
        "schedule": crontab(hour=0, minute=5),
    },
}
if "live" not in EXECUTION_ENABLED_SCOPES:
    CELERY_BEAT_SCHEDULE.pop("live-trading-reconcile-oms", None)
    CELERY_BEAT_SCHEDULE.pop("brokers-remind-expired-sessions", None)
if QUANTNEST_DEPLOYMENT_MODE == "private":
    CELERY_BEAT_SCHEDULE.pop("commercial-reconcile", None)

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    }
]

_DISABLE_SS_CURSORS = config("DB_DISABLE_SERVER_SIDE_CURSORS", default=False, cast=bool)
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": config("DB_NAME"),
        "USER": config("DB_USER"),
        "PASSWORD": config("DB_PASSWORD"),
        "HOST": config("DB_HOST", default="127.0.0.1"),
        "PORT": config("DB_PORT", default="5432"),
        "CONN_MAX_AGE": config("DB_CONN_MAX_AGE", default=0 if _DISABLE_SS_CURSORS else 60, cast=int),
        "CONN_HEALTH_CHECKS": True,
        "DISABLE_SERVER_SIDE_CURSORS": _DISABLE_SS_CURSORS,
        "OPTIONS": {"connect_timeout": 5},
    }
}

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
CORS_ALLOW_CREDENTIALS = True

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

_LOG_FORMATTER = "verbose" if DEBUG else "json"
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {"format": "{levelname} {asctime} {module} {message}", "style": "{"},
        "json": {"()": "common.observability.StructuredJSONFormatter"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": _LOG_FORMATTER},
    },
    "root": {"handlers": ["console"], "level": os.environ.get("QUANTNEST_LOG_LEVEL", "INFO")},
    "filters": {"redact_broker_callback": {"()": "common.observability.RedactBrokerCallbackQuery"}},
    "loggers": {
        "django": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        **({"uvicorn.access": {"handlers": ["console"], "level": "INFO", "propagate": False,
                              "filters": ["redact_broker_callback"]}} if DEBUG else {}),
    },
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
ROOT_URLCONF = "backend.urls"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
