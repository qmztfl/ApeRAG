# -*- coding: utf-8 -*-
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

from enum import Enum
from http import HTTPStatus
from typing import Any, Dict, Optional


class ErrorCode(Enum):
    """Business error codes with HTTP status mapping"""

    # Generic errors (1000-1099)
    UNKNOWN_ERROR = ("UNKNOWN_ERROR", 1000, HTTPStatus.INTERNAL_SERVER_ERROR)
    INVALID_PARAMETER = ("INVALID_PARAMETER", 1001, HTTPStatus.BAD_REQUEST)
    RESOURCE_NOT_FOUND = ("RESOURCE_NOT_FOUND", 1002, HTTPStatus.NOT_FOUND)
    UNAUTHORIZED = ("UNAUTHORIZED", 1003, HTTPStatus.UNAUTHORIZED)
    FORBIDDEN = ("FORBIDDEN", 1004, HTTPStatus.FORBIDDEN)
    CONFLICT = ("CONFLICT", 1005, HTTPStatus.CONFLICT)
    DATABASE_ERROR = ("DATABASE_ERROR", 1050, HTTPStatus.INTERNAL_SERVER_ERROR)
    VALIDATION_ERROR = ("VALIDATION_ERROR", 1051, HTTPStatus.BAD_REQUEST)

    # Collection errors (1100-1199)
    COLLECTION_NOT_FOUND = ("COLLECTION_NOT_FOUND", 1101, HTTPStatus.NOT_FOUND)
    COLLECTION_INACTIVE = ("COLLECTION_INACTIVE", 1102, HTTPStatus.BAD_REQUEST)
    COLLECTION_QUOTA_EXCEEDED = ("COLLECTION_QUOTA_EXCEEDED", 1103, HTTPStatus.FORBIDDEN)
    COLLECTION_HAS_RELATED_BOTS = ("COLLECTION_HAS_RELATED_BOTS", 1104, HTTPStatus.BAD_REQUEST)
    INVALID_SOURCE_CONFIG = ("INVALID_SOURCE_CONFIG", 1105, HTTPStatus.BAD_REQUEST)

    # Bot errors (1200-1299)
    BOT_NOT_FOUND = ("BOT_NOT_FOUND", 1201, HTTPStatus.NOT_FOUND)
    BOT_QUOTA_EXCEEDED = ("BOT_QUOTA_EXCEEDED", 1202, HTTPStatus.FORBIDDEN)
    BOT_CONFIG_INVALID = ("BOT_CONFIG_INVALID", 1203, HTTPStatus.BAD_REQUEST)
    LLM_PROVIDER_NOT_FOUND = ("LLM_PROVIDER_NOT_FOUND", 1204, HTTPStatus.BAD_REQUEST)
    API_KEY_NOT_FOUND = ("API_KEY_NOT_FOUND", 1205, HTTPStatus.BAD_REQUEST)

    # Document errors (1300-1399)
    DOCUMENT_NOT_FOUND = ("DOCUMENT_NOT_FOUND", 1301, HTTPStatus.NOT_FOUND)
    DOCUMENT_QUOTA_EXCEEDED = ("DOCUMENT_QUOTA_EXCEEDED", 1302, HTTPStatus.FORBIDDEN)
    UNSUPPORTED_FILE_TYPE = ("UNSUPPORTED_FILE_TYPE", 1303, HTTPStatus.BAD_REQUEST)
    FILE_SIZE_TOO_LARGE = ("FILE_SIZE_TOO_LARGE", 1304, HTTPStatus.BAD_REQUEST)
    TOO_MANY_DOCUMENTS = ("TOO_MANY_DOCUMENTS", 1305, HTTPStatus.BAD_REQUEST)
    INVALID_DOCUMENT_CONFIG = ("INVALID_DOCUMENT_CONFIG", 1306, HTTPStatus.BAD_REQUEST)
    DOCUMENT_NAME_CONFLICT = ("DOCUMENT_NAME_CONFLICT", 1307, HTTPStatus.CONFLICT)

    # Chat errors (1400-1499)
    CHAT_NOT_FOUND = ("CHAT_NOT_FOUND", 1401, HTTPStatus.NOT_FOUND)
    MESSAGE_NOT_FOUND = ("MESSAGE_NOT_FOUND", 1402, HTTPStatus.NOT_FOUND)

    # Flow errors (1500-1599)
    FLOW_CONFIG_NOT_FOUND = ("FLOW_CONFIG_NOT_FOUND", 1501, HTTPStatus.BAD_REQUEST)
    FLOW_EXECUTION_FAILED = ("FLOW_EXECUTION_FAILED", 1502, HTTPStatus.INTERNAL_SERVER_ERROR)

    # Auth errors (1600-1699)
    AUTH_TOKEN_INVALID = ("AUTH_TOKEN_INVALID", 1601, HTTPStatus.UNAUTHORIZED)
    AUTH_TOKEN_EXPIRED = ("AUTH_TOKEN_EXPIRED", 1602, HTTPStatus.UNAUTHORIZED)

    # Search errors (1700-1799)
    SEARCH_NOT_FOUND = ("SEARCH_NOT_FOUND", 1701, HTTPStatus.NOT_FOUND)

    # LLM Provider errors (1800-1899)
    LLM_PROVIDER_ALREADY_EXISTS = ("LLM_PROVIDER_ALREADY_EXISTS", 1801, HTTPStatus.CONFLICT)
    LLM_MODEL_NOT_FOUND = ("LLM_MODEL_NOT_FOUND", 1802, HTTPStatus.NOT_FOUND)
    PROVIDER_NOT_PUBLIC = ("PROVIDER_NOT_PUBLIC", 1803, HTTPStatus.BAD_REQUEST)

    # Graph errors (1900-1999)
    GRAPH_SERVICE_ERROR = ("GRAPH_SERVICE_ERROR", 1901, HTTPStatus.INTERNAL_SERVER_ERROR)

    # Agent errors (2000-2099)
    AGENT_ERROR = ("AGENT_ERROR", 2000, HTTPStatus.INTERNAL_SERVER_ERROR)
    MCP_CONNECTION_ERROR = ("MCP_CONNECTION_ERROR", 2001, HTTPStatus.SERVICE_UNAVAILABLE)
    MCP_APP_INIT_ERROR = ("MCP_APP_INIT_ERROR", 2002, HTTPStatus.INTERNAL_SERVER_ERROR)
    TOOL_EXECUTION_ERROR = ("TOOL_EXECUTION_ERROR", 2003, HTTPStatus.BAD_REQUEST)
    EVENT_LISTENER_ERROR = ("EVENT_LISTENER_ERROR", 2004, HTTPStatus.INTERNAL_SERVER_ERROR)
    STREAM_FORMATTING_ERROR = ("STREAM_FORMATTING_ERROR", 2005, HTTPStatus.INTERNAL_SERVER_ERROR)
    AGENT_CONFIG_ERROR = ("AGENT_CONFIG_ERROR", 2006, HTTPStatus.BAD_REQUEST)
    TOOL_REFERENCE_EXTRACTION_ERROR = ("TOOL_REFERENCE_EXTRACTION_ERROR", 2007, HTTPStatus.INTERNAL_SERVER_ERROR)
    JSON_PARSING_ERROR = ("JSON_PARSING_ERROR", 2008, HTTPStatus.BAD_REQUEST)
    AGENT_TIMEOUT_ERROR = ("AGENT_TIMEOUT_ERROR", 2009, HTTPStatus.REQUEST_TIMEOUT)

    # Novel errors (2200-2299)
    NOVEL_PROJECT_NOT_FOUND = ("NOVEL_PROJECT_NOT_FOUND", 2201, HTTPStatus.NOT_FOUND)
    NOVEL_VOLUME_NOT_FOUND = ("NOVEL_VOLUME_NOT_FOUND", 2202, HTTPStatus.NOT_FOUND)
    NOVEL_CHAPTER_NOT_FOUND = ("NOVEL_CHAPTER_NOT_FOUND", 2203, HTTPStatus.NOT_FOUND)
    NOVEL_REVISION_NOT_FOUND = ("NOVEL_REVISION_NOT_FOUND", 2204, HTTPStatus.NOT_FOUND)
    NOVEL_IMPORT_JOB_NOT_FOUND = ("NOVEL_IMPORT_JOB_NOT_FOUND", 2205, HTTPStatus.NOT_FOUND)
    NOVEL_CHAPTER_NUMBER_CONFLICT = ("NOVEL_CHAPTER_NUMBER_CONFLICT", 2206, HTTPStatus.CONFLICT)
    NOVEL_VOLUME_NUMBER_CONFLICT = ("NOVEL_VOLUME_NUMBER_CONFLICT", 2207, HTTPStatus.CONFLICT)
    NOVEL_CONCURRENT_MODIFICATION = ("NOVEL_CONCURRENT_MODIFICATION", 2208, HTTPStatus.CONFLICT)
    NOVEL_INVALID_OPERATION = ("NOVEL_INVALID_OPERATION", 2209, HTTPStatus.BAD_REQUEST)
    NOVEL_COLLECTION_ALREADY_LINKED = ("NOVEL_COLLECTION_ALREADY_LINKED", 2210, HTTPStatus.CONFLICT)
    NOVEL_ENTITY_NOT_FOUND = ("NOVEL_ENTITY_NOT_FOUND", 2211, HTTPStatus.NOT_FOUND)
    NOVEL_ENTITY_ALIAS_NOT_FOUND = ("NOVEL_ENTITY_ALIAS_NOT_FOUND", 2212, HTTPStatus.NOT_FOUND)
    NOVEL_RELATIONSHIP_NOT_FOUND = ("NOVEL_RELATIONSHIP_NOT_FOUND", 2213, HTTPStatus.NOT_FOUND)
    NOVEL_ENTITY_ALIAS_CONFLICT = ("NOVEL_ENTITY_ALIAS_CONFLICT", 2214, HTTPStatus.CONFLICT)
    NOVEL_EVIDENCE_NOT_FOUND = ("NOVEL_EVIDENCE_NOT_FOUND", 2215, HTTPStatus.NOT_FOUND)
    NOVEL_EVIDENCE_CONFLICT = ("NOVEL_EVIDENCE_CONFLICT", 2216, HTTPStatus.CONFLICT)
    NOVEL_EVIDENCE_LINK_NOT_FOUND = ("NOVEL_EVIDENCE_LINK_NOT_FOUND", 2217, HTTPStatus.NOT_FOUND)
    NOVEL_ENTITY_MERGE_CONFLICT = ("NOVEL_ENTITY_MERGE_CONFLICT", 2218, HTTPStatus.CONFLICT)
    NOVEL_ENTITY_TYPE_MISMATCH = ("NOVEL_ENTITY_TYPE_MISMATCH", 2219, HTTPStatus.BAD_REQUEST)
    NOVEL_INVALIDATION_JOB_NOT_FOUND = ("NOVEL_INVALIDATION_JOB_NOT_FOUND", 2220, HTTPStatus.NOT_FOUND)
    NOVEL_REVIEW_CONFLICT = ("NOVEL_REVIEW_CONFLICT", 2221, HTTPStatus.CONFLICT)
    NOVEL_EXTRACTION_RUN_NOT_FOUND = ("NOVEL_EXTRACTION_RUN_NOT_FOUND", 2222, HTTPStatus.NOT_FOUND)

    # Future resources can use ranges:
    # 2100-2199: Reserved for future resource type 3
    # ... and so on

    def __init__(self, name: str, code: int, http_status: HTTPStatus):
        self.error_name = name
        self.code = code
        self.http_status = http_status


