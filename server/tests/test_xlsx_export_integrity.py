import hashlib
import logging
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from app.artifacts import MAX_COLUMNS, xlsx_bytes
from app.config import Settings
from app.main import create_app
from app.security import AppError
from test_api import PASSWORD, login


def read_cells(payload):
    namespace = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with ZipFile(BytesIO(payload)) as workbook:
        sheet = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
    assert sheet.find(".//s:f", namespace) is None
    rows = []
    for row in sheet.findall(".//s:row", namespace):
        cells = []
        for cell in row.findall("s:c", namespace):
            kind = cell.get("t")
            value = cell.find("s:v" if kind == "n" else "s:is/s:t", namespace)
            assert value is not None
            cells.append((kind, value.text))
        rows.append(cells)
    return rows


def read_rows(payload):
    return [[value for _, value in row] for row in read_cells(payload)]


def test_typed_counts_keep_identifiers_formulas_and_high_precision_as_text():
    sample = [3, 0, -12.375, 0.1, 999_999_999_999_999, 1_234_567_890_123_456,
              1.2345678901234567, 5e-324, "0003", "=1+2", "-3", None, True]
    cells = read_cells(xlsx_bytes([{"rows": [sample]}]))[1]
    assert cells == [
        ("n", "3"), ("n", "0"), ("n", "-12.375"), ("n", "0.1"),
        ("n", "999999999999999"), ("inlineStr", "1234567890123456"),
        ("inlineStr", "1.2345678901234567"), ("inlineStr", "5e-324"),
        ("inlineStr", "0003"), ("inlineStr", "'=1+2"), ("inlineStr", "'-3"),
        ("inlineStr", None), ("inlineStr", "TRUE"),
    ]


def test_headers_alias_uses_the_supplied_titles_on_workspace_and_api_inputs():
    from app.models import XlsxSheet

    alias = {"name": "汇总", "headers": ["业务目录", "记录数"], "rows": [["费用类型", 3]]}
    canonical = XlsxSheet(**alias).model_dump()
    assert canonical["columns"] == alias["headers"]
    assert read_cells(xlsx_bytes([alias])) == read_cells(xlsx_bytes([canonical])) == [
        [("inlineStr", "业务目录"), ("inlineStr", "记录数")],
        [("inlineStr", "费用类型"), ("n", "3")],
    ]
    with pytest.raises(AppError) as conflict:
        xlsx_bytes([{**alias, "columns": ["其他列"]}])
    assert conflict.value.code == "ARTIFACT_COLUMNS_INVALID"


def test_column_limit_preserves_explicit_projection_and_first_seen_order():
    first = {f"字段{i}": i for i in range(MAX_COLUMNS - 1)}
    rows = [first, {"末列": 0}, {"额外列": 1}]
    assert read_rows(xlsx_bytes([{"rows": rows[:2]}]))[0] == [*first, "末列"]
    with pytest.raises(AppError) as exc:
        xlsx_bytes([{"rows": rows}])
    assert exc.value.code == "ARTIFACT_TOO_MANY_COLUMNS"
    assert read_rows(xlsx_bytes([{"rows": rows, "columns": ["末列"]}])) == [
        ["末列"], [None], ["0"], [None],
    ]


def test_download_matches_audit_and_failed_validation_registers_nothing(tmp_path, caplog):
    app = create_app(Settings(data_dir=tmp_path, provider_settings=""))
    with TestClient(app) as client, caplog.at_level(logging.INFO, logger="app.artifacts"):
        app.state.service.create_user({"username": "member", "display_name": "合成账户",
                                      "password": PASSWORD, "role": "member"})
        login(client, "member")
        def export(rows):
            return client.post("/api/v1/artifacts/xlsx", json={"sheets": [{"rows": rows}]})

        rejected = export([{f"列{i}": i for i in range(MAX_COLUMNS + 1)}])
        assert rejected.status_code == 422
        assert rejected.json()["error"]["code"] == "ARTIFACT_TOO_MANY_COLUMNS"
        assert app.state.service.db.all("SELECT id FROM files") == []
        assert list((tmp_path / "files").iterdir()) == []
        assert not any("xlsx_export_created" in message for message in caplog.messages)

        created = export([[-12.375, -1, 0, None, "1234567890123456.7800", "-原样文本"]])
        assert created.status_code == 201
        artifact = created.json()
        downloaded = client.get(artifact["download_path"])
        assert downloaded.status_code == 200
        blob = downloaded.content
        assert read_rows(blob)[1] == ["-12.375", "-1", "0", None, "1234567890123456.7800", "'-原样文本"]
        file_id = artifact["file"]["id"]
        registered = app.state.service.db.one("SELECT user_id, size FROM files WHERE id=?", (file_id,))
        assert registered["size"] == len(blob)
        assert caplog.messages.count(
            f"xlsx_export_created file_id={file_id} owner_id={registered['user_id']} "
            f"bytes={len(blob)} sheets=1 sha256={hashlib.sha256(blob).hexdigest()}"
        ) == 1
