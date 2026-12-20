"""Testy modulu kamery (nastavení, ONVIF parser, výpis událostí, bezpečnost médií, rotace)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from fastapi.testclient import TestClient

from pokladna.camera import (
    CameraService,
    cleanup_old_recordings,
    is_person_event,
    parse_onvif_notifications,
)
from pokladna.db import Database
from pokladna.main import create_app


def _make_app(tmp_path: Path) -> tuple[TestClient, Database, CameraService, Path]:
    db = Database(db_path=tmp_path / "pokladna.db", backup_dir=tmp_path / "backups")
    cam_dir = tmp_path / "camera"
    cam_svc = CameraService(db, recordings_dir=cam_dir, ring_dir=tmp_path / "ring")
    app = create_app(db=db, start_eet_worker=False, camera_service=cam_svc, start_camera_worker=False)
    return TestClient(app), db, cam_svc, cam_dir


def test_camera_settings_masking_and_persistence(tmp_path: Path) -> None:
    client, db, _, _ = _make_app(tmp_path)
    headers = {"X-POS-PIN": "1234"}

    # Výchozí stav: vypnuto, bez hesla
    r = client.get("/api/settings", headers=headers)
    assert r.status_code == 200
    s = r.json()["settings"]
    assert s["camera_enabled"] is False
    assert s["camera_password_set"] is False
    assert "camera_password" not in s

    # Uložení nastavení včetně hesla
    r = client.put(
        "/api/settings",
        headers=headers,
        json={
            "camera_enabled": True,
            "camera_host": "192.168.77.51",
            "camera_user": "admin",
            "camera_password": "secret-cam-password",
            "camera_pre_roll_s": 6,
            "camera_post_roll_s": 9,
            "camera_retention_days": 10,
            "camera_max_gb": 15,
        },
    )
    assert r.status_code == 200
    s2 = r.json()["settings"]
    assert s2["camera_enabled"] is True
    assert s2["camera_host"] == "192.168.77.51"
    assert s2["camera_password_set"] is True
    assert "camera_password" not in s2
    assert s2["camera_pre_roll_s"] == 6
    assert s2["camera_retention_days"] == 10

    # Prázdné heslo při dalším uložení zachová původní heslo v DB
    r = client.put(
        "/api/settings",
        headers=headers,
        json={"camera_host": "192.168.77.52", "camera_password": ""},
    )
    assert r.status_code == 200
    assert db.get_all_settings()["camera_password"] == "secret-cam-password"
    assert db.get_all_settings()["camera_host"] == "192.168.77.52"


def test_onvif_notification_parsing() -> None:
    sample_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
                xmlns:wsnt="http://docs.oasis-open.org/wsn/b-2"
                xmlns:tt="http://www.onvif.org/ver10/schema">
      <s:Body>
        <PullMessagesResponse>
          <wsnt:NotificationMessage>
            <wsnt:Topic>tns1:RuleEngine/PeopleDetector/People</wsnt:Topic>
            <wsnt:Message>
              <tt:Message UtcTime="2026-12-20T10:00:00Z">
                <tt:Data>
                  <tt:SimpleItem Name="IsPeople" Value="true"/>
                </tt:Data>
              </tt:Message>
            </wsnt:Message>
          </wsnt:NotificationMessage>
          <wsnt:NotificationMessage>
            <wsnt:Topic>tns1:RuleEngine/LineCrossDetector/LineCross</wsnt:Topic>
            <wsnt:Message>
              <tt:Message UtcTime="2026-12-20T10:00:01Z">
                <tt:Data>
                  <tt:SimpleItem Name="IsLineCross" Value="false"/>
                </tt:Data>
              </tt:Message>
            </wsnt:Message>
          </wsnt:NotificationMessage>
          <wsnt:NotificationMessage>
            <wsnt:Topic>tns1:RuleEngine/CellMotionDetector/Motion</wsnt:Topic>
            <wsnt:Message>
              <tt:Message UtcTime="2026-12-20T10:00:02Z">
                <tt:Data>
                  <tt:SimpleItem Name="IsMotion" Value="true"/>
                </tt:Data>
              </tt:Message>
            </wsnt:Message>
          </wsnt:NotificationMessage>
        </PullMessagesResponse>
      </s:Body>
    </s:Envelope>"""
    events = parse_onvif_notifications(sample_xml)
    assert len(events) == 3
    assert is_person_event(events[0]) is True
    assert is_person_event(events[1]) is False
    assert is_person_event(events[2]) is None


def test_camera_events_listing_and_media_security(tmp_path: Path) -> None:
    client, _, _, cam_dir = _make_app(tmp_path)
    ev_dir = cam_dir / "evt_2026-12-20_10-15-00"
    ev_dir.mkdir(parents=True)
    (ev_dir / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 100)
    (ev_dir / "frame_01.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"1" * 50)
    (ev_dir / "diff_debug.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"2" * 50)
    (ev_dir / "meta.json").write_text(
        json.dumps(
            {
                "event_id": "evt_2026-12-20_10-15-00",
                "date": "2026-12-20",
                "detected_at": "2026-12-20T10:15:00+01:00",
                "clip_duration_s": 14.5,
                "clip_size_mb": 4.2,
                "clip_file": "clip.mp4",
                "frames": ["frame_01.jpg"],
                "diff_debug": "diff_debug.jpg",
                "local_diff": {"changed": True, "max_cell_score": 33.1},
                "smart_object_event": True,
            }
        ),
        encoding="utf-8",
    )

    r_st = client.get("/api/camera/status")
    assert r_st.status_code == 200
    assert r_st.json()["event_count"] == 1

    r_ev = client.get("/api/camera/events?date=2026-12-20")
    assert r_ev.status_code == 200
    body = r_ev.json()
    assert len(body["events"]) == 1
    assert body["events"][0]["diff_changed"] is True
    assert body["events"][0]["smart_object_event"] is True
    assert body["available_dates"] == ["2026-12-20"]

    # Jiný den vrátí prázdný seznam, ale nabídne dostupné datum
    r_other = client.get("/api/camera/events?date=2026-12-19")
    assert r_other.status_code == 200
    assert r_other.json()["events"] == []
    assert r_other.json()["available_dates"] == ["2026-12-20"]

    # Platné médium
    r_mp4 = client.get("/api/camera/media/evt_2026-12-20_10-15-00/clip.mp4")
    assert r_mp4.status_code == 200
    assert r_mp4.headers["content-type"].startswith("video/mp4")

    # Zakázané názvy souborů / path traversal
    assert client.get("/api/camera/media/evt_2026-12-20_10-15-00/meta.json").status_code == 404
    assert client.get("/api/camera/media/bad_id/clip.mp4").status_code == 404


def test_cleanup_old_recordings(tmp_path: Path) -> None:
    old_dir = tmp_path / "evt_2026-01-01_10-00-00"
    new_dir = tmp_path / "evt_2026-12-20_10-00-00"
    old_dir.mkdir()
    new_dir.mkdir()
    (old_dir / "clip.mp4").write_bytes(b"old")
    (new_dir / "clip.mp4").write_bytes(b"new")
    old_ts = time.time() - 20 * 86400
    os.utime(old_dir, (old_ts, old_ts))

    removed = cleanup_old_recordings(tmp_path, max_days=14, max_gb=20.0)
    assert removed == 1
    assert not old_dir.exists()
    assert new_dir.exists()
