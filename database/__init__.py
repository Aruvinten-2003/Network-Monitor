"""MongoDB access for Network Monitor."""

from database.mongodb import (
    MongoDatabase,
    close_mongodb,
    connect_to_mongodb,
    get_mongodb,
    serialize_document,
)

__all__ = [
    "MongoDatabase",
    "close_mongodb",
    "connect_to_mongodb",
    "get_mongodb",
    "serialize_document",
]

