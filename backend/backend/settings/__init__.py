"""Dynamic settings package loader preserving DJANGO_SETTINGS_MODULE='backend.settings'."""
from .base import QUANTNEST_DEPLOYMENT_MODE as _MODE

if _MODE == "development":
    from .development import *  # noqa: F401, F403
elif _MODE == "private":
    from .private import *  # noqa: F401, F403
else:
    from .public import *  # noqa: F401, F403
