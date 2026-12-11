import base64
import socket
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import socks

from app.catalog import spotify_collection_pb2 as wire
from app.catalog import spotify_session

CATALOG_URI = "spotify:track:0123456789abcdefghijkl"
LOCAL_URI = "spotify:local:Artist:Album:Local%20song:210"


def _page(*items: wire.CollectionItem, token: str = "") -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value = response
    response.content = wire.PageResponse(items=items, next_page_token=token).SerializeToString()
    return response


def test_saved_collection_uses_all_pages_for_check_and_import(monkeypatch):
    def make_pages():
        return [
            _page(
                wire.CollectionItem(uri=CATALOG_URI, added_at=20),
                wire.CollectionItem(uri="spotify:album:0123456789abcdefghijkl", added_at=40),
                wire.CollectionItem(uri="spotify:local:Artist:Album:Removed:120", is_removed=True),
                token="page-two",
            ),
            _page(
                wire.CollectionItem(uri=LOCAL_URI, added_at=30),
                wire.CollectionItem(uri=CATALOG_URI, added_at=20),
            ),
        ]

    api = MagicMock()
    session = SimpleNamespace(api=lambda: api, username=lambda: "listener", get_user_attribute=lambda _: "free")
    tracks = MagicMock(return_value=[{"track": {"uri": LOCAL_URI}}])
    monkeypatch.setattr(spotify_session, "_tracks", tracks)

    api.send.side_effect = make_pages()
    checked = spotify_session._perform(session, "check", {})
    assert checked["liked_read"] == 2
    tracks.assert_not_called()

    api.send.reset_mock()
    api.send.side_effect = make_pages()
    result = spotify_session._perform(session, "collection", {})
    assert result["expected"] == 2
    assert result["tracks"] == tracks.return_value
    tracks.assert_called_once_with(api, [
        {"uri": LOCAL_URI, "metadata": {"added_at": 30}},
        {"uri": CATALOG_URI, "metadata": {"added_at": 20}},
    ])
    requests = [wire.PageRequest.FromString(call.args[3]) for call in api.send.call_args_list]
    assert [request.pagination_token for request in requests] == ["", "page-two"]
    for call, request in zip(api.send.call_args_list, requests, strict=True):
        assert call.args[:2] == ("POST", "/collection/v2/paging")
        assert (request.username, request.set, request.limit) == ("listener", "collection", 300)


def test_saved_collection_rejects_repeated_page_token():
    api = MagicMock()
    api.send.side_effect = [_page(token="repeated"), _page(token="repeated")]

    with pytest.raises(spotify_session.SessionError):
        spotify_session._liked_rows(api, "listener")

    assert api.send.call_count == 2


def test_recording_isrc_batch_uses_only_exact_unambiguous_spotify_records():
    ids = [f"{i:022d}" for i in range(1, 5)]
    api = MagicMock()
    session = SimpleNamespace(api=lambda: api, username=lambda: "listener", get_user_attribute=lambda _: "free")

    def metadata(ident, *codes):
        value = spotify_session.metadata.Track(name="Song", gid=spotify_session.TrackId(ident).get_gid())
        for code in codes:
            value.external_id.add(type="isrc", id=code)
        return value.SerializeToString()

    api.get_ext_metadata_batched.return_value = [metadata(ids[0], "US-ABC-19-00001"), metadata(ids[0], "USABC1900001"),
                                                 metadata(ids[2], "USABC1900002", "USABC1900003"), None]
    result = spotify_session._perform(session, "recording_isrcs", {"ids": ids})
    assert result == {"isrcs": {ids[0]: "USABC1900001"}}
    api.get_ext_metadata_batched.assert_called_once_with([spotify_session.extension.TRACK_V4] * len(ids),
                                                        [f"spotify:track:{ident}" for ident in ids])


def test_open_ap_socket_tunnels_http_connect_with_auth():
    received: list[bytes] = []
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def serve() -> None:
        conn, _ = server.accept()
        with conn:
            data = conn.recv(4096)
            received.append(data)
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\nOK")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        sock = spotify_session._open_ap_socket("ap-gew1.spotify.com", 443, f"http://u%3A1:p%402@127.0.0.1:{port}")
        try:
            assert sock.recv(2) == b"OK"
            assert sock.gettimeout() is None
        finally:
            sock.close()
    finally:
        thread.join(timeout=2)
        server.close()

    request_text = received[0].decode("ascii")
    expected_auth = base64.b64encode(b"u:1:p@2").decode("ascii")
    assert request_text.startswith("CONNECT ap-gew1.spotify.com:443 HTTP/1.1\r\n")
    assert f"Proxy-Authorization: Basic {expected_auth}\r\n" in request_text


def test_open_ap_socket_rejects_non_2xx_http_connect():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def serve() -> None:
        conn, _ = server.accept()
        with conn:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        with pytest.raises(ConnectionError, match="407"):
            spotify_session._open_ap_socket("ap-gew1.spotify.com", 443, f"http://127.0.0.1:{port}")
    finally:
        thread.join(timeout=2)
        server.close()


def test_open_ap_socket_uses_socks5_with_remote_dns(monkeypatch):
    fake_sock = MagicMock()
    calls: list[dict[str, object]] = []

    def fake_create(dest, **kwargs):
        calls.append({"dest": dest, **kwargs})
        return fake_sock

    monkeypatch.setattr(socks, "create_connection", fake_create)
    result = spotify_session._open_ap_socket("ap-gew1.spotify.com", 4070, "socks5h://user:pass%21@10.0.0.2:1080")
    assert result is fake_sock
    fake_sock.settimeout.assert_called_once_with(None)
    assert calls == [{
        "dest": ("ap-gew1.spotify.com", 4070),
        "timeout": 10,
        "proxy_type": socks.SOCKS5,
        "proxy_addr": "10.0.0.2",
        "proxy_port": 1080,
        "proxy_rdns": True,
        "proxy_username": "user",
        "proxy_password": "pass!",
    }]


def test_connect_ap_rejects_non_spotify_hosts():
    with pytest.raises(ValueError, match="Spotify access point"):
        spotify_session._connect_ap("example.com:443")
