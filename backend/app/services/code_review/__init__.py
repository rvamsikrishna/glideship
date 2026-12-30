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

"""Automated pull request review, and the people-side workflow around it.

The review itself (``pipeline``) runs several independent reviewers over a
checkout of the PR, has separate verifiers try to disprove what they found,
and posts what survives. Around it: ``trigger`` starts it, ``assignment``
asks a person once it's done, ``approval`` decides when a BUD may move on,
and ``tracking`` / ``misses`` / ``insights`` record how reviews go.
"""
