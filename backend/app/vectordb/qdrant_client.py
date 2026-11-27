from qdrant_client import QdrantClient
from qdrant_client.http.models import (
    Distance,
    VectorParams,
    Filter,
    FieldCondition,
    MatchValue,
    PointStruct,
    PayloadSchemaType, 
)

import uuid

import os
from dotenv import load_dotenv

load_dotenv()

QDRANT_HOST = os.getenv("QDRANT_HOST")
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY")

COLLECTION_NAME = "vaultai_rag"
VECTOR_SIZE = 384


def get_qdrant_client():
    """Initializes the Qdrant client using cloud credentials if available, otherwise local."""
    if QDRANT_API_KEY:
        # Connect to Qdrant Cloud
        return QdrantClient(
            url=QDRANT_HOST,
            api_key=QDRANT_API_KEY
        )
    else:
        # Connect to Local Docker
        return QdrantClient(url=QDRANT_HOST)


def init_collection():
    """Create collection with proper indexes."""
    client = get_qdrant_client()

    collections = client.get_collections().collections
    names = [c.name for c in collections]

    if COLLECTION_NAME in names:
        # ✅ Collection exists - ensure indexes are created
        try:
            # Create index for user_id if it doesn't exist
            client.create_payload_index(
                collection_name=COLLECTION_NAME,
                field_name="user_id",
                field_schema=PayloadSchemaType.INTEGER
            )
            print(f"Created index for user_id")
        except Exception as e:
            # Index might already exist
            print(f"Index creation skipped or failed: {e}")
        
        try:
            # Create index for active field
            client.create_payload_index(
                collection_name=COLLECTION_NAME,
                field_name="active",
                field_schema=PayloadSchemaType.BOOL
            )
            print(f"Created index for active")
        except Exception as e:
            print(f"Index creation skipped or failed: {e}")
        return

    client.create_collection(
        collection_name=COLLECTION_NAME,

        vectors_config=VectorParams(
            size=VECTOR_SIZE,
            distance=Distance.COSINE
        )
    )
     
    # ✅ Create indexes immediately after collection creation
    client.create_payload_index(
        collection_name=COLLECTION_NAME,
        field_name="user_id",
        field_schema=PayloadSchemaType.INTEGER
    )
    
    client.create_payload_index(
        collection_name=COLLECTION_NAME,
        field_name="active",
        field_schema=PayloadSchemaType.BOOL
    )
    
    print(f"Created collection {COLLECTION_NAME} with indexes")



# --------------------------
# Insert Vector
# --------------------------

def insert_chunk(
    vector: list[float],
    payload: dict
):

    client = get_qdrant_client()

    point = PointStruct(
        id=str(uuid.uuid4()),
        vector=vector,
        payload=payload
    )

    client.upsert(
        collection_name=COLLECTION_NAME,
        points=[point]
    )


# --------------------------
# Search Vectors
# --------------------------

def search_chunks(
    vector: list[float],
    user_id: int,
    limit: int = 5
):

    client = get_qdrant_client()

    search_filter = Filter(
        must=[
            FieldCondition(
                key="user_id",
                match=MatchValue(value=user_id)
            ),
            FieldCondition(
                key="active",
                match=MatchValue(value=True)
            )
        ]
    )

    results = client.query_points(
        collection_name=COLLECTION_NAME,
        query=vector,
        query_filter=search_filter,
        limit=limit
    )

    return results

# --------------------------
# Batch Insert
# --------------------------

def insert_chunks_batch(vectors, payloads):

    client = get_qdrant_client()

    points = []

    for v, p in zip(vectors, payloads):

        points.append(
            PointStruct(
                id=str(uuid.uuid4()),
                vector=v,
                payload=p
            )
        )

    client.upsert(
        collection_name=COLLECTION_NAME,
        points=points
    )
