# Manages Elasticsearch BM25 and Milvus dense projections for scoped documents.

import asyncio
from dataclasses import dataclass
from hashlib import sha256
from typing import TypedDict

import grpc
from elasticsearch import ApiError, AsyncElasticsearch, NotFoundError
from elasticsearch.helpers import BulkIndexError, async_bulk
from elastic_transport import TransportError
from pymilvus import AsyncMilvusClient, DataType, MilvusClient
from pymilvus.exceptions import MilvusException

from .acl import Scope
from .errors import DependencyError
from .models import Chunk, Document
from .settings import Settings

MILVUS_ERRORS = (MilvusException, grpc.RpcError, OSError, TimeoutError)


def index_targets(settings: Settings, scope: Scope | None) -> tuple[str, str]:
    """Keep the imported default generation and give every other library generation distinct index targets."""
    if scope is None or (scope.kb_id == settings.kb_id and scope.generation == settings.index_generation):
        return settings.es_index, settings.milvus_collection
    identifier = sha256(f"{scope.tenant_id}/{scope.kb_id}".encode()).hexdigest()[:16]
    es_suffix = f"-kb-{identifier}-g{scope.generation}"
    dense_suffix = f"_kb_{identifier}_g{scope.generation}"
    return settings.es_index[:128 - len(es_suffix)] + es_suffix, (
        settings.milvus_collection[:128 - len(dense_suffix)] + dense_suffix
    )


class Hit(TypedDict):
    chunk_id: str
    score: float


@dataclass(frozen=True, slots=True)
class Projection:
    chunk_id: str
    document_id: str
    scope: Scope
    title: str
    heading: str
    text: str
    vector: list[float]

    @classmethod
    def from_chunk(cls, doc: Document, chunk: Chunk, vector: list[float]) -> "Projection":
        """Freeze index metadata from the SQL document and chunk."""
        return cls(
            chunk.id, doc.id, Scope(doc.tenant_id, doc.kb_id, doc.department_id, chunk.generation or doc.generation),
            doc.filename, chunk.heading or "", chunk.text, vector,
        )

    def metadata(self) -> dict:
        """Return scalar fields common to both projections."""
        return {
            "chunk_id": self.chunk_id, "doc_id": self.document_id, "doc_version_id": self.document_id,
            "tenant_id": self.scope.tenant_id, "kb_id": self.scope.kb_id,
            "dept_id": self.scope.department_id, "generation": self.scope.generation, "ready": True,
        }