class BusinessException(Exception):
    """Base business exception class"""

    def __init__(self, error_code: ErrorCode, message: Optional[str] = None, details: Optional[Dict[str, Any]] = None):
        self.error_code = error_code
        self.message = message or error_code.error_name.replace("_", " ").title()
        self.details = details or {}
        super().__init__(self.message)

    @property
    def http_status(self) -> HTTPStatus:
        return self.error_code.http_status

    @property
    def code(self) -> int:
        return self.error_code.code

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error_code": self.error_code.error_name,
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }


# Specific exception classes for better type safety and usage
class ResourceNotFoundException(BusinessException):
    """Resource not found exception"""

    def __init__(self, resource_type: str, resource_id: str = None):
        message = f"{resource_type} not found"
        if resource_id:
            message += f": {resource_id}"
        super().__init__(ErrorCode.RESOURCE_NOT_FOUND, message)


class CollectionNotFoundException(BusinessException):
    """Collection not found exception"""

    def __init__(self, collection_id: str):
        super().__init__(ErrorCode.COLLECTION_NOT_FOUND, f"Collection not found: {collection_id}")


class CollectionInactiveException(BusinessException):
    """Collection inactive exception"""

    def __init__(self, collection_id: str):
        super().__init__(ErrorCode.COLLECTION_INACTIVE, f"Collection is inactive: {collection_id}")


