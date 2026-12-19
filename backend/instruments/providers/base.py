"""Base contract for pluggable instrument-master sync providers."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class BaseInstrumentMasterProvider(ABC):
    """Provider-neutral contract for downloading and normalizing symbol masters."""

    provider_name: str
    SOURCES: dict[str, str]
    SOURCE_FILTERS: dict[str, dict[str, Any]]

    @classmethod
    @abstractmethod
    def download(cls, source: str) -> dict[str, Any]: ...

    @classmethod
    @abstractmethod
    def map_entry(cls, provider_symbol: str, row: dict[str, Any]) -> dict[str, Any]: ...
