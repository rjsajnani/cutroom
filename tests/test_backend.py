"""Offline backend checks; optional full Hyperframes render uses local packages."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


class BackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            raise unittest.SkipTest("ffmpeg and ffprobe are required for media integration checks")
        cls.temp = tempfile.TemporaryDirectory(prefix="cutroom-test-")
        cls.work = Path(cls.temp.name)
        cls.data = cls.work/"data"
        cls.video = cls.work/"generated.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "5",
            "-c:v", "libx264", "-preset", "fast", "-crf", "28", "-c:a", "aac", str(cls.video)
        ], check=True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = {**os.environ, "CUTROOM_DATA_DIR": str(cls.data)}
        cls.log = (cls.work/"server.log").open("w")
        cls.process = subprocess.Popen([sys.executable, str(ROOT/"server.py"), "--port", str(cls.port)],
                                       cwd=ROOT, env=env, stdout=cls.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                if cls.request("GET", "/api/health")[0] == 200:
                    break
            except OSError:
                time.sleep(.05)
        else:
            cls.process.terminate()
            raise RuntimeError("Test server failed to start")

    @classmethod
    def tearDownClass(cls):
        cls.process.terminate()
        cls.process.wait(timeout=10)
        cls.log.close()
        cls.temp.cleanup()

    @classmethod
    def request(cls, method, path, data=None, content_type="application/json"):
        payload = json.dumps(data).encode() if data is not None and content_type == "application/json" else data
        req = Request(cls.base+path, data=payload, method=method,
                      headers={"Content-Type": content_type} if data is not None else {})
        try:
            with urlopen(req, timeout=10) as response:
                body = response.read()
                return response.status, json.loads(body) if response.headers.get_content_type() == "application/json" else body
        except HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    @classmethod
    def wait_job(cls, job_id, timeout=60):
        until = time.monotonic()+timeout
        while time.monotonic() < until:
            _, job = cls.request("GET", f"/api/jobs/{job_id}")
            if job["status"] in {"complete", "error"}:
                return job
            time.sleep(.1)
        raise AssertionError("Background job did not complete within the test timeout")

    def test_00_empty_and_url_boundary(self):
        status, project = self.request("GET", "/api/project")
        self.assertEqual(status, 200)
        self.assertIsNone(project["source"])
        self.assertEqual(project["clips"], [])
        for url in ["http://127.0.0.1/private", "https://example.com/video.mp4", "https://youtube.com.evil.invalid/watch?v=x"]:
            status, _ = self.request("POST", "/api/import", {"url": url})
            self.assertEqual(status, 400)
        status, _ = self.request("POST", "/api/export", {"clipId": "../escape"})
        self.assertEqual(status, 400)

    def test_10_real_multipart_import_and_save(self):
        boundary = "CutroomTestBoundary"
        payload = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"generated.mp4\"\r\n"
                   "Content-Type: video/mp4\r\n\r\n").encode()+self.video.read_bytes()+f"\r\n--{boundary}--\r\n".encode()
        status, response = self.request("POST", "/api/import", payload, f"multipart/form-data; boundary={boundary}")
        self.assertEqual(status, 202)
        job = self.wait_job(response["jobId"])
        self.assertEqual(job["status"], "complete", job)
        project = job["project"]
        self.assertEqual((project["source"]["width"], project["source"]["height"]), (640, 360))
        self.assertEqual(project["source"]["words"], [])
        self.assertEqual(len(project["clips"]), 3)
        for clip in project["clips"]:
            self.assertFalse(clip["captions"])
            self.assertEqual(len(clip["waveformPeaks"]), 180)
            self.assertGreater(max(clip["waveformPeaks"]), 0)
            self.assertLess(clip["start"], clip["end"])
        self.assertEqual(project["selectionMethod"], "Starter selections · adjust in/out")
        status, _ = self.request("GET", "/media/source.mp4")
        self.assertEqual(status, 200)
        # Deleting every selection is a valid saved project.
        saved = json.loads(json.dumps(project))
        saved["clips"] = []
        self.assertEqual(self.request("POST", "/api/project", saved)[0], 200)
        self.assertEqual(self.request("GET", "/api/project")[1]["clips"], [])
        self.assertEqual(self.request("POST", "/api/project", project)[0], 200)

    def test_20_json3_offsets_and_render_signature(self):
        old = os.environ.get("CUTROOM_DATA_DIR")
        os.environ["CUTROOM_DATA_DIR"] = str(self.work/"module-data")
        try:
            spec = importlib.util.spec_from_file_location("cutroom_backend_test_module", ROOT/"server.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            if old is None:
                os.environ.pop("CUTROOM_DATA_DIR", None)
            else:
                os.environ["CUTROOM_DATA_DIR"] = old
        fixture = self.work/"captions.json3"
        fixture.write_text(json.dumps({"events": [{"tStartMs": 1200, "dDurationMs": 1600, "segs": [
            {"utf8": "Keep", "tOffsetMs": 0}, {"utf8": " this", "tOffsetMs": 500},
            {"utf8": " source", "tOffsetMs": 1000}]}]}))
        words = module.read_json3_words(fixture)
        self.assertEqual([w["start"] for w in words], [1.2, 1.7, 2.2])
        self.assertEqual([w["text"] for w in words], ["Keep", "this", "source"])
        self.assertTrue(module.same_render_settings({"title": "A"}, {"title": "A"}))
        self.assertFalse(module.same_render_settings({"title": "A"}, {"title": "B"}))
        self.assertIn("00:00:00,000 --> 00:00:00,500", module.srt_for_clip([
            {"start": 1.0, "end": 2.0, "text": "Source phrase"}], 1.5, 2.5))
        # A failed optional caption request must not discard a valid video.
        # The downloader is stubbed offline; normalization and probing are real.
        actual_command = module.command
        download_calls = []
        def download_stub(args, log, cwd=ROOT, **options):
            args = list(map(str, args))
            if "yt_dlp" in args:
                download_calls.append(args)
                if "--skip-download" in args:
                    return 1  # e.g. YouTube caption HTTP429
                template = Path(args[args.index("-o")+1])
                shutil.copyfile(self.video, template.parent/"download.mp4")
                (template.parent/"download.info.json").write_text(json.dumps({"title": "Offline download fixture", "uploader": "Test fixture"}))
                return 0
            return actual_command(args, log, cwd, **options)
        job = module.new_job("import")
        with patch.object(module, "command", side_effect=download_stub):
            module.import_job(job["id"], url="https://www.youtube.com/watch?v=offline-fixture")
        result = module.JOBS[job["id"]]
        self.assertEqual(result["status"], "complete", result)
        self.assertFalse(result["project"]["clips"][0]["captions"])
        self.assertNotIn("--write-subs", download_calls[0])
        self.assertIn("--skip-download", download_calls[1])

    def test_30_actual_upstream_engine(self):
        output = self.work/"portrait.mp4"
        subprocess.run([sys.executable, str(ROOT/"pipeline.py"), "--source", str(self.video),
                        "--start", "0", "--end", "1", "--output", str(output)],
                       check=True, capture_output=True, text=True)
        details = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(output)], text=True))
        self.assertTrue(any(s["codec_type"] == "audio" for s in details["streams"]))
        self.assertEqual(next(s for s in details["streams"] if s["codec_type"] == "video")["codec_name"], "h264")
        provenance = json.loads(output.with_suffix(".engine.json").read_text())
        self.assertEqual(provenance["upstream_call"], "shorts_generator.local.clipper.crop_clip_local")

    @unittest.skipUnless(os.getenv("CUTROOM_RUN_RENDER_TESTS") == "1", "Set CUTROOM_RUN_RENDER_TESTS=1 for a full local Hyperframes render")
    def test_40_real_captioned_hyperframes_export(self):
        project_path = self.data/"project.json"
        project = json.loads(project_path.read_text())
        clip = project["clips"][0]
        clip.update(start=0, end=1.2, title="Local render check", captions=True, cropMode="manual", cropX=50)
        project["source"]["words"] = [
            {"text": "Local", "start": .1, "end": .4}, {"text": "render", "start": .4, "end": .7},
            {"text": "check", "start": .7, "end": 1.1}]
        project["source"]["captionSegments"] = [{"start": .1, "end": 1.1, "text": "Local render check"}]
        project_path.write_text(json.dumps(project))
        status, response = self.request("POST", "/api/export", {"clipId": clip["id"]})
        self.assertEqual(status, 202)
        job = self.wait_job(response["jobId"], timeout=120)
        self.assertEqual(job["status"], "complete", job)
        output = self.data/"exports"/f"{clip['id']}.mp4"
        self.assertTrue(output.is_file())
        self.assertIn("Local render check", output.with_suffix(".srt").read_text())
        details = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(output)], text=True))
        video = next(s for s in details["streams"] if s["codec_type"] == "video")
        self.assertEqual((video["width"], video["height"]), (1080, 1920))
        self.assertTrue(any(s["codec_type"] == "audio" for s in details["streams"]))

    @unittest.skipUnless(os.getenv("CUTROOM_RUN_RENDER_TESTS") == "1", "Set CUTROOM_RUN_RENDER_TESTS=1 for a full local Hyperframes render")
    def test_50_silent_uncaptioned_hyperframes_export(self):
        silent = self.work/"silent.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(self.video), "-an", "-c:v", "copy", str(silent)], check=True)
        boundary = "SilentVideoBoundary"
        payload = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"silent.mp4\"\r\n"
                   "Content-Type: video/mp4\r\n\r\n").encode()+silent.read_bytes()+f"\r\n--{boundary}--\r\n".encode()
        status, response = self.request("POST", "/api/import", payload, f"multipart/form-data; boundary={boundary}")
        self.assertEqual(status, 202)
        imported = self.wait_job(response["jobId"])
        self.assertEqual(imported["status"], "complete", imported)
        project = imported["project"]
        self.assertIn("?v=", project["source"]["file"])
        self.assertEqual(project["source"]["words"], [])
        clip = project["clips"][0]
        self.assertFalse(clip["captions"])
        clip.update(start=0, end=1, fitMode="contain")
        self.assertEqual(self.request("POST", "/api/project", project)[0], 200)
        status, response = self.request("POST", "/api/export", {"clipId": clip["id"]})
        self.assertEqual(status, 202)
        job = self.wait_job(response["jobId"], timeout=120)
        self.assertEqual(job["status"], "complete", job)
        details = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json",
                                                      str(self.data/"exports"/f"{clip['id']}.mp4")], text=True))
        video = next(s for s in details["streams"] if s["codec_type"] == "video")
        self.assertEqual((video["width"], video["height"]), (1080, 1920))
        self.assertFalse(any(s["codec_type"] == "audio" for s in details["streams"]))


if __name__ == "__main__":
    unittest.main()
