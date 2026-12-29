# Copyright 2025-2026 Arun Rajkumar
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tunables for the nightly review's scheduler, read from ``NIGHTLY_REVIEW_*`` variables."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class NightlyReviewConfig(BaseSettings):
    """How often the scheduler looks, and how late it still starts."""

    model_config = SettingsConfigDict(
        env_prefix="NIGHTLY_REVIEW_", env_file=".env", extra="ignore"
    )

    tick_seconds: int = Field(default=60, gt=0, description="How often the scheduler wakes.")
    window_hours: int = Field(
        default=4,
        gt=0,
        description="How long after its time a review still starts, or a message still goes.",
    )
    stuck_after_hours: int = Field(
        default=6, gt=0, description="A run still unfinished after this counts as failed."
    )
