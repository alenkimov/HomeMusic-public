"""Tests for Device Connect remote control and Group Jam in-memory rooms."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api import playback_devices
from app.jam import JamAnchor, JamManager, JamTrack


def test_jam_room_lifecycle_host_handoff_and_sync():
    mgr = JamManager()
    t1 = JamTrack(ref="lib:1", title="Track 1", artist="Artist A", duration_s=180)
    t2 = JamTrack(ref="lib:2", title="Track 2", artist="Artist B", duration_s=200)

    room, users = mgr.create(
        user_id=1,
        username="alex",
        device_id="device-host-1111",
        anchor=JamAnchor(track=t1, queue=[t1], index=0, playing=True, position_ms=12000),
    )
    assert len(room.code) == 6
    assert room.host_user_id == 1
    assert users == {1}
    assert len(mgr.list_rooms()) == 1

    # Guest joins
    joined = mgr.join(room.code, user_id=2, username="kawa", device_id="device-guest-2222")
    assert joined is not None
    room2, users2 = joined
    assert len(room2.participants) == 2
    assert users2 == {1, 2}

    # Guest cannot sync, only host can
    with pytest.raises(PermissionError):
        mgr.sync(room.code, device_id="device-guest-2222", anchor=JamAnchor(playing=False))

    # Host syncs playback anchor
    synced = mgr.sync(
        room.code,
        device_id="device-host-1111",
        anchor=JamAnchor(track=t1, queue=[t1], index=0, playing=True, position_ms=45000),
    )
    assert synced is not None
    assert synced[0].anchor.position_ms == 45000
    assert synced[0].anchor.server_time_ms > 0

    # Guest can append track to Jam queue
    queued = mgr.append_track(room.code, device_id="device-guest-2222", track=t2)
    assert queued is not None
    assert len(queued[0].anchor.queue) == 2

    # Host leaves -> guest becomes host automatically
    after_host_left, affected = mgr.leave(room.code, device_id="device-host-1111")
    assert after_host_left is not None
    assert after_host_left.host_user_id == 2
    assert after_host_left.host_device_id == "device-guest-2222"
    assert affected == {1, 2}

    # Last participant leaves -> room disappears
    after_last_left, affected2 = mgr.leave(room.code, device_id="device-guest-2222")
    assert after_last_left is None
    assert affected2 == {2}
    assert mgr.list_rooms() == []


@pytest.mark.asyncio
async def test_device_connect_state_and_command():
    playback_devices._devices.clear()
    playback_devices._transfers.clear()
    user = MagicMock(id=42)
    resp = MagicMock(headers={})

    await playback_devices.presence(
        playback_devices.Presence(id="device-pc-111111", name="Chrome · Windows", mobile=False),
        resp,
        user,
    )
    await playback_devices.presence(
        playback_devices.Presence(id="device-ph-222222", name="Safari · iPhone", mobile=True),
        resp,
        user,
    )

    with patch.object(playback_devices.bus, "publish") as pub:
        await playback_devices.push_state(
            playback_devices.DeviceStateIn(
                device="device-pc-111111",
                playback=playback_devices.RemotePlaybackState(
                    playing=True, title="КОД ГИАС", artist="GONE.Fludd", position_s=33.5, duration_s=190.0, volume=0.8
                ),
            ),
            user,
        )
        pub.assert_called_once()
        assert pub.call_args[0][1] == "playback_state"

    # Presence from phone sees PC's playback state
    out = await playback_devices.presence(
        playback_devices.Presence(id="device-ph-222222", name="Safari · iPhone", mobile=True),
        resp,
        user,
    )
    assert len(out.devices) == 1
    assert out.devices[0].playback is not None
    assert out.devices[0].playback.title == "КОД ГИАС"

    # Phone sends remote pause command to PC
    with patch.object(playback_devices.bus, "publish") as pub:
        await playback_devices.send_command(
            playback_devices.RemoteCommandIn(source="device-ph-222222", target="device-pc-111111", action="pause"),
            user,
        )
        pub.assert_called_once_with(
            42,
            "playback_command",
            {"source": "device-ph-222222", "target": "device-pc-111111", "action": "pause", "value": None},
        )

    # Sending to unknown device raises 409
    with pytest.raises(HTTPException) as exc:
        await playback_devices.send_command(
            playback_devices.RemoteCommandIn(source="device-ph-222222", target="device-ghost-999", action="next"),
            user,
        )
    assert exc.value.status_code == 409