class SearchIndexes:
    """Project and query the same chunk IDs in two independent local services."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.es = AsyncElasticsearch(
            str(settings.es_url), request_timeout=settings.query_timeout, max_retries=0
        )
        self._milvus: AsyncMilvusClient | None = None

    @property
    def milvus(self) -> AsyncMilvusClient:
        """Create the Milvus client lazily so the API can start during a retrieval outage."""
        if self._milvus is None:
            self._milvus = AsyncMilvusClient(uri=str(self.settings.milvus_url), timeout=self.settings.query_timeout)
        return self._milvus

    async def close(self) -> None:
        """Release connections created by either adapter."""
        try:
            await self.es.close()
        finally:
            if self._milvus is not None:
                await self._milvus.close()

    async def ensure_indexes(self, scope: Scope | None = None) -> None:
        """Provision the configured ES index and Milvus collection before writing batches."""
        index, collection = index_targets(self.settings, scope)
        await self._ensure_es(index)
        await self._ensure_milvus(collection)

    async def _ensure_es(self, index: str) -> None:
        try:
            if await self.es.indices.exists(index=index):
                return
            text_mapping = {
                "type": "text", "analyzer": "ik_max_word", "search_analyzer": "ik_smart", "similarity": "BM25",
            }
            properties = {
                name: {"type": "keyword"}
                for name in ("chunk_id", "doc_id", "doc_version_id", "tenant_id", "kb_id", "dept_id")
            }
            properties.update({name: text_mapping for name in ("title", "heading", "text")})
            properties.update({"generation": {"type": "long"}, "ready": {"type": "boolean"}})
            await self.es.indices.create(
                index=index,
                settings={"number_of_shards": 1, "number_of_replicas": 0},
                mappings={"dynamic": "strict", "properties": properties},
            )
        except (ApiError, TransportError) as exc:
            raise DependencyError("keyword_index_unavailable") from exc

    async def _ensure_milvus(self, collection: str) -> None:
        settings = self.settings
        try:
            if await self.milvus.has_collection(collection, timeout=settings.query_timeout):
                return
            schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False)
            schema.add_field("chunk_pk", DataType.VARCHAR, max_length=128, is_primary=True)
            for name in ("chunk_id", "doc_id", "doc_version_id", "tenant_id", "kb_id", "dept_id"):
                schema.add_field(name, DataType.VARCHAR, max_length=64)
            schema.add_field("generation", DataType.INT64)
            schema.add_field("ready", DataType.BOOL)
            schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=settings.embed_dimensions)
            indexes = MilvusClient.prepare_index_params()
            indexes.add_index(field_name="embedding", index_type="FLAT", metric_type="COSINE")
            await self.milvus.create_collection(
                collection_name=collection, schema=schema, index_params=indexes,
                consistency_level="Strong", timeout=settings.query_timeout * 3,
            )
        except MILVUS_ERRORS as exc:
            raise DependencyError("vector_index_unavailable") from exc

    async def write(self, batch: list[Projection]) -> None:
        """Upsert a stable batch in both indexes and confirm visibility before SQL publish."""
        settings = self.settings
        if not batch:
            return
        index, collection = index_targets(settings, batch[0].scope)
        if any(index_targets(settings, row.scope) != (index, collection) for row in batch):
            raise ValueError("one projection batch must target one generation of a library")
        es_actions = [
            {"_index": index, "_id": row.chunk_id,
             "_source": {**row.metadata(), "title": row.title, "heading": row.heading, "text": row.text}}
            for row in batch
        ]
        try:
            await async_bulk(self.es, es_actions, refresh="wait_for")
        except (ApiError, TransportError, BulkIndexError) as exc:
            raise DependencyError("keyword_index_unavailable") from exc

        milvus_rows = [
            {**row.metadata(), "chunk_pk": f"{row.scope.generation}:{row.chunk_id}", "embedding": row.vector}
            for row in batch
        ]
        keys = [row["chunk_pk"] for row in milvus_rows]
        try:
            await self.milvus.upsert(collection, data=milvus_rows, timeout=settings.query_timeout)
            visible = await self.milvus.get(
                collection, ids=keys, output_fields=["chunk_pk"], consistency_level="Strong",
                timeout=settings.query_timeout,
            )
            if {row["chunk_pk"] for row in visible} != set(keys):
                raise DependencyError("vector_index_unavailable")
        except MILVUS_ERRORS as exc:
            raise DependencyError("vector_index_unavailable") from exc

    async def bm25(self, question: str, scope: Scope, *, top_k: int | None = None) -> list[Hit]:
        """Recall ES keyword candidates using server-side tenant, library and department filters."""
        required = {
            "tenant_id": scope.tenant_id, "kb_id": scope.kb_id,
            "generation": scope.generation, "ready": True,
        }
        departments = scope.owner_departments or (scope.department_id,)
        index, _ = index_targets(self.settings, scope)
        try:
            result = await self.es.search(
                index=index, size=top_k or self.settings.recall_top_k, source=False,
                query={"bool": {
                    "must": {"multi_match": {"query": question, "fields": ["title^3", "heading^2", "text"]}},
                    "filter": [{"term": {field: value}} for field, value in required.items()]
                    + [{"terms": {"dept_id": list(departments)}}],
                }},
            )
        except NotFoundError as exc:
            error = exc.body.get("error") if isinstance(exc.body, dict) else None
            if isinstance(error, dict) and error.get("type") == "index_not_found_exception":
                return []
            raise DependencyError("keyword_search_unavailable") from exc
        except (ApiError, TransportError) as exc:
            raise DependencyError("keyword_search_unavailable") from exc
        return [
            {"chunk_id": item["_id"], "score": item["_score"]}
            for item in result["hits"]["hits"] if item["_score"] > self.settings.bm25_min_score
        ]

    async def dense(self, vector: list[float], scope: Scope, *, top_k: int | None = None) -> list[Hit]:
        """Recall dense Milvus candidates without accepting caller-supplied filter expressions."""
        settings = self.settings
        _, collection = index_targets(settings, scope)
        try:
            async with asyncio.timeout(settings.query_timeout * 2):
                if not await self.milvus.has_collection(collection, timeout=settings.query_timeout):
                    return []
                results = await self.milvus.search(
                    collection_name=collection, data=[vector], anns_field="embedding",
                    filter=(
                        "tenant_id == {tenant} and kb_id == {library} and dept_id in {departments} "
                        "and generation == {generation} and ready == true"
                    ),
                    filter_params={
                        "tenant": scope.tenant_id, "library": scope.kb_id,
                        "departments": list(scope.owner_departments or (scope.department_id,)),
                        "generation": scope.generation,
                    },
                    limit=top_k or settings.recall_top_k, output_fields=["chunk_id"],
                    search_params={"metric_type": "COSINE"}, timeout=settings.query_timeout,
                )
        except MILVUS_ERRORS as exc:
            raise DependencyError("vector_search_unavailable") from exc
        return [
            {"chunk_id": hit["entity"]["chunk_id"], "score": hit["distance"]}
            for hit in results[0] if hit["distance"] >= settings.dense_min_score
        ] if results else []
