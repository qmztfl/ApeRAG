from abc import ABC, abstractmethod
from typing import Any, Dict

from llama_index.core.embeddings import BaseEmbedding
from llama_index.core.vector_stores.types import VectorStore

from aperag.query.query import QueryResult, QueryWithEmbedding


class VectorStoreConnector(ABC):
    def __init__(self, ctx: Dict[str, Any], **kwargs: Any) -> None:
        self.ctx = ctx
        self.client = None
        self.embedding: BaseEmbedding = None
        self.store: VectorStore = None

    @abstractmethod
    def search(self, query: QueryWithEmbedding, **kwargs) -> QueryResult:
        pass

    @abstractmethod
    def delete(self, **delete_kwargs: Any):
        pass

    def collection_exists(self, **kwargs: Any) -> bool:
        """Whether the backing collection already exists in the store.

        Optional capability used to decide if a collection still needs to be
        created. Connectors that cannot probe their store must leave this
        raising: callers treat it as an *unknown* state and must never fall back
        to a destructive re-create.
        """
        raise NotImplementedError

    @abstractmethod
    def create_collection(self, **create_kwargs: Any):
        pass

    @abstractmethod
    def delete_collection(self, **delete_kwargs: Any):
        pass
