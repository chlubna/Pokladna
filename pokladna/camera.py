"""Modul pro integraci IP kamery TP-Link VIGI (ONVIF detekce osob + RTSP pre-roll + lokální diff)."""

from __future__ import annotations

import base64
import datetime
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from .config import CAMERA_DIR, LOCAL_TZ
from .db import Database

logger = logging.getLogger("pokladna.camera")

SEGMENT_TIME_S = 2
RING_WRAP_COUNT = 45  # 45 × 2s = 90s kruhový buffer v RAM
DEFAULT_PRE_ROLL_S = 5.0
DEFAULT_POST_ROLL_S = 8.0
DEFAULT_MAX_CLIP_S = 60.0
DEFAULT_RETENTION_DAYS = 14
DEFAULT_MAX_GB = 20.0

GRID_W = 180
GRID_H = 320
CELL = 10
DEFAULT_ROI = (0.0, 0.08, 1.0, 0.92)

_EVENT_ID_RE = re.compile(r"^evt_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$")
_ALLOWED_MEDIA_FILES = {
    "clip.mp4",
    "diff_debug.jpg",
    "frame_01.jpg",
    "frame_02.jpg",
    "frame_03.jpg",
    "frame_04.jpg",
}


def find_ffmpeg() -> str | None:
    candidates = [
        shutil.which("ffmpeg"),
        "/usr/bin/ffmpeg",
        r"C:\Program Files\MiniTool Video Converter\FFmpeg\ffmpeg.exe",
    ]
    for cand in candidates:
        if cand and Path(cand).exists():
            return str(cand)
    return None


def build_rtsp_url(host: str, user: str, password: str, rtsp_port: int = 554, stream: str = "stream1") -> str:
    u = quote(user, safe="")
    p = quote(password, safe="")
    return f"rtsp://{u}:{p}@{host}:{rtsp_port}/{stream}"


def wsse_header(user: str, password: str) -> str:
    nonce_bytes = secrets.token_bytes(16)
    nonce_b64 = base64.b64encode(nonce_bytes).decode("ascii")
    created = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest_raw = hashlib.sha1(nonce_bytes + created.encode("utf-8") + password.encode("utf-8")).digest()
    digest_b64 = base64.b64encode(digest_raw).decode("ascii")
    return f"""
    <s:Header>
      <Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">
        <UsernameToken>
          <Username>{user}</Username>
          <Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest_b64}</Password>
          <Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{nonce_b64}</Nonce>
          <Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">{created}</Created>
        </UsernameToken>
      </Security>
    </s:Header>"""


def soap_post(client: httpx.Client, url: str, body_xml: str, user: str, password: str) -> tuple[int, str]:
    envelope = f"""<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
            xmlns:tds="http://www.onvif.org/ver10/device/wsdl"
            xmlns:tev="http://www.onvif.org/ver10/events/wsdl"
            xmlns:wsa="http://www.w3.org/2005/08/addressing">
  {wsse_header(user, password)}
  <s:Body>
    {body_xml}
  </s:Body>
</s:Envelope>"""
    r = client.post(
        url,
        content=envelope.encode("utf-8"),
        headers={"Content-Type": "application/soap+xml; charset=utf-8"},
    )
    return r.status_code, r.text


def find_xml_texts(xml_str: str, tag_suffix: str) -> list[str]:
    root = ET.fromstring(xml_str)
    return [el.text.strip() for el in root.iter() if el.tag.endswith(tag_suffix) and el.text]


def parse_onvif_notifications(xml_str: str) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_str)
    events: list[dict[str, Any]] = []
    for msg in root.iter():
        if msg.tag.endswith("NotificationMessage"):
            topic = ""
            utc_time = ""
            items: dict[str, str] = {}
            for el in msg.iter():
                if el.tag.endswith("Topic") and el.text:
                    topic = el.text.strip()
                elif el.tag.endswith("Message") and "UtcTime" in el.attrib:
                    utc_time = el.attrib.get("UtcTime", "")
                elif el.tag.endswith("SimpleItem"):
                    name = el.attrib.get("Name", "")
                    val = el.attrib.get("Value", "")
                    if name:
                        items[name] = val
            events.append({"topic": topic, "utc": utc_time, "items": items})
    return events


