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

"""Which files the nightly review reads next."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.services.nightly_review.areas import (
    MAX_BYTES,
    MAX_FILES,
    SourceFile,
    is_reviewable,
    pick_area,
)

FIRST = date(2030, 3, 1)


def _files(count: int, folder: str = "app", size: int = 100) -> list[SourceFile]:
    return [SourceFile(f"{folder}/f{i:03d}.py", size) for i in range(count)]


@pytest.mark.parametrize(
    ("path", "size", "read"),
    [
        ("app/a.py", 10, True),
        ("app/a.py", 0, False),
        ("app/a.py", 400_000, False),
        ("tests/test_a.py", 10, False),
        ("README.md", 10, False),
        ("package-lock.json", 10, False),
        ("logo.bin", 10, False),
    ],
)
def test_only_code_customers_run_is_read(path: str, size: int, read: bool) -> None:
    assert is_reviewable(SourceFile(path, size)) is read


def test_every_file_is_read_once_before_any_is_read_again() -> None:
    files = _files(30, "app") + _files(30, "app/api") + _files(7, "web")
    read: dict[str, date] = {}
    nights = 0
    while len(read) < len(files):
        area = pick_area(files, read)
        assert area is not None and 0 < len(area.files) <= MAX_FILES
        assert not set(area.files) & set(read)
        read.update(dict.fromkeys(area.files, FIRST + timedelta(days=nights)))
        nights += 1
    # Then it starts over with the part read longest ago.
    again = pick_area(files, read)
    assert again is not None and all(read[path] == FIRST for path in again.files)


def test_a_part_stays_small_enough_to_read() -> None:
    area = pick_area(_files(10, size=MAX_BYTES // 3), {})
    assert area is not None and len(area.files) == 3
    alone = pick_area(_files(2, size=MAX_BYTES + 1), {})
    assert alone is not None and len(alone.files) == 1


def test_an_area_is_named_after_its_folder() -> None:
    area = pick_area([SourceFile("app/api/a.py", 1), SourceFile("app/core/b.py", 1)], {})
    assert area is not None and area.name == "app"
    assert pick_area([SourceFile("README.md", 1)], {}) is None
