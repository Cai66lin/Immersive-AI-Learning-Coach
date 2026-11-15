"""内存ASGI回收协议，不运行完整后端或真实端口。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from task_trash_test_support import sample, references
import httpx
from fastapi import FastAPI
from app.routers import task_trash
from app.services.runtime_activity import RuntimeActivity
from app.services.task_queue_repository import QueueRepository
from app.services.task_trash.service import TrashService, get_service


class TrashRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_routes_keep_snapshot_private_and_require_removal_ack(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            service = TrashService(root, QueueRepository(root / "backend/data/queue.sqlite3"), RuntimeActivity())
            app = FastAPI()
            app.include_router(task_trash.router, prefix="/api")
            with patch.object(task_trash, "get_service", return_value=service):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
                    archived = (await client.post("/api/task-trash/archive", json=sample())).json()["data"]
                    operation = archived["id"]
                    self.assertEqual(archived["state"], "archive_ready")
                    listing = await client.get("/api/task-trash")
                    self.assertNotIn("未发送草稿", listing.text)
                    denied = await client.post(f"/api/task-trash/{operation}/removed", json={"references": sample()["references"]})
                    self.assertEqual(denied.status_code, 409)
                    self.assertEqual((await client.post(f"/api/task-trash/{operation}/removed", json={"references": references()})).status_code, 200)
                    restored = await client.post(f"/api/task-trash/{operation}/restore")
                    self.assertEqual(restored.json()["data"]["snapshot"]["chat"]["draft"], "未发送草稿")
                    self.assertEqual((await client.post(f"/api/task-trash/{operation}/restored")).status_code, 200)
                    denied = await client.post("/api/task-trash/archive", json={**sample("other"), "directory": "C:/"})
                    self.assertEqual(denied.status_code, 409)

    def test_production_profile_never_constructs_trash_service(self):
        with patch.dict("os.environ", {"BILINOTE_PROFILE": "production"}):
            with self.assertRaises(ValueError):
                get_service()


if __name__ == "__main__":
    unittest.main()
