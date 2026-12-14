from fastapi import APIRouter, Depends, Header, Body, HTTPException
from typing import List
from services.azure_auth import exchange_token_obo
from services.azure_cosmos_resources import (
    get_connection_string,
)
from models.schemas import (
    QueryPrompt,
    ExecuteInput,
    DebugQueryRequest,
    DebugSuggestionResponse,
    ExplainQueryRequest,
    ExplainQueryResponse,
    SchemaRelationshipsRequest,
    SchemaRelationshipsResponse,
    EvaluateWriteRequest,
    EvaluateWriteResponse,
)
from services.react_agent_service import run_query_generator
from services.gemini_service import (
    generate_suggestion_from_query_error,
    generate_schema_relationships,
    explain_mongo_query,
)
from services.mongo_service import (
    execute_mongo_query,
    transform_mongo_result,
    get_database_schema_summary,
    SCHEMA_FETCH_FAILED,
)
from models.analyze import AnalyzeRequest, AnalyzeResponse
from services.analyze_service import analyze_query_result
from services.evaluate_write_service import evaluate_write_result
from services.data_documents_service import log_write_operation
from services.rbac import require, Caller
from services.cosmos_access import (
    require_collections_access,
    require_query_access,
)
from pymongo.results import (
    UpdateResult,
    InsertOneResult,
    InsertManyResult,
    DeleteResult,
)
import ast
import logging
from google import genai

logger = logging.getLogger(__name__)

router = APIRouter()


def extract_collection_name(query_str: str) -> str:
    """Extract collection name from a PyMongo query string using AST."""
    try:
        tree = ast.parse(query_str)
        for node in ast.walk(tree):
            # Match: db["collection"] or db['collection']
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Name)
                and node.value.id == "db"
            ):
                if isinstance(node.slice, ast.Constant):
                    return str(node.slice.value)
            # Match: db.collection
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "db"
            ):
                return node.attr
    except SyntaxError:
        pass
    return "unknown"


@router.post("/nl2query")
def nl2query(
    prompt: QueryPrompt = Body(...),
    authorization: str = Header(...),
    caller: Caller = Depends(require("query:read")),
):
    collections = [col.name for col in prompt.db_context.collections]
    require_collections_access(caller.groups, prompt.db_context.name, collections)
    try:
        user_token = authorization.replace("Bearer ", "")
        access_token = exchange_token_obo(user_token)
        # Use provided contexts if available to avoid re-fetch and ensure consistency
        if prompt.collection_context:
            summary = []
            for ctx in prompt.collection_context:
                doc_str = (
                    str(ctx.sampleDocument)
                    if ctx.sampleDocument
                    else "No documents found"
                )
                summary.append(f"Collection: {ctx.name}\nSample Document: {doc_str}")
            schema_summary = "\n\n".join(summary)
        # Fallback: fetch schema summary from DB
        else:
            schema_summary = get_database_schema_summary(
                prompt.account_id,
                prompt.db_context.name,
                access_token,
                caller_group_ids=caller.groups,
            )
        connection_string = get_connection_string(
            prompt.account_id, access_token, caller.groups
        )
    except Exception as e:
        print(
            f"[ERROR] Failed to fetch schema/connection for account {prompt.account_id}: {e}"
        )
        schema_summary = "Could not fetch schema summary."
        connection_string = ""

    relationship_context = ""
    if (
        len(collections) > 1
        and schema_summary
        and schema_summary != SCHEMA_FETCH_FAILED
    ):
        try:
            rels = generate_schema_relationships(schema_summary, model=prompt.model)
            if rels.relationships:
                relationship_context = "\n".join(
                    f"- {r.source_collection}.{r.source_field} -> "
                    f"{r.target_collection}.{r.target_field} "
                    f"(confidence={r.confidence:.2f}) — {r.description}"
                    for r in rels.relationships
                )
        except Exception as e:
            logger.warning(
                "Relationship inference failed; continuing without it: %s", e
            )

    return run_query_generator(
        user_input=prompt.user_input,
        database=prompt.db_context.name,
        collections=collections,
        schema_context=schema_summary,
        intermediate_context=prompt.intermediate_context,
        connection_string=connection_string,
        max_iterations=prompt.max_iterations,
        model=prompt.model,
        relationship_context=relationship_context,
    )


@router.post("/infer-relationships", response_model=SchemaRelationshipsResponse)
def infer_relationships(
    request: SchemaRelationshipsRequest = Body(...),
    authorization: str = Header(...),
    caller: Caller = Depends(require("query:read")),
):
    require_collections_access(
        caller.groups, request.database_name, request.collection_names
    )
    try:
        user_token = authorization.replace("Bearer ", "")
        access_token = exchange_token_obo(user_token)

        # Fetch schema summary ONLY for correct collections
        schema_summary = get_database_schema_summary(
            request.account_id,
            request.database_name,
            access_token,
            collection_filter=request.collection_names,
            caller_group_ids=caller.groups,
        )

        return generate_schema_relationships(schema_summary, model=request.model)

    except Exception as e:
        print(f"Error inferring relationships: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/execute")
