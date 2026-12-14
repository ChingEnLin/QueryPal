import json

import pytest
from fastapi import HTTPException

from services import azure_cosmos_resources, cosmos_access

ACCOUNT_ID = (
    "/subscriptions/test/resourceGroups/test/providers/"
    "Microsoft.DocumentDb/databaseAccounts/example"
)


@pytest.fixture(autouse=True)
def clear_cosmos_access_caches():
    cosmos_access._committee_oids.cache_clear()
    azure_cosmos_resources._rbac_connections.cache_clear()
    yield
    cosmos_access._committee_oids.cache_clear()
    azure_cosmos_resources._rbac_connections.cache_clear()


def test_selects_general_and_committee_credentials(monkeypatch):
    monkeypatch.setenv("DATA_PROTECTION_COMMITTEE_OIDS", "committee-oid")
    monkeypatch.setenv(
        "COSMOS_RBAC_CONNECTIONS",
        json.dumps(
            {
                ACCOUNT_ID: {
                    "general": "mongodb://general",
                    "data_committee": "mongodb://committee",
                }
            }
        ),
    )

    assert (
        azure_cosmos_resources.get_connection_string(
            ACCOUNT_ID, "unused-arm-token", "general-oid"
        )
        == "mongodb://general"
    )
    assert (
        azure_cosmos_resources.get_connection_string(
            ACCOUNT_ID, "unused-arm-token", "committee-oid"
        )
        == "mongodb://committee"
    )


def test_general_user_cannot_access_upload_data():
    with pytest.raises(HTTPException) as exc_info:
        cosmos_access.require_collection_access(
            "general-oid", "dataflow", "upload-data"
        )

    assert exc_info.value.status_code == 403


def test_committee_user_can_access_upload_data(monkeypatch):
    monkeypatch.setenv("DATA_PROTECTION_COMMITTEE_OIDS", "committee-oid")

    cosmos_access.require_collection_access("committee-oid", "dataflow", "upload-data")


def test_general_user_cannot_query_upload_data_via_lookup():
    query = (
        "db['patient'].aggregate(["
        "{'$lookup': {'from': 'upload-data', 'localField': '_id', "
        "'foreignField': 'patient_id', 'as': 'uploads'}}])"
    )

    with pytest.raises(HTTPException) as exc_info:
        cosmos_access.require_query_access("general-oid", "dataflow", query)

    assert exc_info.value.status_code == 403


@pytest.mark.parametrize(
    "query",
    [
        "db['upload' + '-data'].find({})",
        "db[''.join(['upload', '-data'])].find({})",
        "db.get_collection('upload' + '-data').find({})",
    ],
)
def test_general_user_cannot_hide_protected_collection_in_expression(query):
    with pytest.raises(HTTPException) as exc_info:
        cosmos_access.require_query_access("general-oid", "dataflow", query)

    assert exc_info.value.status_code == 403


def test_general_user_query_check_fails_closed_on_invalid_syntax():
    with pytest.raises(HTTPException) as exc_info:
        cosmos_access.require_query_access("general-oid", "dataflow", "db[")

    assert exc_info.value.status_code == 403


def test_general_user_cannot_hide_lookup_collection_in_expression():
    query = (
        "db['patient'].aggregate(["
        "{'$lookup': {'from': 'upload-' + 'data', 'localField': '_id', "
        "'foreignField': 'patient_id', 'as': 'uploads'}}])"
    )

    with pytest.raises(HTTPException) as exc_info:
        cosmos_access.require_query_access("general-oid", "dataflow", query)

    assert exc_info.value.status_code == 403
