"""Media deadlines and file checks without a daemon or Telegram."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from conftest import FakeMessage

from tgagent import mcp_server


@pytest.fixture
def rpc(monkeypatch):
    monkeypatch.setattr(mcp_server, "_try_autostart", MagicMock())
    monkeypatch.setattr(mcp_server.aiohttp, "UnixConnector", MagicMock())
    session = MagicMock()
    monkeypatch.setattr(mcp_server.aiohttp, "ClientSession", session)
    post = MagicMock()
    session.return_value.__aenter__.return_value = SimpleNamespace(post=post)
    return session, post.return_value.__aenter__


@pytest.mark.parametrize("method", ["history", "view", "download", "download_many"])
async def test_slow_response_is_not_a_missing_daemon(rpc, method, tmp_path):
    session, enter = rpc
    enter.return_value.json = AsyncMock(side_effect=TimeoutError)
    download = method.startswith("download")
    params = {"dest": str(tmp_path)} if download else {}
    with pytest.raises(RuntimeError, match="timed out") as exc:
        await mcp_server.call(method, **params)
    assert session.call_args.kwargs["timeout"].total == (120 if method == "history" else 600)
    assert "daemon start" not in str(exc.value)
    if download:
        assert str(tmp_path) in str(exc.value) and "Check files" in str(exc.value)


async def test_missing_socket_still_suggests_start(rpc, monkeypatch):
    _, enter = rpc
    enter.side_effect = FileNotFoundError
    monkeypatch.setattr(mcp_server.config, "setup_hint", lambda: None)
    with pytest.raises(RuntimeError, match="daemon start"):
        await mcp_server.call("view")


async def test_downloads_only_count_complete_files(service, tmp_path):
    empty = tmp_path / "empty"
    empty.touch()
    file = tmp_path / "file"
    file.write_bytes(b"abc")
    msgs = [
        FakeMessage(id=i, media=True, document=SimpleNamespace(size=size))
        for i, size in enumerate([3, 3, 3, 4, 3], start=1)
    ]
    service.resolve = AsyncMock(return_value="me")
    service.client = AsyncMock()
    service.client.get_messages.side_effect = [msgs[0], msgs]
    service.client.download_media.side_effect = [
        None, None, str(tmp_path / "missing"), str(empty), str(file), str(file),
    ]
    with pytest.raises(ValueError, match="no file"):
        await service.download("me", 1)
    result = await service.download_many("me", [1, 2, 3, 4, 5])
    assert result["saved"] == 1 and result["failed"] == 4
    assert result["total_bytes"] == 3
    assert result["files"] == [{"message_id": 5, "path": str(file), "bytes": 3}]
