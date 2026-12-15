from pydantic import BaseModel, ConfigDict, Field
from pydantic import EmailStr


class AgentPreferenceIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    preference_text: str = Field(min_length=1, max_length=1000)


class AgentFeedbackIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    command_id: int = Field(ge=1)
    rating: str = Field(pattern='^(helpful|not_helpful)$')
    comment: str | None = Field(default=None, max_length=500)


class NotificationEmailPreferenceIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    recipient_mode: str = Field(pattern='^(account|custom)$')
    custom_email: EmailStr | None = None


class NotificationEmailVerifyIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field(min_length=32, max_length=128)