class QuotaExceededException(BusinessException):
    """Quota exceeded exception"""

    def __init__(self, resource_type: str, limit: int, current_usage: int = None):
        # Map resource types to appropriate error codes
        error_code_map = {
            "max_collection_count": ErrorCode.COLLECTION_QUOTA_EXCEEDED,
            "max_document_count": ErrorCode.DOCUMENT_QUOTA_EXCEEDED,
            "max_document_count_per_collection": ErrorCode.DOCUMENT_QUOTA_EXCEEDED,
            "max_bot_count": ErrorCode.BOT_QUOTA_EXCEEDED,
        }

        error_code = error_code_map.get(resource_type, ErrorCode.COLLECTION_QUOTA_EXCEEDED)

        # Create a more user-friendly message
        if current_usage is not None:
            message = f"已达到{resource_type}的配额限制。当前使用量: {current_usage}/{limit}"
        else:
            message = f"已达到{resource_type}的配额限制 ({limit})"

        # Add details for better error handling
        details = {
            "quota_type": resource_type,
            "quota_limit": limit,
            "current_usage": current_usage,
            "quota_exceeded": True,
        }

        super().__init__(error_code, message, details)


class BotNotFoundException(BusinessException):
    """Bot not found exception"""

    def __init__(self, bot_id: str):
        super().__init__(ErrorCode.BOT_NOT_FOUND, f"Bot not found: {bot_id}")


