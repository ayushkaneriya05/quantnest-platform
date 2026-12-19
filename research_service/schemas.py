from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ToolDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    description: str
    parameters: dict[str, Any]


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1)
    run_token: str = Field(min_length=1, max_length=1000)
    as_of: str
    context: dict[str, Any]
    tools: list[ToolDefinition] = Field(default_factory=list)
    deadline: float
    history: list[dict[str, Any]] = Field(default_factory=list)


class ResearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str = Field(min_length=1)
    evidence_ids: list[str] = Field(default_factory=list)
    draft_evidence_id: str | None = None
    next_steps: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    clarification_questions: list[str] = Field(default_factory=list)
    artifact_refs: list[str] = Field(default_factory=list)
    proposed_actions: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("answer")
    @classmethod
    def nonempty_answer(cls, value):
        if not value.strip():
            raise ValueError("Provide a nonempty answer.")
        return value

    @field_validator("proposed_actions", mode="before")
    @classmethod
    def optional_actions(cls, value):
        # Action proposals are optional. Django independently validates their
        # meaning; malformed proposals must not discard a well-formed answer.
        if not isinstance(value, list):
            return []
        return [item for item in value if isinstance(item, dict)]


class WebResearchRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    query: str = Field(min_length=1, max_length=500)
    urls: list[str] = Field(default_factory=list, max_length=5)

    @field_validator('urls')
    @classmethod
    def public_urls(cls, values):
        import ipaddress
        from urllib.parse import urlparse

        for value in values:
            if not isinstance(value, str) or len(value) > 2048:
                raise ValueError('Use public HTTP or HTTPS URLs (max 2048 chars).')
            parsed = urlparse(value)
            host = (parsed.hostname or '').strip().lower().rstrip('.')
            if parsed.scheme not in ('http', 'https') or not host:
                raise ValueError('Use public HTTP or HTTPS URLs for provider retrieval.')
            if parsed.username or parsed.password:
                raise ValueError('URLs containing embedded credentials are not permitted.')
            if host in {'localhost', 'metadata.google.internal'} or host.endswith(('.local', '.internal', '.localhost')):
                raise ValueError('Internal or loopback hosts are not permitted.')
            try:
                ip = ipaddress.ip_address(host)
                if not ip.is_global or ip.is_multicast or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                    raise ValueError('Non-public IP addresses are not permitted.')
            except ValueError as exc:
                if 'Non-public' in str(exc):
                    raise
                # Domain name: require a public FQDN with at least one dot (blocks Docker service names like "api", "redis").
                if '.' not in host:
                    raise ValueError('Internal service hostnames are not permitted.')
        return values
