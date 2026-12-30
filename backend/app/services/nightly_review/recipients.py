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

"""Keeps the org's list of recipients right when two members turn out to be one."""

import uuid

from sqlalchemy.orm.attributes import flag_modified

from app.models.organization import Organization
from app.services.org_settings import get_code_review_settings


def repoint_recipient(org: Organization, source: uuid.UUID, target: uuid.UUID) -> None:
    """Put the surviving member on the list in the merged one's place."""
    review = get_code_review_settings(org.config)
    if source not in review.nightly.recipient_ids:
        return
    swapped = [target if who == source else who for who in review.nightly.recipient_ids]
    review.nightly.recipient_ids = list(dict.fromkeys(swapped))
    org.config = {**(org.config or {}), "code_review": review.model_dump(mode="json")}
    flag_modified(org, "config")
