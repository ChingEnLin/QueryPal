import json

import pytest
from psycopg2.extensions import adapt
from psycopg2.extras import Json

from services import pg_row_service as s


def test_browse_builds_where_order_limit_offset():
    q, params = s.build_browse(
        "public",
        "orders",
        {"id", "status", "total"},
        [{"column": "status", "op": "=", "value": "paid"}],
        {"column": "total", "dir": "desc"},
        50,
        100,
    )
    assert q == (
        'SELECT * FROM "public"."orders" WHERE "status" = %s '
        'ORDER BY "total" DESC LIMIT %s OFFSET %s'
    )
    assert params == ["paid", 50, 100]


def test_browse_nullary_operator_binds_no_value():
    q, params = s.build_browse(
        "public",
        "orders",
        {"id", "note"},
        [{"column": "note", "op": "isnull"}],
        None,
        50,
        0,
    )
    assert '"note" IS NULL' in q
    assert params == [50, 0]


def test_unknown_column_is_rejected():
    with pytest.raises(s.RowError):
        s.build_browse(
            "public",
            "orders",
            {"id"},
            [{"column": "secret", "op": "=", "value": 1}],
            None,
            50,
            0,
        )


def test_unsupported_operator_is_rejected():
    with pytest.raises(s.RowError):
        s.build_browse(
            "public",
            "orders",
            {"id"},
            [{"column": "id", "op": "; drop", "value": 1}],
            None,
            50,
            0,
        )


def test_count_builds_matching_where():
    q, params = s.build_count(
        "public", "orders", {"status"}, [{"column": "status", "op": "=", "value": "x"}]
    )
    assert q == 'SELECT count(*) FROM "public"."orders" WHERE "status" = %s'
    assert params == ["x"]


def test_insert_builds_columns_and_params_in_order():
    q, params = s.build_insert(
        "public",
        "orders",
        {"status": "text", "total": "numeric"},
        {"status": "paid", "total": 9.5},
    )
    assert q == (
        'INSERT INTO "public"."orders" ("status", "total") '
        "VALUES (%s, %s) RETURNING *"
    )
    assert params == ["paid", 9.5]


def test_update_binds_set_then_pk():
    q, params = s.build_update(
        "public",
        "orders",
        {"status": "text", "total": "numeric"},
        ["id"],
        {"id": 7},
        {"status": "refunded"},
    )
    assert q == (
        'UPDATE "public"."orders" SET "status" = %s WHERE "id" = %s RETURNING *'
    )
    assert params == ["refunded", 7]


@pytest.mark.parametrize("column_type", ["json", "jsonb"])
@pytest.mark.parametrize(
    "value", [{"items": [1, 2]}, [{"value": 3}], "text", "", 3, False, None]
)
@pytest.mark.parametrize("operation", ["insert", "update"])
def test_writes_adapt_json_values_without_changing_enums_or_arrays(
    column_type, value, operation
):
    allowed = {"status": "USER-DEFINED", "meta": column_type, "tags": "ARRAY"}
    values = {"status": "approved", "meta": value, "tags": ["a", "b"]}
    if operation == "insert":
        _, params = s.build_insert("public", "records", allowed, values)
    else:
        _, params = s.build_update(
            "public", "records", allowed, ["id"], {"id": 7}, values
        )
        assert params[-1] == 7
    assert params[0] == "approved"
    assert params[2] == ["a", "b"]
    assert adapt(params[2]).getquoted() == b"ARRAY['a','b']"
    if value is None:
        assert params[1] is None
    else:
        assert isinstance(params[1], Json)
        assert json.loads(params[1].dumps(params[1].adapted)) == value
        assert adapt(params[1]).getquoted()


def test_delete_binds_pk():
    q, params = s.build_delete("public", "orders", ["id"], {"id": 7})
    assert q == 'DELETE FROM "public"."orders" WHERE "id" = %s RETURNING *'
    assert params == [7]


def test_write_without_primary_key_raises():
    with pytest.raises(s.NoPrimaryKey):
        s.build_delete("public", "logs", [], {"id": 1})
    with pytest.raises(s.NoPrimaryKey):
        s.build_update("public", "logs", {"id": "integer"}, [], {"id": 1}, {"x": 1})


def test_update_pk_mismatch_raises():
    with pytest.raises(s.RowError):
        s.build_update(
            "public",
            "orders",
            {"status": "text"},
            ["id"],
            {"wrong": 1},
            {"status": "x"},
        )


def test_write_wraps_db_error_as_rowerror():
    from unittest.mock import MagicMock
    import psycopg2

    cur = MagicMock()
    cur.__enter__ = lambda self=cur: cur
    cur.__exit__ = lambda *a: False
    cur.execute.side_effect = psycopg2.Error("null value violates not-null constraint")
    conn = MagicMock()
    conn.cursor.return_value = cur
    with pytest.raises(s.RowError):
        s.insert_row(conn, "public", "orders", {"status": "text"}, {"status": "x"})


def test_browse_wraps_db_error_as_rowerror():
    from unittest.mock import MagicMock
    import psycopg2

    cur = MagicMock()
    cur.__enter__ = lambda self=cur: cur
    cur.__exit__ = lambda *a: False
    cur.execute.side_effect = psycopg2.Error("permission denied for table orders")
    conn = MagicMock()
    conn.cursor.return_value = cur
    with pytest.raises(s.RowError):
        s.browse(conn, "public", "orders", {"status"}, ["id"], [], None, 50, 0)


def test_update_row_captures_before_image_for_diff():
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.__enter__ = lambda self=cur: cur
    cur.__exit__ = lambda *a: False
    cur.description = [("id",), ("status",)]
    cur.fetchone.return_value = (7, "old")  # SELECT pre-image
    cur.fetchall.return_value = [(7, "new")]  # UPDATE ... RETURNING *
    conn = MagicMock()
    conn.cursor.return_value = cur
    result = s.update_row(
        conn,
        "public",
        "orders",
        {"status": "text"},
        ["id"],
        {"id": 7},
        {"status": "new"},
    )
    assert result["before"] == {"id": 7, "status": "old"}
    assert result["rows"] == [[7, "new"]]
