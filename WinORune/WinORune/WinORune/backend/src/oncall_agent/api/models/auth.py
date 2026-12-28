"""Authentication and setup-related API models."""

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from src.oncall_agent.models.api_key import LLMProvider


class SetupRequirementType(str, Enum):
    """Types of setup requirements for a user."""
    LLM_CONFIG = "llm_config"
    PAGERDUTY = "pagerduty"
    KUBERNETES = "kubernetes"
    GITHUB = "github"
    NOTION = "notion"
    GRAFANA = "grafana"


class LLMConfigRequest(BaseModel):
    """Request to store an LLM configuration."""

    provider: str
    api_key: str = Field(..., min_length=1, description="The API key to store")
    key_name: str | None = None
    model: str | None = None


class ValidationResult(BaseModel):
    """Result of validating a configuration item."""

    validation_type: str
    target: str
    is_successful: bool
    error_message: str | None = None


class SetupRequirement(BaseModel):
    """A single setup requirement with completion status."""

    requirement_type: str
    is_required: bool
    is_completed: bool
    completed_at: datetime | None = None


class SetupStatusResponse(BaseModel):
    """Setup completion status for a user."""

    is_setup_complete: bool
    llm_configured: bool
    llm_provider: str | None = None
    integrations_configured: dict[str, bool] = Field(default_factory=dict)
    setup_requirements: list[SetupRequirement] = Field(default_factory=list)
    missing_requirements: list[str] = Field(default_factory=list)
    setup_progress_percentage: float = 0.0


class UserWithSetup(BaseModel):
    """User information together with setup status."""

    id: int
    email: str
    name: str
    role: str = "user"
    llm_provider: str | None = None
    llm_model: str | None = None
    is_setup_complete: bool = False
    setup_completed_at: datetime | None = None
    last_validation_at: datetime | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


__all__ = [
    "LLMProvider",
    "LLMConfigRequest",
    "SetupRequirement",
    "SetupRequirementType",
    "SetupStatusResponse",
    "UserWithSetup",
    "ValidationResult",
]