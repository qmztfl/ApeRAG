# Copyright 2025 ApeCloud, Inc.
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

"""Unit tests for the object-store backed novel content store."""

import pytest

from aperag.novel.content_store import NovelContentStore, content_extension
from aperag.objectstore.local import AsyncLocal, LocalConfig


def test_content_extension_mapping():
    assert content_extension("markdown") == "md"
    assert content_extension("MD") == "md"
    assert content_extension("text/plain") == "txt"
    assert content_extension("") == "txt"
    assert content_extension("AsciiDoc") == "asciidoc"


@pytest.fixture
def content_store(tmp_path):
    return NovelContentStore(store=AsyncLocal(LocalConfig(root_dir=str(tmp_path))))


def test_build_path_is_content_addressed(content_store):
    path = content_store.build_path("np1", "nc1", "abc123", "markdown")
    assert path == "novel/np1/nc1/abc123.md"


async def test_save_load_delete_roundtrip(content_store):
    path = await content_store.save_content("np1", "nc1", "hash1", "markdown", "你好 世界")

    assert path == "novel/np1/nc1/hash1.md"
    assert await content_store.content_exists(path) is True
    assert await content_store.load_content(path) == "你好 世界"

    await content_store.delete_content(path)
    assert await content_store.content_exists(path) is False


async def test_save_is_idempotent(content_store):
    path_a = await content_store.save_content("np1", "nc1", "hash1", "text", "same")
    path_b = await content_store.save_content("np1", "nc1", "hash1", "text", "same")

    assert path_a == path_b
    assert await content_store.load_content(path_a) == "same"


async def test_save_if_absent_reports_created_once(content_store):
    """``created`` is True only for the write that actually stored the object.

    The flag is what lets a failed database transaction decide whether it owns
    the freshly written object (and may delete it) — see ``ChapterRevisionService``.
    """
    path, created = await content_store.save_content_if_absent("np1", "nc1", "hash1", "markdown", "body")
    assert created is True

    same_path, created_again = await content_store.save_content_if_absent("np1", "nc1", "hash1", "markdown", "body")
    assert same_path == path
    assert created_again is False


async def test_load_missing_content_returns_none(content_store):
    assert await content_store.load_content(None) is None
    assert await content_store.load_content("novel/np1/nc1/missing.md") is None
