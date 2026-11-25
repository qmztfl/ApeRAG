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

"""Content-addressed storage for chapter bodies.

Chapter bodies are stored in the shared object store (local or S3) under a
content-addressed path so that identical content is never stored twice and a
revision row only keeps a small pointer (``content_path`` + ``content_hash``).
"""

import logging
import re
from typing import Optional, Tuple

from aperag.objectstore.base import AsyncObjectStore, get_async_object_store

logger = logging.getLogger(__name__)

# Maps a logical content format to a file extension used in the object path.
_FORMAT_EXTENSIONS = {
    "markdown": "md",
    "md": "md",
    "text": "txt",
    "txt": "txt",
    "plain": "txt",
    "text/plain": "txt",
    "html": "html",
    "json": "json",
}

_SAFE_EXTENSION = re.compile(r"[^a-zA-Z0-9]+")


def content_extension(content_format: str) -> str:
    """Resolve the file extension for a content format."""
    if not content_format:
        return "txt"
    normalized = content_format.strip().lower()
    if normalized in _FORMAT_EXTENSIONS:
        return _FORMAT_EXTENSIONS[normalized]
    sanitized = _SAFE_EXTENSION.sub("", normalized)
    return sanitized or "txt"


class NovelContentStore:
    """Thin async wrapper around :class:`AsyncObjectStore` for novel bodies."""

    PREFIX = "novel"

    def __init__(self, store: Optional[AsyncObjectStore] = None):
        self._store = store

    @property
    def store(self) -> AsyncObjectStore:
        if self._store is None:
            self._store = get_async_object_store()
        return self._store

    def build_path(self, project_id: str, chapter_id: str, content_hash: str, content_format: str) -> str:
        """Build a deterministic, content-addressed object path."""
        ext = content_extension(content_format)
        return f"{self.PREFIX}/{project_id}/{chapter_id}/{content_hash}.{ext}"

    async def save_content(
        self,
        project_id: str,
        chapter_id: str,
        content_hash: str,
        content_format: str,
        content: str,
    ) -> str:
        """Persist content and return the object path."""
        path, _created = await self.save_content_if_absent(
            project_id=project_id,
            chapter_id=chapter_id,
            content_hash=content_hash,
            content_format=content_format,
            content=content,
        )
        return path

    async def save_content_if_absent(
        self,
        project_id: str,
        chapter_id: str,
        content_hash: str,
        content_format: str,
        content: str,
    ) -> Tuple[str, bool]:
        """Persist content and report whether a new object was written.

        Returns ``(path, created)``. ``created`` is ``True`` only when this call
        actually wrote a new object; when the content-addressed path already
        exists the object is left untouched and ``created`` is ``False``. The
        flag is used by callers to decide whether a failed database transaction
        may safely clean up the object it just wrote (see ``ChapterRevisionService``).
        """
        path = self.build_path(project_id, chapter_id, content_hash, content_format)
        if await self.store.obj_exists(path):
            # Content-addressed: only one copy per (chapter, hash).
            return path, False
        await self.store.put(path, content.encode("utf-8"))
        return path, True

    async def load_content(self, path: Optional[str]) -> Optional[str]:
        """Load content by object path, returning ``None`` when unavailable."""
        if not path:
            return None
        result = await self.store.get(path)
        if result is None:
            return None
        stream, _size = result
        buffer = bytearray()
        async for chunk in stream:
            buffer.extend(chunk)
        return buffer.decode("utf-8")

    async def content_exists(self, path: Optional[str]) -> bool:
        if not path:
            return False
        return await self.store.obj_exists(path)

    async def delete_content(self, path: Optional[str]) -> None:
        if not path:
            return
        await self.store.delete(path)


novel_content_store = NovelContentStore()