class DocumentNotFoundException(BusinessException):
    """Document not found exception"""

    def __init__(self, document_id: str):
        super().__init__(ErrorCode.DOCUMENT_NOT_FOUND, f"Document not found: {document_id}")


class DocumentNameConflictException(BusinessException):
    """Document name conflict exception - same name but different content"""

    def __init__(self, filename: str, collection_id: str):
        super().__init__(
            ErrorCode.DOCUMENT_NAME_CONFLICT,
            f"Document with name '{filename}' already exists in collection {collection_id} with different content. "
            f"Please rename the file or remove the existing document first.",
        )


class ChatNotFoundException(BusinessException):
    """Chat not found exception"""

    def __init__(self, chat_id: str):
        super().__init__(ErrorCode.CHAT_NOT_FOUND, f"Chat not found: {chat_id}")


class GraphServiceError(BusinessException):
    """Graph service operation error"""

    def __init__(self, message: str):
        super().__init__(ErrorCode.GRAPH_SERVICE_ERROR, message)


class InvalidParameterException(BusinessException):
    """Invalid parameter exception"""

    def __init__(self, parameter_name: str, reason: str = None):
        message = f"Invalid parameter: {parameter_name}"
        if reason:
            message += f" - {reason}"
        super().__init__(ErrorCode.INVALID_PARAMETER, message)


