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

"""Business service for novel volumes."""

import logging
from typing import List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    NovelVolumeNotFoundException,
    NovelVolumeNumberConflictException,
    ValidationException,
)
from aperag.novel.models import NovelVolume

logger = logging.getLogger(__name__)


class NovelVolumeService:
    def __init__(self, session: AsyncSession = None):
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)

    async def _ensure_project_owner(self, project_id: str, user_id: str) -> None:
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)

    async def _resolve_volume(self, volume_id: str, user_id: str) -> NovelVolume:
        volume = await self.db_ops.get_novel_volume(volume_id)
        if volume is None:
            raise NovelVolumeNotFoundException(volume_id)
        # Ownership is derived from the owning project.
        await self._ensure_project_owner(volume.project_id, user_id)
        return volume

    async def create_volume(
        self,
        project_id: str,
        user_id: str,
        title: str,
        volume_number: Optional[int] = None,
        description: Optional[str] = None,
        sort_order: Optional[int] = None,
    ) -> NovelVolume:
        """Create a volume. ``volume_number`` is auto-assigned when omitted."""
        await self._ensure_project_owner(project_id, user_id)
        if not title or not title.strip():
            raise ValidationException("title is required")

        if volume_number is None:
            volume_number = await self.db_ops.max_novel_volume_number(project_id) + 1
        elif await self.db_ops.novel_volume_number_exists(project_id, volume_number):
            raise NovelVolumeNumberConflictException(project_id, volume_number)

        if sort_order is None:
            sort_order = await self.db_ops.max_novel_volume_sort_order(project_id) + 1

        volume = NovelVolume(
            project_id=project_id,
            title=title.strip(),
            volume_number=volume_number,
            description=description,
            sort_order=sort_order,
        )
        try:
            return await self.db_ops.create_novel_volume(volume)
        except IntegrityError as exc:
            raise NovelVolumeNumberConflictException(project_id, volume_number) from exc

    async def get_volume(self, volume_id: str, user_id: str) -> NovelVolume:
        return await self._resolve_volume(volume_id, user_id)

    async def list_volumes(self, project_id: str, user_id: str) -> List[NovelVolume]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_novel_volumes_by_project(project_id)

    async def update_volume(
        self,
        volume_id: str,
        user_id: str,
        title: Optional[str] = None,
        description: Optional[str] = None,
        status=None,
        volume_number: Optional[int] = None,
        sort_order: Optional[int] = None,
    ) -> NovelVolume:
        volume = await self._resolve_volume(volume_id, user_id)
        if title is not None and not title.strip():
            raise ValidationException("title must not be empty")

        if volume_number is not None and volume_number != volume.volume_number:
            if await self.db_ops.novel_volume_number_exists(volume.project_id, volume_number, exclude_id=volume_id):
                raise NovelVolumeNumberConflictException(volume.project_id, volume_number)

        values = {
            "title": title.strip() if title else None,
            "description": description,
            "status": status,
            "volume_number": volume_number,
            "sort_order": sort_order,
        }
        try:
            updated = await self.db_ops.update_novel_volume(volume_id, volume.project_id, values)
        except IntegrityError as exc:
            raise NovelVolumeNumberConflictException(volume.project_id, volume_number) from exc

        if updated is None:
            raise NovelVolumeNotFoundException(volume_id)
        return updated

    async def delete_volume(self, volume_id: str, user_id: str) -> None:
        """Hard delete a volume; its chapters are detached (``volume_id`` -> NULL)."""
        volume = await self._resolve_volume(volume_id, user_id)
        deleted = await self.db_ops.delete_novel_volume(volume_id, volume.project_id)
        if not deleted:
            raise NovelVolumeNotFoundException(volume_id)

    async def reorder_volumes(self, project_id: str, user_id: str, ordered_ids: List[str]) -> int:
        """Reorder all volumes of a project. ``ordered_ids`` must be a permutation."""
        await self._ensure_project_owner(project_id, user_id)
        volumes = await self.db_ops.list_novel_volumes_by_project(project_id)
        existing_ids = {v.id for v in volumes}
        if set(ordered_ids) != existing_ids or len(ordered_ids) != len(existing_ids):
            raise NovelInvalidOperationException(
                "ordered_ids must contain exactly the volumes of the project",
                {"project_id": project_id},
            )
        updated = await self.db_ops.reorder_novel_volumes(project_id, ordered_ids)
        if updated != len(ordered_ids):
            raise NovelInvalidOperationException(
                "failed to reorder all volumes", {"project_id": project_id, "updated": updated}
            )
        return updated


novel_volume_service = NovelVolumeService()
