"""Poster-frame extraction + the GET /projects/{id}/thumbnail route.

Synthetic videos are made with ffmpeg's lavfi color source so the tests
need no sample footage; they skip when ffmpeg is not installed.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sidecar.app.services import projects as P
from sidecar.app.services.thumbnails import POSTER_WIDTH, ensure_poster, generate_poster, poster_path

pytestmark = pytest.mark.integration


def _synthetic_mp4(path: Path, seconds: float, size: str = "320x180") -> Path:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not on PATH")
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"color=c=0x2266aa:s={size}:d={seconds}:r=25",
         "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)],
        check=True, capture_output=True, timeout=30,
    )
    return path


def _jpeg_size(path: Path) -> tuple[int, int]:
    from PIL import Image
    with Image.open(path) as im:
        assert im.format == "JPEG"
        return im.size


class TestGeneratePoster:
    def test_extracts_a_scaled_jpeg(self, tmp_path: Path) -> None:
        video = _synthetic_mp4(tmp_path / "clip.mp4", seconds=3)
        out = tmp_path / "thumbs" / "poster.jpg"
        assert generate_poster(video, out) is True
        w, h = _jpeg_size(out)
        assert w == POSTER_WIDTH
        assert h == 270          # 320x180 scaled to 480 wide keeps 16:9

    def test_clip_shorter_than_seek_falls_back_to_first_frame(self, tmp_path: Path) -> None:
        video = _synthetic_mp4(tmp_path / "short.mp4", seconds=0.4)
        out = tmp_path / "poster.jpg"
        assert generate_poster(video, out) is True
        assert out.stat().st_size > 0

    def test_non_video_input_returns_false_and_leaves_no_file(self, tmp_path: Path) -> None:
        if shutil.which("ffmpeg") is None:
            pytest.skip("ffmpeg not on PATH")
        bogus = tmp_path / "notes.mp4"
        bogus.write_text("this is not a video")
        out = tmp_path / "poster.jpg"
        assert generate_poster(bogus, out) is False
        assert not out.exists()

    def test_ensure_poster_is_cached_after_first_call(self, tmp_path: Path) -> None:
        video = _synthetic_mp4(tmp_path / "clip.mp4", seconds=2)
        proj = tmp_path / "clip-abc.ccproj"
        (proj / "thumbnails").mkdir(parents=True)
        first = ensure_poster(proj, video)
        assert first == poster_path(proj) and first.is_file()
        mtime = first.stat().st_mtime_ns
        video.unlink()                       # even with the source gone…
        assert ensure_poster(proj, video) == first   # …the cached poster is served
        assert first.stat().st_mtime_ns == mtime

    def test_ensure_poster_missing_video_returns_none(self, tmp_path: Path) -> None:
        proj = tmp_path / "gone.ccproj"
        proj.mkdir()
        assert ensure_poster(proj, tmp_path / "missing.mp4") is None


class TestThumbnailRoute:
    def test_unknown_project_is_404(self, client: TestClient) -> None:
        r = client.get("/projects/ffffffffffff/thumbnail")
        assert r.status_code == 404

    def test_serves_jpeg_and_does_not_reorder_recent(self, client: TestClient, tmp_home: Path) -> None:
        # Two projects: B opened most recently. Fetching A's thumbnail must
        # not bump A above B — rendering the list is not "opening".
        va = _synthetic_mp4(tmp_home / "a.mp4", seconds=2)
        vb = _synthetic_mp4(tmp_home / "b.mp4", seconds=2)
        a = client.post("/projects", json={"video_path": str(va)}).json()["project_id"]
        b = client.post("/projects", json={"video_path": str(vb)}).json()["project_id"]
        assert [e["project_id"] for e in P.list_recent_projects()] == [b, a]

        r = client.get(f"/projects/{a}/thumbnail")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/jpeg"
        assert r.content[:3] == b"\xff\xd8\xff"          # JPEG SOI marker
        assert [e["project_id"] for e in P.list_recent_projects()] == [b, a]

        # Cached: second request serves the same bytes without re-extracting.
        poster = poster_path(P.load_project(a, touch=False).path)
        mtime = poster.stat().st_mtime_ns
        r2 = client.get(f"/projects/{a}/thumbnail")
        assert r2.status_code == 200 and r2.content == r.content
        assert poster.stat().st_mtime_ns == mtime

    def test_source_video_gone_is_404(self, client: TestClient, tmp_home: Path) -> None:
        v = _synthetic_mp4(tmp_home / "c.mp4", seconds=2)
        pid = client.post("/projects", json={"video_path": str(v)}).json()["project_id"]
        v.unlink()
        assert client.get(f"/projects/{pid}/thumbnail").status_code == 404