def execute(
    query: ExecuteInput = Body(...),
    authorization: str = Header(...),
    caller: Caller = Depends(require("query:read")),
):
    require_query_access(caller.groups, query.database_name, query.query)
    user_token = authorization.replace("Bearer ", "")
    access_token = exchange_token_obo(user_token)
    connection_string = get_connection_string(
        query.account_id, access_token, caller.groups
    )
    result = execute_mongo_query(connection_string, query.database_name, query.query)
    if isinstance(result, dict) and "error" in result:
        raise HTTPException(
            status_code=500,
            detail=f"MongoDB query error: {result['error']} ({result['exception_type']})",
        )

    # LOG WRITE OPERATIONS
    if isinstance(
        result, (UpdateResult, InsertOneResult, InsertManyResult, DeleteResult)
    ):
        try:
            user_email = caller.email

            operation = "query_generator"
            if isinstance(result, UpdateResult):
                operation = "update"
            elif isinstance(result, (InsertOneResult, InsertManyResult)):
                operation = "insert"
            elif isinstance(result, DeleteResult):
                operation = "delete"

            collection = extract_collection_name(query.query)

            account_name = query.account_id.rstrip("/").split("/")[-1]
            account_database = f"{account_name}.{query.database_name}"

            transformed_res = transform_mongo_result(result)
            query_info = {
                "query": query.query,
                "source": "query_generator",
                "result": transformed_res,
            }

            before_data = query_info if operation == "delete" else None
            after_data = query_info if operation in ["update", "insert"] else None

            log_write_operation(
                user_email=user_email,
                operation=operation,
                database_name=account_database,
                collection_name=collection,
                document_id="query_generator",
                before_data=before_data,
                after_data=after_data,
            )
        except Exception as e:
            print(f"Error logging query generator write: {e}")

    return transform_mongo_result(result)


@router.post("/debug", response_model=DebugSuggestionResponse)
def debug(
    body: DebugQueryRequest = Body(...), caller: Caller = Depends(require("query:read"))
):
    """
    Sends a failed query and error message to Gemini for debugging suggestion.
    """
    return generate_suggestion_from_query_error(
        body.query, body.error_message, model=body.model
    )


@router.post("/explain", response_model=ExplainQueryResponse)
def explain(
    body: ExplainQueryRequest = Body(...),
    caller: Caller = Depends(require("query:read")),
):
    """Return a plain-English description of a generated Mongo query."""
    return explain_mongo_query(body.query, model=body.model)


@router.post("/analyze", response_model=AnalyzeResponse)
def analyze(
    body: AnalyzeRequest = Body(...), caller: Caller = Depends(require("query:read"))
):
    """
    Sends a query result to the AI for analysis and visualization suggestions.
    """
    return analyze_query_result(body.query_result, model=body.model)


@router.post("/evaluate-write", response_model=EvaluateWriteResponse)
def evaluate_write(
    body: EvaluateWriteRequest = Body(...),
    authorization: str = Header(...),
    caller: Caller = Depends(require("data:write")),
):
    """
    Evaluates the result of a write operation against the user's original intent.
    Requires authentication via Bearer token.
    """
    user_token = authorization.replace("Bearer ", "")
    require_query_access(caller.groups, body.database_name, body.query_code)
    access_token = exchange_token_obo(user_token)
    try:
        connection_string = get_connection_string(
            body.account_id, access_token, caller.groups
        )
    except Exception as e:
        print(
            f"[ERROR] Failed to fetch connection string for account {body.account_id}: {e}"
        )
        connection_string = ""

    return evaluate_write_result(
        user_intent=body.user_intent,
        query_code=body.query_code,
        write_result=body.write_result,
        connection_string=connection_string,
        database_name=body.database_name,
        model=body.model,
    )


# Curated allowlist of models we know work with our prompts, response_schema
# usage, and tool-calling paths. Keep this short — every model here has been
# manually verified against /nl2query, /analyze, /evaluate-write, and the
# QueryArgus run path. Pro models route through thinking_config_for() so they
# don't trip the "thinking_budget=0 invalid" error.
SUPPORTED_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.5-pro",
    "gemini-2.0-flash",
]


@router.get("/models", response_model=List[str])
def list_models(caller: Caller = Depends(require("query:read"))):
    """
    Returns the intersection of our supported-model allowlist and the
    models actually available to the configured API key. Intentionally
    unauthenticated — model names are non-sensitive and this endpoint is
    called on page load before auth completes.
    """
    try:
        client = genai.Client()
        available = {
            m.name.replace("models/", "") for m in client.models.list() if m.name
        }
        filtered = [m for m in SUPPORTED_MODELS if m in available]
        # Fall back to the allowlist if the API listing is empty or filtered
        # nothing through (e.g. unexpected naming): better to show known-good
        # options than an empty dropdown.
        return filtered or SUPPORTED_MODELS
    except Exception:
        return SUPPORTED_MODELS
