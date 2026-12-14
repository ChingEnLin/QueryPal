import ast
from os import environ as env
from typing import Iterable, Optional

from fastapi import HTTPException

PROTECTED_DATABASE = "dataflow"
PROTECTED_COLLECTION = "upload-data"


def is_committee_member(caller_group_ids: Optional[Iterable[str]]) -> bool:
    committee_group_id = env.get("DATA_PROTECTION_COMMITTEE_GROUP_OID", "").strip()
    if not committee_group_id:
        return False
    return committee_group_id.lower() in {
        group_id.lower() for group_id in caller_group_ids or ()
    }


def can_access_collection(
    caller_group_ids: Optional[Iterable[str]], database: str, collection: str
) -> bool:
    return not (
        database == PROTECTED_DATABASE
        and collection == PROTECTED_COLLECTION
        and not is_committee_member(caller_group_ids)
    )


def require_collection_access(
    caller_group_ids: Optional[Iterable[str]], database: str, collection: str
) -> None:
    if not can_access_collection(caller_group_ids, database, collection):
        raise HTTPException(status_code=403, detail="Collection access denied")


def require_collections_access(
    caller_group_ids: Optional[Iterable[str]],
    database: str,
    collections: Iterable[str],
) -> None:
    for collection in collections:
        require_collection_access(caller_group_ids, database, collection)


def _static_string(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _static_string(node.left)
        right = _static_string(node.right)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.JoinedStr):
        parts = [_static_string(value) for value in node.values]
        if all(part is not None for part in parts):
            return "".join(parts)
    return None


def require_query_access(
    caller_group_ids: Optional[Iterable[str]], database: str, query: str
) -> None:
    if database != PROTECTED_DATABASE or is_committee_member(caller_group_ids):
        return
    try:
        tree = ast.parse(query)
    except SyntaxError:
        raise HTTPException(status_code=403, detail="Collection access denied")

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "db"
        ):
            collection = _static_string(node.slice)
            if collection is None or collection == PROTECTED_COLLECTION:
                raise HTTPException(status_code=403, detail="Collection access denied")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "db"
            and node.func.attr == "get_collection"
        ):
            collection = _static_string(node.args[0]) if node.args else None
            if collection is None or collection == PROTECTED_COLLECTION:
                raise HTTPException(status_code=403, detail="Collection access denied")

    if any(_static_string(node) == PROTECTED_COLLECTION for node in ast.walk(tree)):
        raise HTTPException(status_code=403, detail="Collection access denied")
