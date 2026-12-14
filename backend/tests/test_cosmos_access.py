import json

import pytest
from fastapi import HTTPException

from services import azure_cosmos_resources, cosmos_access

ACCOUNT_ID = (
    "/subscriptions/test/resourceGroups/test/providers/"
    "Microsoft.DocumentDb/databaseAccounts/example"
)
COMMITTEE_GROUP_ID = "fc1c0383-7094-47f9-871d-d2be994546a1"


@pytest.fixture(autouse=True)
def clear_cosmos_access_caches():
    azure_cosmos_resources._rbac_connections.cache_clear()
    yield
    azure_cosmos_resources._rbac_connections.cache_clear()


def test_selects_general_and_committee_credentials(monkeypatch):
    monkeypatch.setenv("DATA_PROTECTION_COMMITTEE_GROUP_OID", COMMITTEE_GROUP_ID)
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
            ACCOUNT_ID, "unused-arm-token", frozenset({"unrelated-group"})
        )
        == "mongodb://general"
    )
    assert (
        azure_cosmos_resources.get_connection_string(
            ACCOUNT_ID, "unused-arm-token", frozenset({COMMITTEE_GROUP_ID})
        )
        == "mongodb://committee"
    )


def test_general_user_cannot_access_upload_data():
    with pytest.raises(HTTPException) as exc_info:
        cosmos_access.require_collection_access(
            frozenset({"unrelated-group"}), "dataflow", "upload-data"
        )

    assert exc_info.value.status_code == 403


def test_committee_user_can_access_upload_data(monkeypatch):
    monkeypatch.setenv(
        "DATA_PROTECTION_COMMITTEE_GROUP_OID", COMMITTEE_GROUP_ID.upper()
    )

    cosmos_access.require_collection_access(
        frozenset({COMMITTEE_GROUP_ID}), "dataflow", "upload-data"
    )


def test_missing_committee_group_configuration_fails_closed(monkeypatch):
    monkeypatch.delenv("DATA_PROTECTION_COMMITTEE_GROUP_OID", raising=False)

    with pytest.raises(HTTPException) as exc_info:
        cosmos_access.require_collection_access(
            frozenset({COMMITTEE_GROUP_ID}), "dataflow", "upload-data"
        )

    assert exc_info.value.status_code == 403


def test_general_user_cannot_query_upload_data_via_lookup():
    query = (
        "db['patient'].aggregate(["
        "{'$lookup': {'from': 'upload-data', 'localField': '_id', "
        "'foreignField': 'patient_id', 'as': 'uploads'}}])"
    )

    with pytest.raises(HTTPException) as exc_info:
        cosmos_access.require_query_access(frozenset(), "dataflow", query)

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
        cosmos_access.require_query_access(frozenset(), "dataflow", query)

    assert exc_info.value.status_code == 403


def test_general_user_query_check_fails_closed_on_invalid_syntax():
    with pytest.raises(HTTPException) as exc_info:
        cosmos_access.require_query_access(frozenset(), "dataflow", "db[")

    assert exc_info.value.status_code == 403


def test_general_user_cannot_hide_lookup_collection_in_expression():
    query = (
        "db['patient'].aggregate(["
        "{'$lookup': {'from': 'upload-' + 'data', 'localField': '_id', "
        "'foreignField': 'patient_id', 'as': 'uploads'}}])"
    )

    with pytest.raises(HTTPException) as exc_info:
        cosmos_access.require_query_access(frozenset(), "dataflow", query)

    assert exc_info.value.status_code == 403
