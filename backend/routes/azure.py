from fastapi import APIRouter, Header, Body, Depends
from services.azure_auth import exchange_token_obo
from services.azure_cosmos_resources import (
    list_cosmos_resources,
    get_connection_string,
    get_cosmosdb_info_from_conn_str,
    get_collection_info_with_conn_str,
)
from services.rbac import require, Caller
from services.cosmos_access import require_collection_access
from models.schemas import AccountDetailsRequest, CollectionInfoRequest

router = APIRouter()


@router.get("/cosmos_accounts")
def get_cosmos_resources(
    authorization: str = Header(...),
    caller: Caller = Depends(require("query:read")),
):
    user_token = authorization.replace("Bearer ", "")
    access_token = exchange_token_obo(user_token)
    return list_cosmos_resources(access_token)


@router.post("/account_details")
def get_account_details(
    data: AccountDetailsRequest = Body(...),
    authorization: str = Header(...),
    caller: Caller = Depends(require("query:read")),
):
    user_token = authorization.replace("Bearer ", "")
    access_token = exchange_token_obo(user_token)
    connection_string = get_connection_string(
        data.account_id, access_token, caller.groups
    )
    return get_cosmosdb_info_from_conn_str(connection_string, caller.groups)


@router.post("/collection_info")
def get_collection_info(
    data: CollectionInfoRequest = Body(...),
    authorization: str = Header(...),
    caller: Caller = Depends(require("query:read")),
):
    user_token = authorization.replace("Bearer ", "")
    require_collection_access(caller.groups, data.database_name, data.collection_name)
    access_token = exchange_token_obo(user_token)
    connection_string = get_connection_string(
        data.account_id, access_token, caller.groups
    )
    return get_collection_info_with_conn_str(
        connection_string, data.database_name, data.collection_name
    )
