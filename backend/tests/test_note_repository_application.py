"""在合成项目根验证新权威的实际应用生命周期；仅ASGI，不监听或外发。"""

import importlib.util
import asyncio
import io
import logging
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest


def test_new_authority_application_save_close_and_reopen_in_synthetic_project():
    with patch.dict(os.environ, {'BILINOTE_NOTE_STORAGE': 'repository-v1'}):
        asyncio.run(verify_application())


async def verify_application():
    # 此模块只能由带文件／SQLite／网络守卫的独立助手显式运行。
    from bilinote_runtime import profile
    from app.services.note_repository import get_runtime
    source = Path(__file__).resolve().parents[1]
    root = profile.PROJECT_ROOT
    allowed = Path(os.environ['NOTE_REPOSITORY_TEST_ROOT']).resolve()
    root.resolve().relative_to(allowed)
    before = Path.cwd()
    try:
        with patch('faulthandler.enable'), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            spec = importlib.util.spec_from_file_location('new_repository_main', source / 'main.py')
            main = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(main)
            with patch.object(main.get_media_health(), 'start_verification'):
                for reopened in (False, True):
                    async with main.app.router.lifespan_context(main.app):
                        runtime = main.app.state.note_repository_runtime
                        assert runtime.repository.root == profile.project_paths().note_repository
                        assert runtime.repository.root.is_relative_to(allowed)
                        assert Path(main.task_queue.get_repository().path) == runtime.repository.database.path
                        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://synthetic') as client:
                            status = (await client.get('/api/note-repository/status')).json()
                            assert status['enabled'] is True
                            queue = (await client.get('/api/queue_status')).json()['data']
                            assert queue['manual_paused'] is True
                            if not reopened:
                                response = await client.post('/api/note-repository/notes', json={'note_id': 'synthetic-note', 'operation_id': 'create-1'})
                                assert response.status_code == 200
                                runtime.repository.start_run('synthetic-note', {'model_name': 'synthetic'}, run_id='synthetic-run')
                                published = runtime.repository.publish('synthetic-run', {'markdown': '合成正文'})
                                revision = published['revision_id']
                                response = await client.put('/api/note-repository/notes/synthetic-note/attachments/reading', json={
                                    'operation_id': 'reading-1', 'revision_id': revision, 'kind': 'markdown', 'value': {'offset': 12}, 'expected_version': 0})
                                assert response.json()['saved'] is True
                            note = (await client.get('/api/note-repository/notes/synthetic-note')).json()
                            assert note['head'] == revision
                            assert note['revisions'][0]['payload']['markdown'] == '合成正文'
                            attached = (await client.get('/api/note-repository/notes/synthetic-note/attachments')).json()
                            assert attached['reading'][0]['value'] == {'offset': 12}
                    assert runtime.closed is True
                from bilinote_runtime.note_repository.contracts import RepositoryError
                with pytest.raises(RepositoryError, match='repository_not_ready'):
                    get_runtime(required=False)
    finally:
        from app.db.engine import engine
        engine.dispose()
        logging.shutdown()
        os.chdir(before)