class ValidationException(BusinessException):
    """Validation error exception"""

    def __init__(self, message: str, details: Dict[str, Any] = None):
        super().__init__(ErrorCode.INVALID_PARAMETER, message, details)


class PermissionDeniedError(BusinessException):
    """Permission denied exception"""

    def __init__(self, message: str = None):
        super().__init__(ErrorCode.FORBIDDEN, message or "Permission denied")


class NotFoundException(BusinessException):
    """Not found exception"""

    def __init__(self, message: str):
        super().__init__(ErrorCode.RESOURCE_NOT_FOUND, message)


# Marketplace related exceptions
class MarketplaceError(BusinessException):
    """Base class for marketplace-related errors"""

    pass


class CollectionNotPublishedError(MarketplaceError):
    """Exception raised when trying to access an unpublished collection"""

    def __init__(self, collection_id: str = None):
        message = "Collection is not published to marketplace"
        if collection_id:
            message += f" (ID: {collection_id})"
        super().__init__(ErrorCode.INVALID_PARAMETER, message)


class AlreadySubscribedError(MarketplaceError):
    """Exception raised when user tries to subscribe to an already subscribed collection"""

    def __init__(self, collection_id: str = None):
        message = "Already subscribed to this collection"
        if collection_id:
            message += f" (ID: {collection_id})"
        super().__init__(ErrorCode.INVALID_PARAMETER, message)


class SubscriptionNotFoundError(MarketplaceError):
    """Exception raised when subscription is not found"""

    def __init__(self, collection_id: str = None):
        message = "Subscription not found"
        if collection_id:
            message += f" for collection (ID: {collection_id})"
        super().__init__(ErrorCode.NOT_FOUND, message)


class SelfSubscriptionError(MarketplaceError):
    """Exception raised when user tries to subscribe to their own collection"""

    def __init__(self, collection_id: str = None):
        message = "Cannot subscribe to your own collection"
        if collection_id:
            message += f" (ID: {collection_id})"
        super().__init__(ErrorCode.INVALID_PARAMETER, message)


class CollectionMarketplaceAccessDeniedError(MarketplaceError):
    """Exception raised when user doesn't have subscription access to marketplace collection"""

    def __init__(self, collection_id: str = None, reason: str = None):
        message = "Access denied to marketplace collection"
        if collection_id:
            message += f" (ID: {collection_id})"
        if reason:
            message += f" - {reason}"
        super().__init__(ErrorCode.FORBIDDEN, message)


# Novel module exceptions
class NovelProjectNotFoundException(BusinessException):
    """Novel project not found (or not owned by the current user)."""

    def __init__(self, project_id: str = None):
        message = "Novel project not found"
        if project_id:
            message += f": {project_id}"
        super().__init__(ErrorCode.NOVEL_PROJECT_NOT_FOUND, message, {"project_id": project_id})


class NovelVolumeNotFoundException(BusinessException):
    """Novel volume not found."""

    def __init__(self, volume_id: str = None):
        message = "Novel volume not found"
        if volume_id:
            message += f": {volume_id}"
        super().__init__(ErrorCode.NOVEL_VOLUME_NOT_FOUND, message, {"volume_id": volume_id})


class NovelChapterNotFoundException(BusinessException):
    """Novel chapter not found."""

    def __init__(self, chapter_id: str = None):
        message = "Novel chapter not found"
        if chapter_id:
            message += f": {chapter_id}"
        super().__init__(ErrorCode.NOVEL_CHAPTER_NOT_FOUND, message, {"chapter_id": chapter_id})


class NovelRevisionNotFoundException(BusinessException):
    """Chapter revision not found."""

    def __init__(self, revision_id: str = None):
        message = "Chapter revision not found"
        if revision_id:
            message += f": {revision_id}"
        super().__init__(ErrorCode.NOVEL_REVISION_NOT_FOUND, message, {"revision_id": revision_id})


class NovelImportJobNotFoundException(BusinessException):
    """Novel import job not found."""

    def __init__(self, job_id: str = None):
        message = "Novel import job not found"
        if job_id:
            message += f": {job_id}"
        super().__init__(ErrorCode.NOVEL_IMPORT_JOB_NOT_FOUND, message, {"job_id": job_id})


