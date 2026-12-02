"""Regression tests for production security, path consistency, and API hardening."""
import pytest
from httpx import ASGITransport, AsyncClient

from app.config import get_image_dir, get_upload_dir, sanitize_filename
from app.main import app
from graph.nodes import get_upload_dir as nodes_get_upload_dir


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def test_sanitize_filename_blocks_traversal():
    assert sanitize_filename("policy.pdf") == "policy.pdf"
    assert sanitize_filename("/tmp/evil/policy.pdf") == "policy.pdf"
    assert sanitize_filename("..\\..\\secret.pdf") == "secret.pdf"

    for bad in ("", ".", "..", "/", "../..", "bad\x00name.pdf"):
        with pytest.raises(ValueError):
            sanitize_filename(bad)


def test_upload_and_image_dirs_single_source_of_truth():
    assert get_upload_dir() == nodes_get_upload_dir()
    assert get_upload_dir().exists()
    assert get_image_dir().exists()


@pytest.mark.asyncio
async def test_root_and_health_endpoints(client):
    root_res = await client.get("/")
    assert root_res.status_code == 200
    assert root_res.json()["docs"] == "/docs"

    health_res = await client.get("/health")
    assert health_res.status_code == 200
    body = health_res.json()
    assert body["status"] == "ok"
    assert body["mode"] == "strict_document_only"
    assert body["database"] in {"connected", "unavailable"}


@pytest.mark.asyncio
async def test_delete_invalid_filename_rejected(client):
    res = await client.delete("/api/v1/documents/..")
    assert res.status_code in {400, 404}


@pytest.mark.asyncio
async def test_nonexistent_thread_returns_404(client):
    patch_res = await client.patch(
        "/api/v1/threads/nonexistent-thread-id-999",
        json={"title": "Updated"},
    )
    assert patch_res.status_code == 404

    del_res = await client.delete("/api/v1/threads/nonexistent-thread-id-999")
    assert del_res.status_code == 404
