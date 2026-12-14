from unittest.mock import patch

from services.azure_auth import TokenClaims


def test_document_history_rejects_inaccessible_account(client):
    with (
        patch(
            "services.rbac.extract_claims_from_token",
            return_value=TokenClaims(
                email="user@test.com", roles=["Analyst"], oid="general-oid"
            ),
        ),
        patch("routes.data_documents.exchange_token_obo", return_value="arm-token"),
        patch(
            "routes.data_documents.list_cosmos_resources",
            return_value=[{"id": "/subscriptions/test/accounts/allowed"}],
        ),
        patch("routes.data_documents.get_document_history") as mock_history,
    ):
        response = client.post(
            "/data/document_history",
            headers={"authorization": "Bearer valid-token"},
            json={
                "account_id": "/subscriptions/test/accounts/denied",
                "database_name": "dataflow",
                "collection_name": "patient",
                "document_id": "document-id",
            },
        )

    assert response.status_code == 403
    mock_history.assert_not_called()
