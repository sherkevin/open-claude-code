"""Real pinned Harness durable parent lifecycle: no prompt or model request."""
import os

import pytest
from fastapi.testclient import TestClient
from app.main import create_app
from app.native_jobs_deployment_mode import NativeJobsDeploymentMode, initialize_schema, MigrationApproval
from app.native_jobs_admission import TABLE
from test_api import PASSWORD, conversation, login
from test_harness_real_runtime import image_fixture_settings, model_server
from test_harness_jobs_terminal_runtime import SESSION, _seed_balanced_session, _bind_session, _path

def test_real_durable_read_and_reopen(tmp_path, model_server):
    if not os.getenv("HARNESS_TEST_NODE") or not os.getenv("HARNESS_TEST_SOURCE"):
        pytest.skip("requires pinned Node Harness")
    base, requests = model_server
    settings = image_fixture_settings(tmp_path, os.environ['HARNESS_TEST_NODE'], os.environ['HARNESS_TEST_SOURCE'], base)
    settings.harness_native_state_enabled = True
    settings.native_jobs_deployment_mode = 'durable'
    app = create_app(settings)
    with TestClient(app) as client:
        service = app.state.service
        initialize_schema(service.db)
        mode = NativeJobsDeploymentMode(service.db, enabled=True)
        mode.bootstrap_legacy(MigrationApproval(operator='test', evidence='isolated', legacy_runtime_creation_fenced=True))
        mode.migrate_to_durable(MigrationApproval(operator='test', evidence='isolated', expected_revision=1, legacy_runtime_creation_fenced=True))
        service.create_user({'username':'admin','display_name':'admin','password':PASSWORD,'role':'admin'})
        login(client)
        cid = conversation(client)['id']
        workspace = settings.data_dir / 'workspaces' / cid
        private = settings.data_dir / 'harness' / cid
        workspace.mkdir(parents=True, exist_ok=True)
        _seed_balanced_session(private / 'sessions', SESSION, workspace)
        _bind_session(service,cid)
        response=client.get(_path(cid))
        assert response.status_code == 200, response.text
        assert response.json()['execution_enabled'] is False
        assert len(requests)==0
        row=service.db.one(f'SELECT generation,state FROM {TABLE} WHERE conversation_id=?',(cid,))
        assert row['generation']==1 and row['state']=='released', dict(row)
    with TestClient(create_app(settings)) as client:
        login(client)
        response=client.get(_path(cid))
        assert response.status_code==200, response.text
        row=client.app.state.service.db.one(f'SELECT generation,state FROM {TABLE} WHERE conversation_id=?',(cid,))
        assert row['generation']==2 and row['state']=='released', dict(row)
        assert len(requests)==0