class NovelChapterNumberConflictException(BusinessException):
    """A chapter with the same number already exists in the project."""

    def __init__(self, project_id: str, chapter_number: int):
        super().__init__(
            ErrorCode.NOVEL_CHAPTER_NUMBER_CONFLICT,
            f"Chapter number {chapter_number} already exists in project {project_id}",
            {"project_id": project_id, "chapter_number": chapter_number},
        )


class NovelVolumeNumberConflictException(BusinessException):
    """A volume with the same number already exists in the project."""

    def __init__(self, project_id: str, volume_number: int):
        super().__init__(
            ErrorCode.NOVEL_VOLUME_NUMBER_CONFLICT,
            f"Volume number {volume_number} already exists in project {project_id}",
            {"project_id": project_id, "volume_number": volume_number},
        )


class NovelConcurrentModificationException(BusinessException):
    """The chapter body was modified concurrently; the write is rejected."""

    def __init__(self, chapter_id: str, base_revision_id: Optional[str] = None):
        super().__init__(
            ErrorCode.NOVEL_CONCURRENT_MODIFICATION,
            f"Chapter {chapter_id} was modified by another writer; reload and retry",
            {"chapter_id": chapter_id, "base_revision_id": base_revision_id},
        )


class NovelInvalidOperationException(BusinessException):
    """A novel operation is not allowed in the current state."""

    def __init__(self, message: str, details: Dict[str, Any] = None):
        super().__init__(ErrorCode.NOVEL_INVALID_OPERATION, message, details)


class NovelCollectionAlreadyLinkedException(BusinessException):
    """The dedicated collection is already linked to another novel project."""

    def __init__(self, collection_id: str):
        super().__init__(
            ErrorCode.NOVEL_COLLECTION_ALREADY_LINKED,
            f"Collection {collection_id} is already linked to a novel project",
            {"collection_id": collection_id},
        )


class NovelEntityNotFoundException(BusinessException):
    """Novel knowledge entity not found (or not owned by the current user)."""

    def __init__(self, entity_id: str = None):
        message = "Novel entity not found"
        if entity_id:
            message += f": {entity_id}"
        super().__init__(ErrorCode.NOVEL_ENTITY_NOT_FOUND, message, {"entity_id": entity_id})


class NovelEntityAliasNotFoundException(BusinessException):
    """Novel entity alias not found (or not owned by the current user)."""

    def __init__(self, alias_id: str = None):
        message = "Novel entity alias not found"
        if alias_id:
            message += f": {alias_id}"
        super().__init__(ErrorCode.NOVEL_ENTITY_ALIAS_NOT_FOUND, message, {"alias_id": alias_id})


class NovelRelationshipNotFoundException(BusinessException):
    """Novel relationship assertion not found (or not owned by the current user)."""

    def __init__(self, relationship_id: str = None):
        message = "Novel relationship not found"
        if relationship_id:
            message += f": {relationship_id}"
        super().__init__(ErrorCode.NOVEL_RELATIONSHIP_NOT_FOUND, message, {"relationship_id": relationship_id})


class NovelEntityAliasConflictException(BusinessException):
    """An ACTIVE alias with the same (entity, normalized alias, type) already exists."""

    def __init__(self, entity_id: str, normalized_alias: str = None):
        message = f"An active alias '{normalized_alias}' already exists for entity {entity_id}"
        super().__init__(
            ErrorCode.NOVEL_ENTITY_ALIAS_CONFLICT,
            message,
            {"entity_id": entity_id, "normalized_alias": normalized_alias},
        )


class NovelEvidenceNotFoundException(BusinessException):
    """Novel evidence not found (or not owned by the current user)."""

    def __init__(self, evidence_id: str = None):
        message = "Novel evidence not found"
        if evidence_id:
            message += f": {evidence_id}"
        super().__init__(ErrorCode.NOVEL_EVIDENCE_NOT_FOUND, message, {"evidence_id": evidence_id})


