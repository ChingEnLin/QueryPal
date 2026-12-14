import ast
import datetime as _datetime

from bson import ObjectId
import pymongo
from pymongo.results import (
    UpdateResult,
    InsertOneResult,
    InsertManyResult,
    DeleteResult,
)

SCHEMA_FETCH_FAILED = "Could not fetch schema summary."


def _iso_date(value: str) -> _datetime.datetime:
    return _datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))


_COLLECTION_METHODS = {
    "aggregate",
    "count_documents",
    "delete_many",
    "delete_one",
    "distinct",
    "find",
    "find_one",
    "insert_many",
    "insert_one",
    "replace_one",
    "update_many",
    "update_one",
}
_CURSOR_METHODS = {"limit", "skip", "sort"}


class _MongoQueryInterpreter:
    def __init__(self, db):
        self.db = db

    def run(self, query: str):
        return self._call(ast.parse(query, mode="eval").body)

    def _collection(self, node: ast.AST):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "db"
        ):
            name = self._value(node.slice)
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "db"
        ):
            name = node.attr
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "db"
            and node.func.attr == "get_collection"
            and len(node.args) == 1
            and not node.keywords
        ):
            name = self._value(node.args[0])
        else:
            raise ValueError("Query must start with a collection on db")
        if not isinstance(name, str):
            raise ValueError("Collection name must be a string")
        return self.db[name]

    def _call(self, node: ast.AST):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            raise ValueError("Only allow-listed PyMongo calls are supported")

        args = [self._value(arg) for arg in node.args]
        kwargs = {
            keyword.arg: self._value(keyword.value)
            for keyword in node.keywords
            if keyword.arg is not None
        }
        if len(kwargs) != len(node.keywords):
            raise ValueError("Expanded keyword arguments are not supported")

        try:
            target = self._collection(node.func.value)
            allowed = _COLLECTION_METHODS
        except ValueError:
            target = self._call(node.func.value)
            allowed = _CURSOR_METHODS

        if node.func.attr not in allowed:
            raise ValueError(f"Unsupported PyMongo method: {node.func.attr}")
        return getattr(target, node.func.attr)(*args, **kwargs)

    def _value(self, node: ast.AST):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Dict):
            return {
                self._value(key): self._value(value)
                for key, value in zip(node.keys, node.values)
            }
        if isinstance(node, ast.List):
            return [self._value(value) for value in node.elts]
        if isinstance(node, ast.Tuple):
            return tuple(self._value(value) for value in node.elts)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -self._value(node.operand)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self._value(node.left) + self._value(node.right)
        if isinstance(node, ast.Attribute) and (
            isinstance(node.value, ast.Attribute)
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "datetime"
            and node.value.attr == "timezone"
            and node.attr == "utc"
        ):
            return _datetime.timezone.utc
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "ObjectId":
                return ObjectId(*[self._value(arg) for arg in node.args])
            if node.func.id == "ISODate":
                return _iso_date(*[self._value(arg) for arg in node.args])
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "datetime"
            and node.func.attr == "datetime"
        ):
            return _datetime.datetime(
                *[self._value(arg) for arg in node.args],
                **{
                    keyword.arg: self._value(keyword.value)
                    for keyword in node.keywords
                    if keyword.arg is not None
                },
            )
        raise ValueError("Unsupported query expression")


def execute_mongo_query(connection_string: str, database: str, query: str):
    client = pymongo.MongoClient(connection_string)
    db = client[database]
    try:
        query_result = _MongoQueryInterpreter(db).run(query)
    except Exception as e:
        # Return the exception to be handled by the endpoint
        return {"error": str(e), "exception_type": type(e).__name__}
    # Convert cursor to list if it's a cursor object
    if hasattr(query_result, "to_list"):
        return query_result.to_list()
    elif hasattr(query_result, "batch_size"):
        return list(query_result)
    else:
        return query_result


def _convert_object_ids(value):
    # Recursively stringify ObjectIds inside nested dicts/lists so FastAPI can
    # serialize $lookup-joined documents (which carry nested _id ObjectIds).
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, dict):
        return {k: _convert_object_ids(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_convert_object_ids(v) for v in value]
    return value


def transform_mongo_result(result):
    if isinstance(result, list):
        return _convert_object_ids(result)
    elif isinstance(result, dict):
        return _convert_object_ids(result)
    elif isinstance(result, InsertOneResult):
        return {"inserted_id": str(result.inserted_id)}
    elif isinstance(result, InsertManyResult):
        return {"inserted_ids": [str(_id) for _id in result.inserted_ids]}
    elif isinstance(result, UpdateResult):
        return {
            "matched_count": result.matched_count,
            "modified_count": result.modified_count,
            "upserted_id": str(result.upserted_id) if result.upserted_id else None,
        }
    elif isinstance(result, DeleteResult):
        return {"deleted_count": result.deleted_count}
    return result


def get_database_schema_summary(
    account_id: str,
    database: str,
    access_token: str,
    collection_filter: list[str] = None,
    caller_group_ids: frozenset[str] | None = None,
) -> str:
    from services.azure_cosmos_resources import get_connection_string
    from services.cosmos_access import can_access_collection

    try:
        connection_string = get_connection_string(
            account_id, access_token, caller_group_ids
        )
        client = pymongo.MongoClient(connection_string)
        db = client[database]
        summary = []

        # Determine which collections to scan
        if collection_filter:
            target_collections = collection_filter
        else:
            target_collections = db.list_collection_names()

        for collection_name in target_collections:
            # Skip system collections if scanning all (if explicit filter, try to fetch)
            if not collection_filter and collection_name.startswith("system."):
                continue
            if not can_access_collection(caller_group_ids, database, collection_name):
                continue

            doc = db[collection_name].find_one()
            doc_str = str(doc) if doc else "No documents found"
            summary.append(f"Collection: {collection_name}\nSample Document: {doc_str}")

        return "\n\n".join(summary)
    except Exception as e:
        print(f"Error fetching schema summary: {e}")
        return SCHEMA_FETCH_FAILED