def is_person_event(ev: dict[str, Any]) -> bool | None:
    """Vrací True při detekci osoby/překročení zóny, False při konci, None pro ostatní události."""
    topic = ev.get("topic", "")
    items = ev.get("items", {})
    if "PeopleDetector/People" in topic:
        val = items.get("IsPeople", "").lower()
        return True if val in ("true", "1") else (False if val in ("false", "0") else None)
    if "LineCrossDetector/LineCross" in topic:
        val = items.get("IsLineCross", "").lower()
        return True if val in ("true", "1") else (False if val in ("false", "0") else None)
    if "FieldDetector/ObjectsInside" in topic or "Intrusion" in topic:
        val = items.get("IsInside", items.get("State", "")).lower()
        return True if val in ("true", "1") else (False if val in ("false", "0") else None)
    return None


def _load_rgb_grid(ffmpeg: str, img_path: Path, w: int = GRID_W, h: int = GRID_H) -> bytes:
    cmd = [
        ffmpeg,
        "-v", "error",
        "-i", str(img_path),
        "-vf", f"scale={w}:{h}",
        "-f", "rawvideo",
        "-pix_fmt", "rgb24",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=15)
    if proc.returncode != 0 or len(proc.stdout) != w * h * 3:
        raise RuntimeError(f"Nepodařilo se načíst {img_path} ({len(proc.stdout)} B)")
    return proc.stdout


def compare_frames(
    ffmpeg: str,
    before_path: Path,
    after_path: Path,
    roi: tuple[float, float, float, float] = DEFAULT_ROI,
    cell_threshold: float = 24.0,
    min_cluster_cells: int = 2,
    debug_out: Path | None = None,
) -> dict[str, Any]:
    """Lokální 0-Kč diff filtr PŘED vs. PO (kompenzace expozice + hledání souvislého shluku)."""
    buf1 = _load_rgb_grid(ffmpeg, before_path)
    buf2 = _load_rgb_grid(ffmpeg, after_path)

    x0 = int(roi[0] * GRID_W)
    y0 = int(roi[1] * GRID_H)
    x1 = int(roi[2] * GRID_W)
    y1 = int(roi[3] * GRID_H)

    sum1 = sum2 = count = 0
    for y in range(y0, y1):
        row_off = y * GRID_W * 3
        for x in range(x0, x1):
            i = row_off + x * 3
            sum1 += buf1[i] + buf1[i + 1] + buf1[i + 2]
            sum2 += buf2[i] + buf2[i + 1] + buf2[i + 2]
            count += 3
    mean1 = sum1 / max(1, count)
    mean2 = sum2 / max(1, count)
    gain = max(0.7, min(1.4, (mean1 / mean2) if mean2 > 5 else 1.0))

    cols = GRID_W // CELL
    rows = GRID_H // CELL
    cell_scores = [[0.0] * cols for _ in range(rows)]
    active_cells: set[tuple[int, int]] = set()

    for r in range(rows):
        cy0, cy1 = r * CELL, (r + 1) * CELL
        if cy1 <= y0 or cy0 >= y1:
            continue
        for c in range(cols):
            cx0, cx1 = c * CELL, (c + 1) * CELL
            if cx1 <= x0 or cx0 >= x1:
                continue
            acc = 0.0
            n = 0
            for y in range(max(cy0, y0), min(cy1, y1)):
                row_off = y * GRID_W * 3
                for x in range(max(cx0, x0), min(cx1, x1)):
                    i = row_off + x * 3
                    dr = abs(buf1[i] - buf2[i] * gain)
                    dg = abs(buf1[i + 1] - buf2[i + 1] * gain)
                    db = abs(buf1[i + 2] - buf2[i + 2] * gain)
                    acc += (dr + dg + db) / 3.0
                    n += 1
            score = acc / max(1, n)
            cell_scores[r][c] = score
            if score >= cell_threshold:
                active_cells.add((r, c))

    visited: set[tuple[int, int]] = set()
    best_cluster: list[tuple[int, int]] = []
    for cell in active_cells:
        if cell in visited:
            continue
        q = deque([cell])
        visited.add(cell)
        cluster: list[tuple[int, int]] = []
        while q:
            cr, cc = q.popleft()
            cluster.append((cr, cc))
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    nb = (cr + dr, cc + dc)
                    if nb in active_cells and nb not in visited:
                        visited.add(nb)
                        q.append(nb)
        if len(cluster) > len(best_cluster):
            best_cluster = cluster

    max_cell_score = max((max(row) for row in cell_scores), default=0.0)
    cluster_size = len(best_cluster)
    cluster_avg = (
        sum(cell_scores[r][c] for r, c in best_cluster) / cluster_size
        if cluster_size
        else 0.0
    )

    changed = cluster_size >= min_cluster_cells
    bbox_rel = None
    if best_cluster:
        min_r = min(r for r, _ in best_cluster)
        max_r = max(r for r, _ in best_cluster) + 1
        min_c = min(c for _, c in best_cluster)
        max_c = max(c for _, c in best_cluster) + 1
        bbox_rel = {
            "x": round(min_c / cols, 3),
            "y": round(min_r / rows, 3),
            "w": round((max_c - min_c) / cols, 3),
            "h": round((max_r - min_r) / rows, 3),
        }

    if debug_out and bbox_rel:
        debug_out.parent.mkdir(parents=True, exist_ok=True)
        bx = f"iw*{bbox_rel['x']}"
        by = f"ih*{bbox_rel['y']}"
        bw = f"iw*{bbox_rel['w']}"
        bh = f"ih*{bbox_rel['h']}"
        filter_complex = (
            f"[0:v]scale=720:-1,drawbox=x={bx}:y={by}:w={bw}:h={bh}:color=yellow@0.9:t=6[left];"
            f"[1:v]scale=720:-1,drawbox=x={bx}:y={by}:w={bw}:h={bh}:color=red@0.9:t=6[right];"
            f"[left][right]hstack=inputs=2"
        )
        subprocess.run(
            [
                ffmpeg, "-y", "-v", "error",
                "-i", str(before_path),
                "-i", str(after_path),
                "-filter_complex", filter_complex,
                "-q:v", "3",
                str(debug_out),
            ],
            check=False,
            timeout=15,
        )

    return {
        "changed": changed,
        "trigger_vlm": changed,
        "exposure_gain": round(gain, 3),
        "max_cell_score": round(max_cell_score, 1),
        "active_cells": len(active_cells),
        "largest_cluster_cells": cluster_size,
        "largest_cluster_avg_diff": round(cluster_avg, 1),
        "bbox_rel": bbox_rel,
    }