class NovelEvidenceConflictException(BusinessException):
    """An update would collide with an existing evidence natural key."""

    def __init__(self, evidence_id: str = None, detail: str = None):
        message = "Evidence natural key already exists"
        if evidence_id:
            message += f": {evidence_id}"
        super().__init__(
            ErrorCode.NOVEL_EVIDENCE_CONFLICT,
            message,
            {"evidence_id": evidence_id, "detail": detail},
        )


class NovelEvidenceLinkNotFoundException(BusinessException):
    """A novel evidence association row was not found (or not owned by the user)."""

    def __init__(self, link_id: str = None):
        message = "Novel evidence link not found"
        if link_id:
            message += f": {link_id}"
        super().__init__(ErrorCode.NOVEL_EVIDENCE_LINK_NOT_FOUND, message, {"link_id": link_id})


class NovelEntityMergeConflictException(BusinessException):
    """An entity merge is not allowed in the current state.

    Covers an already merged source (into a different target), a merged target,
    and any merge that would build a chain/cycle of merged entities.
    """

    def __init__(self, message: str, details: Dict[str, Any] = None):
        super().__init__(ErrorCode.NOVEL_ENTITY_MERGE_CONFLICT, message, details)


class NovelEntityTypeMismatchException(BusinessException):
    """Two entities of different types cannot be merged."""

    def __init__(self, source_entity_id: str, target_entity_id: str, source_entity_type=None, target_entity_type=None):
        source_type = getattr(source_entity_type, "value", source_entity_type)
        target_type = getattr(target_entity_type, "value", target_entity_type)
        super().__init__(
            ErrorCode.NOVEL_ENTITY_TYPE_MISMATCH,
            "entities of different types cannot be merged",
            {
                "source_entity_id": source_entity_id,
                "target_entity_id": target_entity_id,
                "source_entity_type": source_type,
                "target_entity_type": target_type,
            },
        )


class NovelInvalidationJobNotFoundException(BusinessException):
    """Novel knowledge invalidation job not found (or not owned by the current user)."""

    def __init__(self, job_id: str = None):
        message = "Novel knowledge invalidation job not found"
        if job_id:
            message += f": {job_id}"
        super().__init__(ErrorCode.NOVEL_INVALIDATION_JOB_NOT_FOUND, message, {"job_id": job_id})


class NovelReviewConflictException(BusinessException):
    """A knowledge candidate review transition is not allowed in the current state.

    Covers a non-``CANDIDATE`` row (repeated / illegal transition) and an
    optimistic-lock ``row_version`` mismatch (a concurrent review won the race).
    The state was not changed by the rejected call.
    """

    def __init__(self, message: str, details: Dict[str, Any] = None):
        super().__init__(ErrorCode.NOVEL_REVIEW_CONFLICT, message, details)


class NovelExtractionRunNotFoundException(BusinessException):
    """A knowledge extraction run does not exist in the requested project."""

    def __init__(self, run_id: str = None):
        message = "Novel knowledge extraction run not found"
        if run_id:
            message += f": {run_id}"
        super().__init__(ErrorCode.NOVEL_EXTRACTION_RUN_NOT_FOUND, message, {"run_id": run_id})


# Convenience functions for common exceptions
def not_found(resource_type: str, resource_id: str = None) -> ResourceNotFoundException:
    """Create a resource not found exception"""
    return ResourceNotFoundException(resource_type, resource_id)


def invalid_param(parameter_name: str, reason: str = None) -> InvalidParameterException:
    """Create an invalid parameter exception"""
    return InvalidParameterException(parameter_name, reason)


def quota_exceeded(resource_type: str, limit: int, current_usage: int = None) -> QuotaExceededException:
    """Create a quota exceeded exception"""
    return QuotaExceededException(resource_type, limit, current_usage)


def validation_error(message: str, details: Dict[str, Any] = None) -> ValidationException:
    """Create a validation error exception"""
    return ValidationException(message, details)
