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

"""The repository's main branch as the nightly review reads it."""

import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from app.services.code_review.checkout import (
    add_checkout,
    drop_agent_config,
    git,
    remove_checkout,
)
from app.services.code_review.types import ReviewWorkspace
from app.services.code_review.workspace import MATERIAL_DIR
from app.services.nightly_review.areas import SourceFile


async def list_files(repo_path: str, head: str) -> list[SourceFile]:
    """Every file at ``head`` with its size. ``-z`` keeps odd names intact."""
    listed = await git(["ls-tree", "-r", "-l", "-z", head], repo_path)
    files: list[SourceFile] = []
    for entry in listed.split("\0"):
        # "<mode> blob <sha> <size>\t<path>"; a submodule has "-" for its size.
        info, _, path = entry.partition("\t")
        size = info.split()[-1] if info else ""
        if path and size.isdigit():
            files.append(SourceFile(path, int(size)))
    return files


@asynccontextmanager
async def open_checkout(repo_path: str, head: str) -> AsyncIterator[ReviewWorkspace]:
    """The main branch in a folder of its own; always cleaned up after."""
    checkout = await add_checkout(repo_path, "nightly", head)
    try:
        await drop_agent_config(repo_path, checkout, head)
        folder = checkout / MATERIAL_DIR
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        yield ReviewWorkspace(
            path=checkout,
            head_sha=head,
            base_sha=head,
            diff_hash="",
            files=(),
            chunks=(),
            guidance=(),
        )
    finally:
        await remove_checkout(repo_path, checkout)
