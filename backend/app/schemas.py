from typing import List

from pydantic import BaseModel, Field


class JobStartRequest(BaseModel):
    """Same fields as `socialwatch add-topic`: starting a job means creating/extending a
    topic, which the always-running background workers then collect on their own schedule.
    """
    category: str
    subcategory: str
    keywords: List[str] = Field(default_factory=list)
    hashtags: List[str] = Field(default_factory=list)
    telegram_channels: List[str] = Field(default_factory=list)
    instagram_accounts: List[str] = Field(default_factory=list)
    facebook_pages: List[str] = Field(default_factory=list)
    trigger_immediate: bool = True
