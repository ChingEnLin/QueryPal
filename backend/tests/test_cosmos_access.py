import json
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from pymongo.errors import OperationFailure

from services import azure_cosmos_resources, cosmos_access

ACCOUNT_ID = (
    "/subscriptions/test/resourceGroups/test/providers/"
    "Microsoft.DocumentDb/databaseAccounts/example"
)
COMMITTEE_GROUP_ID = "fc1c0383-7094-47f9-871d-d2be994546a1"


@pytest.fixture(autouse=True)
def clear_cosmos_access_caches():
    azure_cosmos_resources._rbac_connections.cache_clear()
    azure_cosmos_resources._database_info_cache.clear()
    yield
    azure_cosmos_resources._rbac_connections.cache_clear()
    azure_cosmos_resources._database_info_cache.clear()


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


def test_account_discovery_skips_rbac_denied_collections(monkeypatch):
    client = MagicMock()
    dataflow_db = MagicMock()
    test_db = MagicMock()
    patient_collection = MagicMock()
    denied_collection = MagicMock()

    client.list_database_names.return_value = ["dataflow", "test"]
    client.__getitem__.side_effect = {"dataflow": dataflow_db, "test": test_db}.get
    dataflow_db.list_collection_names.return_value = ["patient", "upload-data"]
    dataflow_db.__getitem__.return_value = patient_collection
    patient_collection.count_documents.return_value = 221
    test_db.list_collection_names.return_value = ["models"]
    test_db.__getitem__.return_value = denied_collection
    denied_collection.count_documents.side_effect = OperationFailure(
        "not authorized", code=13
    )
    monkeypatch.setattr(
        azure_cosmos_resources.pymongo, "MongoClient", lambda _connection: client
    )

    result = azure_cosmos_resources.get_cosmosdb_info_from_conn_str(
        "mongodb://general", frozenset()
    )

    assert result == [
        {
            "name": "dataflow",
            "collections": [{"name": "patient", "count": 221}],
            "totalDocuments": 221,
            "size": None,
        }
    ]


def test_account_discovery_propagates_non_authorization_errors(monkeypatch):
    client = MagicMock()
    database = MagicMock()
    collection = MagicMock()

    client.list_database_names.return_value = ["dataflow"]
    client.__getitem__.return_value = database
    database.list_collection_names.return_value = ["patient"]
    database.__getitem__.return_value = collection
    collection.count_documents.side_effect = OperationFailure("timeout", code=50)
    monkeypatch.setattr(
        azure_cosmos_resources.pymongo, "MongoClient", lambda _connection: client
    )

    with pytest.raises(OperationFailure) as exc_info:
        azure_cosmos_resources.get_cosmosdb_info_from_conn_str(
            "mongodb://general", frozenset()
        )

    assert exc_info.value.code == 50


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