def probe_duration(ffmpeg: str, media_path: Path) -> float:
    probe = subprocess.run([ffmpeg, "-i", str(media_path)], capture_output=True, text=True, timeout=15)
    for line in probe.stderr.splitlines():
        if "Duration:" in line:
            try:
                dur_str = line.split("Duration:")[1].split(",")[0].strip()
                h, m, s = dur_str.split(":")
                return int(h) * 3600 + int(m) * 60 + float(s)
            except Exception:
                pass
    return 10.0


def extract_key_frames(ffmpeg: str, mp4_path: Path, event_dir: Path, pre_roll_s: float) -> list[str]:
    duration = probe_duration(ffmpeg, mp4_path)
    if duration <= 2.5:
        timestamps = [0.2]
    else:
        t1 = 0.5
        t2 = min(duration - 0.5, max(1.5, pre_roll_s + 0.5))
        t4 = max(t2 + 0.5, duration - 1.0)
        t3 = (t2 + t4) / 2.0
        timestamps = sorted(set(round(min(max(0.2, t), max(0.2, duration - 0.3)), 2) for t in (t1, t2, t3, t4)))

    saved: list[str] = []
    for idx, ts in enumerate(timestamps, start=1):
        jpg_path = event_dir / f"frame_{idx:02d}.jpg"
        r = subprocess.run(
            [
                ffmpeg, "-y", "-v", "error",
                "-ss", str(ts),
                "-i", str(mp4_path),
                "-frames:v", "1",
                "-q:v", "3",
                str(jpg_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if r.returncode == 0 and jpg_path.exists() and jpg_path.stat().st_size > 0:
            saved.append(jpg_path.name)
    return saved


def cleanup_old_recordings(root: Path, max_days: int = DEFAULT_RETENTION_DAYS, max_gb: float = DEFAULT_MAX_GB) -> int:
    if not root.exists():
        return 0
    removed = 0
    cutoff = time.time() - max(1, max_days) * 86400
    event_dirs = sorted(
        [p for p in root.iterdir() if p.is_dir() and _EVENT_ID_RE.match(p.name)],
        key=lambda p: p.stat().st_mtime,
    )
    kept: list[Path] = []
    for d in event_dirs:
        if d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
        else:
            kept.append(d)

    max_bytes = int(max(1.0, max_gb) * 1024 * 1024 * 1024)

    def _dir_size(p: Path) -> int:
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())

    total_bytes = sum(_dir_size(d) for d in kept)
    while kept and total_bytes > max_bytes:
        oldest = kept.pop(0)
        total_bytes -= _dir_size(oldest)
        shutil.rmtree(oldest, ignore_errors=True)
        removed += 1
    return removed


class _RingBuffer:
    def __init__(self, ffmpeg: str, rtsp_url: str, ring_dir: Path) -> None:
        self.ffmpeg = ffmpeg
        self.rtsp_url = rtsp_url
        self.ring_dir = ring_dir
        self.proc: subprocess.Popen | None = None
        self._log_file = None

    def start(self) -> None:
        if self.ring_dir.exists():
            for f in self.ring_dir.glob("seg_*.ts"):
                f.unlink(missing_ok=True)
        self.ring_dir.mkdir(parents=True, exist_ok=True)
        self._log_file = (self.ring_dir / "ring_ffmpeg.log").open("w", encoding="utf-8")
        pattern = str(self.ring_dir / "seg_%03d.ts")
        cmd = [
            self.ffmpeg,
            "-y",
            "-rtsp_transport", "tcp",
            "-i", self.rtsp_url,
            "-c:v", "copy",
            "-an",
            "-f", "segment",
            "-segment_time", str(SEGMENT_TIME_S),
            "-segment_format", "mpegts",
            "-segment_wrap", str(RING_WRAP_COUNT),
            "-reset_timestamps", "1",
            pattern,
        ]
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=self._log_file,
        )

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def ensure_running(self) -> None:
        if not self.is_running():
            self.stop()
            self.start()

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.write(b"q\n")
                    self.proc.stdin.flush()
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except Exception:
                    self.proc.kill()
        self.proc = None
        if self._log_file:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None

    def export_clip(self, start_wall: float, end_wall: float, out_mp4: Path) -> bool:
        segs: list[tuple[float, Path]] = []
        now = time.time()
        for f in self.ring_dir.glob("seg_*.ts"):
            try:
                st = f.stat()
            except FileNotFoundError:
                continue
            if st.st_size < 1024:
                continue
            if (now - st.st_mtime) < 0.3:
                continue
            if (start_wall - SEGMENT_TIME_S) <= st.st_mtime <= (end_wall + SEGMENT_TIME_S):
                segs.append((st.st_mtime, f))

        segs.sort(key=lambda x: x[0])
        if not segs:
            return False

        concat_list = out_mp4.parent / "concat_list.txt"
        lines = [f"file '{p.as_posix()}'" for _, p in segs]
        concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")

        cmd = [
            self.ffmpeg,
            "-y",
            "-v", "error",
            "-f", "concat",
            "-safe", "0",
            "-i", str(concat_list),
            "-c", "copy",
            "-movflags", "+faststart",
            str(out_mp4),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        concat_list.unlink(missing_ok=True)
        return res.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 1024


class _PendingEvent:
    def __init__(self, trigger_topic: str, pre_roll_s: float) -> None:
        self.trigger_topic = trigger_topic
        self.seen_topics: set[str] = {trigger_topic}
        self.smart_object_event = False
        self.pre_roll_s = pre_roll_s
        self.detected_at = datetime.datetime.now(LOCAL_TZ)
        self.detected_wall = time.time()
        self.start_mono = time.monotonic()
        self.last_person_mono = self.start_mono
        self.person_present = True
        self.event_id = self.detected_at.strftime("evt_%Y-%m-%d_%H-%M-%S")


def _default_ring_dir(recordings_dir: Path) -> Path:
    shm = Path("/dev/shm")
    if os.name != "nt" and shm.exists() and os.access(shm, os.W_OK):
        return shm / "pokladna-camera-ring"
    return recordings_dir / "_ring"


class CameraService:
    """Spravuje napojení na kameru VIGI, nahrávání událostí, rotaci disku a živé snímky."""

    def __init__(
        self,
        db: Database,
        recordings_dir: Path | None = None,
        ring_dir: Path | None = None,
    ) -> None:
        self.db = db
        self.recordings_dir = Path(recordings_dir) if recordings_dir is not None else CAMERA_DIR
        self.ring_dir = Path(ring_dir) if ring_dir is not None else _default_ring_dir(self.recordings_dir)
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._snap_lock = threading.Lock()
        self._last_snap_bytes: bytes | None = None
        self._last_snap_mono = 0.0
        self._runtime: dict[str, Any] = {
            "running": False,
            "connected": False,
            "recording": False,
            "last_event_id": "",
            "last_event_at": "",
            "last_error": "",
        }

    def _get_cfg(self) -> dict[str, Any]:
        s = self.db.get_all_settings()
        return {
            "enabled": s.get("camera_enabled", "0") == "1",
            "host": str(s.get("camera_host", "") or "").strip(),
            "onvif_port": int(s.get("camera_onvif_port", "2020") or 2020),
            "rtsp_port": int(s.get("camera_rtsp_port", "554") or 554),
            "user": str(s.get("camera_user", "admin") or "admin").strip(),
            "password": str(s.get("camera_password", "") or "").strip(),
            "pre_roll_s": float(s.get("camera_pre_roll_s", str(int(DEFAULT_PRE_ROLL_S))) or DEFAULT_PRE_ROLL_S),
            "post_roll_s": float(s.get("camera_post_roll_s", str(int(DEFAULT_POST_ROLL_S))) or DEFAULT_POST_ROLL_S),
            "retention_days": int(s.get("camera_retention_days", str(DEFAULT_RETENTION_DAYS)) or DEFAULT_RETENTION_DAYS),
            "max_gb": float(s.get("camera_max_gb", str(int(DEFAULT_MAX_GB))) or DEFAULT_MAX_GB),
        }

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._worker_loop, name="camera-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._thread is not None:
            self._thread.join(timeout=4.0)
            self._thread = None

    def notify_config_changed(self) -> None:
        self._wake_event.set()

    def _set_runtime(self, **kwargs: Any) -> None:
        with self._state_lock:
            self._runtime.update(kwargs)

    def _finalize_event(self, ring: _RingBuffer, ffmpeg: str, evt: _PendingEvent, cfg: dict[str, Any]) -> None:
        end_wall = time.time()
        ended_at = datetime.datetime.now(LOCAL_TZ)
        event_dir = self.recordings_dir / evt.event_id
        event_dir.mkdir(parents=True, exist_ok=True)
        mp4_path = event_dir / "clip.mp4"

        time.sleep(0.6)
        ok = ring.export_clip(evt.detected_wall - evt.pre_roll_s, end_wall, mp4_path)

        frames: list[str] = []
        size_bytes = 0
        clip_dur = 0.0
        diff_res: dict[str, Any] | None = None
        if ok:
            size_bytes = mp4_path.stat().st_size
            clip_dur = round(probe_duration(ffmpeg, mp4_path), 1)
            frames = extract_key_frames(ffmpeg, mp4_path, event_dir, evt.pre_roll_s)
            if len(frames) >= 2:
                try:
                    diff_res = compare_frames(
                        ffmpeg,
                        event_dir / frames[0],
                        event_dir / frames[-1],
                        debug_out=event_dir / "diff_debug.jpg",
                    )
                except Exception as exc:
                    logger.warning("Lokální diff selhal pro %s: %s", evt.event_id, exc)

        meta = {
            "event_id": evt.event_id,
            "date": evt.detected_at.strftime("%Y-%m-%d"),
            "detected_at": evt.detected_at.isoformat(timespec="seconds"),
            "ended_at": ended_at.isoformat(timespec="seconds"),
            "pre_roll_s": evt.pre_roll_s,
            "clip_duration_s": clip_dur,
            "trigger_topic": evt.trigger_topic,
            "seen_topics": sorted(evt.seen_topics),
            "smart_object_event": evt.smart_object_event,
            "clip_file": mp4_path.name if ok else None,
            "clip_size_mb": round(size_bytes / (1024 * 1024), 2),
            "frames": frames,
            "local_diff": diff_res,
            "diff_debug": "diff_debug.jpg" if (diff_res and diff_res.get("bbox_rel")) else None,
        }
        (event_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        self._set_runtime(
            recording=False,
            last_event_id=evt.event_id,
            last_event_at=ended_at.isoformat(timespec="seconds"),
        )
        logger.info(
            "Kamera uložila %s (%.1fs, %.2f MB, diff_changed=%s)",
            evt.event_id,
            clip_dur,
            meta["clip_size_mb"],
            bool(diff_res and diff_res.get("changed")),
        )
        cleanup_old_recordings(self.recordings_dir, cfg["retention_days"], cfg["max_gb"])

    def _worker_loop(self) -> None:
        ring: _RingBuffer | None = None
        ring_sig: tuple[str, int, str, str] | None = None
        client = httpx.Client(timeout=15.0)
        active: _PendingEvent | None = None
        sub_url: str | None = None
        sub_created_mono = 0.0

        try:
            while not self._stop_event.is_set():
                cfg = self._get_cfg()
                ffmpeg = find_ffmpeg()

                if not cfg["enabled"] or not cfg["host"] or not cfg["password"] or not ffmpeg:
                    if active is not None and ring is not None and ffmpeg:
                        self._finalize_event(ring, ffmpeg, active, cfg)
                        active = None
                    if ring is not None:
                        ring.stop()
                        ring = None
                        ring_sig = None
                    sub_url = None
                    err = ""
                    if cfg["enabled"] and not ffmpeg:
                        err = "Chybí program ffmpeg na serveru."
                    elif cfg["enabled"] and (not cfg["host"] or not cfg["password"]):
                        err = "Vyplňte IP adresu a heslo kamery v Nastavení."
                    self._set_runtime(running=False, connected=False, recording=False, last_error=err)
                    self._wake_event.wait(timeout=5.0)
                    self._wake_event.clear()
                    continue

                self.recordings_dir.mkdir(parents=True, exist_ok=True)
                wanted_sig = (cfg["host"], cfg["rtsp_port"], cfg["user"], cfg["password"])
                if ring is None or ring_sig != wanted_sig:
                    if ring is not None:
                        ring.stop()
                    rtsp_url = build_rtsp_url(cfg["host"], cfg["user"], cfg["password"], cfg["rtsp_port"], "stream1")
                    ring = _RingBuffer(ffmpeg, rtsp_url, self.ring_dir)
                    ring_sig = wanted_sig
                    sub_url = None

                ring.ensure_running()
                self._set_runtime(running=True)

                service_url = f"http://{cfg['host']}:{cfg['onvif_port']}/onvif/service"
                now_mono = time.monotonic()

                if not sub_url or (now_mono - sub_created_mono) > 45.0:
                    try:
                        c_sub, x_sub = soap_post(
                            client,
                            service_url,
                            "<tev:CreatePullPointSubscription><tev:InitialTerminationTime>PT60S</tev:InitialTerminationTime></tev:CreatePullPointSubscription>",
                            cfg["user"],
                            cfg["password"],
                        )
                        if c_sub == 200:
                            addrs = find_xml_texts(x_sub, "Address")
                            if addrs:
                                sub_url = addrs[0]
                                sub_created_mono = now_mono
                                self._set_runtime(connected=True, last_error="")
                        else:
                            self._set_runtime(connected=False, last_error=f"ONVIF subscribe HTTP {c_sub}")
                            self._wake_event.wait(timeout=5.0)
                            self._wake_event.clear()
                            continue
                    except Exception as exc:
                        self._set_runtime(connected=False, last_error=f"ONVIF chyba: {str(exc)[:160]}")
                        self._wake_event.wait(timeout=5.0)
                        self._wake_event.clear()
                        continue

                if not sub_url:
                    self._wake_event.wait(timeout=3.0)
                    self._wake_event.clear()
                    continue

                try:
                    c_pull, x_pull = soap_post(
                        client,
                        sub_url,
                        "<tev:PullMessages><tev:Timeout>PT2S</tev:Timeout><tev:MessageLimit>50</tev:MessageLimit></tev:PullMessages>",
                        cfg["user"],
                        cfg["password"],
                    )
                except Exception as exc:
                    self._set_runtime(connected=False, last_error=f"ONVIF pull: {str(exc)[:160]}")
                    sub_url = None
                    self._wake_event.wait(timeout=3.0)
                    self._wake_event.clear()
                    continue

                if c_pull != 200:
                    sub_url = None
                    continue

                now_mono = time.monotonic()
                for ev in parse_onvif_notifications(x_pull):
                    if active is not None:
                        active.seen_topics.add(ev["topic"])
                        if "TPSmartEvent" in ev["topic"] and ev["items"].get("IsUnattendedBaggage", "").lower() == "true":
                            active.smart_object_event = True
                    state = is_person_event(ev)
                    if state is True:
                        if active is None:
                            active = _PendingEvent(ev["topic"], cfg["pre_roll_s"])
                            self._set_runtime(recording=True)
                        else:
                            active.person_present = True
                            active.last_person_mono = now_mono
                    elif state is False and active is not None:
                        active.person_present = False
                        active.last_person_mono = now_mono

                if active is not None:
                    elapsed = now_mono - active.start_mono
                    since_last = now_mono - active.last_person_mono
                    if (not active.person_present and since_last >= cfg["post_roll_s"]) or elapsed >= DEFAULT_MAX_CLIP_S:
                        self._finalize_event(ring, ffmpeg, active, cfg)
                        active = None
        finally:
            if active is not None and ring is not None:
                ffmpeg_bin = find_ffmpeg()
                if ffmpeg_bin:
                    try:
                        self._finalize_event(ring, ffmpeg_bin, active, self._get_cfg())
                    except Exception:
                        pass
            if ring is not None:
                ring.stop()
            client.close()
            self._set_runtime(running=False, connected=False, recording=False)

    def get_status(self) -> dict[str, Any]:
        cfg = self._get_cfg()
        with self._state_lock:
            rt = dict(self._runtime)
        event_count = 0
        total_bytes = 0
        if self.recordings_dir.exists():
            for d in self.recordings_dir.iterdir():
                if d.is_dir() and _EVENT_ID_RE.match(d.name):
                    event_count += 1
                    for f in d.rglob("*"):
                        if f.is_file():
                            try:
                                total_bytes += f.stat().st_size
                            except OSError:
                                pass
        return {
            "enabled": cfg["enabled"],
            "host": cfg["host"],
            "ffmpeg_available": find_ffmpeg() is not None,
            "running": rt["running"],
            "connected": rt["connected"],
            "recording": rt["recording"],
            "last_event_id": rt["last_event_id"],
            "last_event_at": rt["last_event_at"],
            "last_error": rt["last_error"],
            "event_count": event_count,
            "total_size_mb": round(total_bytes / (1024 * 1024), 1),
            "retention_days": cfg["retention_days"],
            "max_gb": cfg["max_gb"],
        }

    def list_events(self, date_str: str | None = None, limit: int = 100) -> dict[str, Any]:
        events: list[dict[str, Any]] = []
        dates_set: set[str] = set()
        if self.recordings_dir.exists():
            dirs = sorted(
                [p for p in self.recordings_dir.iterdir() if p.is_dir() and _EVENT_ID_RE.match(p.name)],
                key=lambda p: p.name,
                reverse=True,
            )
            for d in dirs:
                evt_date = d.name[4:14]
                dates_set.add(evt_date)
                if date_str and evt_date != date_str:
                    continue
                if len(events) >= limit:
                    continue
                meta_path = d / "meta.json"
                if not meta_path.exists():
                    continue
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                frames = meta.get("frames") or []
                thumb = frames[2] if len(frames) >= 3 else (frames[0] if frames else None)
                local_diff = meta.get("local_diff") or {}
                events.append(
                    {
                        "event_id": meta.get("event_id", d.name),
                        "date": meta.get("date", evt_date),
                        "detected_at": meta.get("detected_at", ""),
                        "ended_at": meta.get("ended_at", ""),
                        "clip_duration_s": meta.get("clip_duration_s", 0.0),
                        "clip_size_mb": meta.get("clip_size_mb", 0.0),
                        "clip_file": meta.get("clip_file"),
                        "frames": frames,
                        "thumb": thumb,
                        "diff_debug": meta.get("diff_debug"),
                        "diff_changed": bool(local_diff.get("changed")),
                        "diff_score": local_diff.get("max_cell_score"),
                        "smart_object_event": bool(meta.get("smart_object_event")),
                        "trigger_topic": meta.get("trigger_topic", ""),
                    }
                )
        return {
            "events": events,
            "available_dates": sorted(dates_set, reverse=True),
        }

    def get_media_path(self, event_id: str, filename: str) -> Path | None:
        if not _EVENT_ID_RE.match(event_id):
            return None
        if filename not in _ALLOWED_MEDIA_FILES:
            return None
        path = (self.recordings_dir / event_id / filename).resolve()
        try:
            path.relative_to(self.recordings_dir.resolve())
        except ValueError:
            return None
        if not path.is_file():
            return None
        return path

    def grab_live_snapshot(self) -> bytes:
        cfg = self._get_cfg()
        if not cfg["host"] or not cfg["password"]:
            raise ValueError("Kamera nemá vyplněnou IP adresu nebo heslo v Nastavení.")
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise ValueError("Na serveru není nainstalovaný ffmpeg.")

        with self._snap_lock:
            now_m = time.monotonic()
            if self._last_snap_bytes and (now_m - self._last_snap_mono) < 2.5:
                return self._last_snap_bytes
            rtsp_url = build_rtsp_url(cfg["host"], cfg["user"], cfg["password"], cfg["rtsp_port"], "stream1")
            cmd = [
                ffmpeg,
                "-v", "error",
                "-rtsp_transport", "tcp",
                "-i", rtsp_url,
                "-frames:v", "1",
                "-vf", "scale=720:-1",
                "-f", "image2pipe",
                "-vcodec", "mjpeg",
                "-q:v", "3",
                "-",
            ]
            proc = subprocess.run(cmd, capture_output=True, timeout=12)
            if proc.returncode != 0 or len(proc.stdout) < 500:
                err = proc.stderr.decode("utf-8", errors="ignore")[-200:]
                raise RuntimeError(f"Nepodařilo se načíst živý snímek z kamery: {err}")
            self._last_snap_bytes = proc.stdout
            self._last_snap_mono = time.monotonic()
            return proc.stdout

    def iter_mjpeg_stream(self, mode: str = "split", fps: int = 5, width: int = 540):
        """
        Generátor MJPEG multipart streamu pro živý náhled v prohlížeči:
          - mode='split': 1× RTSP stream1 (4MP), rozdělený na horní 2/3 vlevo a spodní 2/3 vpravo (s překryvem).
          - mode='full':  1× RTSP stream2, celý svislý záběr.
        """
        cfg = self._get_cfg()
        if not cfg["host"] or not cfg["password"]:
            raise ValueError("Kamera nemá vyplněnou IP adresu nebo heslo v Nastavení.")
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise ValueError("Na serveru není nainstalovaný ffmpeg.")

        if mode == "split":
            rtsp_url = build_rtsp_url(cfg["host"], cfg["user"], cfg["password"], cfg["rtsp_port"], "stream1")
            half_w = 460
            filter_complex = (
                f"[0:v]fps={fps},split=2[a][b];"
                f"[a]crop=iw:floor(ih*2/3):0:0,scale={half_w}:-2,pad=iw+6:ih:0:0:#0f172a[top];"
                f"[b]crop=iw:floor(ih*2/3):0:floor(ih/3),scale={half_w}:-2[bot];"
                f"[top][bot]hstack=inputs=2"
            )
            cmd = [
                ffmpeg,
                "-v", "error",
                "-rtsp_transport", "tcp",
                "-i", rtsp_url,
                "-filter_complex", filter_complex,
                "-f", "mjpeg",
                "-q:v", "5",
                "-",
            ]
        else:
            rtsp_url = build_rtsp_url(cfg["host"], cfg["user"], cfg["password"], cfg["rtsp_port"], "stream2")
            cmd = [
                ffmpeg,
                "-v", "error",
                "-rtsp_transport", "tcp",
                "-i", rtsp_url,
                "-vf", f"fps={max(fps, 6)},scale={width}:-1",
                "-f", "mjpeg",
                "-q:v", "5",
                "-",
            ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        buf = bytearray()
        try:
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                buf.extend(chunk)
                while True:
                    start = buf.find(b"\xff\xd8")
                    if start == -1:
                        if len(buf) > 65536:
                            buf.clear()
                        break
                    end = buf.find(b"\xff\xd9", start + 2)
                    if end == -1:
                        if start > 0:
                            del buf[:start]
                        break
                    frame = bytes(buf[start : end + 2])
                    del buf[: end + 2]
                    yield (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii")
                        + frame
                        + b"\r\n"
                    )
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()

    def test_connection(self) -> dict[str, Any]:
        cfg = self._get_cfg()
        if not cfg["host"] or not cfg["password"]:
            raise ValueError("Vyplňte nejprve IP adresu a heslo kamery a uložte nastavení.")
        url = f"http://{cfg['host']}:{cfg['onvif_port']}/onvif/device_service"
        with httpx.Client(timeout=8.0) as client:
            code, xml = soap_post(client, url, "<tds:GetDeviceInformation/>", cfg["user"], cfg["password"])
        if code != 200:
            raise RuntimeError(f"Kamera vrátila HTTP {code} (zkontrolujte IP, port 2020 a heslo).")
        info: dict[str, Any] = {"ok": True, "host": cfg["host"], "ffmpeg_available": find_ffmpeg() is not None}
        for field in ("Manufacturer", "Model", "FirmwareVersion", "SerialNumber"):
            vals = find_xml_texts(xml, field)
            if vals:
                info[field.lower()] = vals[0]
        return info
