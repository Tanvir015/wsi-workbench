"""Comprehensive automated integration test suite for WSI Workbench.
Tests security, authentication, RBAC, tile decoding, image operations, and pseudonymization.
"""
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parent

import numpy as np
from PIL import Image

import accounts
import app
import deidentify
import storage


class TestWSIWorkbench(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_dir = ROOT / "data" / "test_run"
        cls.test_dir.mkdir(parents=True, exist_ok=True)
        cls.test_db = cls.test_dir / "test_workbench.sqlite3"
        cls.test_db.unlink(missing_ok=True)
        
        # Initialize test DB
        app.init_db(cls.test_db)
        with app.database(cls.test_db) as db:
            db.execute("INSERT INTO users (username, password, role, active) VALUES (?, ?, 'admin', 1)",
                       ("admin", accounts.encode("AdminPass1234!")))
        
        # Start server subprocess on test port 8788
        cls.port = 8788
        cls.origin = f"http://127.0.0.1:{cls.port}"
        
        # Determine python executable to run
        py_exec = sys.executable
        cls.proc = subprocess.Popen([
            py_exec, str(ROOT / "app.py"),
            "--port", str(cls.port),
            "--db", str(cls.test_db),
            "--no-browser"
        ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        
        # Wait for server to bind
        ready = False
        for _ in range(30):
            try:
                with urlopen(cls.origin + "/", timeout=1) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.2)
        if not ready:
            cls.proc.terminate()
            stdout_txt, stderr_txt = cls.proc.communicate(timeout=2)
            raise RuntimeError(f"Test server failed to start within 6 seconds. Stderr: {stderr_txt} Stdout: {stdout_txt}")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    def api_request(self, path, data=None, cookie="", method="POST", origin=None, check_status=True):
        url = self.origin + path
        headers = {
            "Origin": origin or self.origin,
            "X-WSI-Request": "1",
            "Content-Type": "application/json"
        }
        if cookie:
            headers["Cookie"] = cookie

        body = json.dumps(data).encode("utf-8") if data is not None else None
        req = Request(url, body, headers, method=method)
        try:
            with urlopen(req, timeout=15) as resp:
                resp_data = resp.read()
                set_cookie = resp.headers.get("Set-Cookie", "")
                content_type = resp.headers.get("Content-Type", "")
                if "application/json" in content_type:
                    return resp.status, json.loads(resp_data.decode("utf-8")), set_cookie
                return resp.status, resp_data, set_cookie
        except HTTPError as err:
            err_body = err.read()
            try:
                err_json = json.loads(err_body.decode("utf-8"))
            except Exception:
                err_json = {"error": err_body.decode("utf-8", errors="replace")}
            if check_status:
                return err.code, err_json, ""
            raise

    def test_01_authentication_and_registration(self):
        # 1. Admin login
        status, data, cookie = self.api_request("/api/login", {"username": "admin", "password": "AdminPass1234!"})
        self.assertEqual(status, 200)
        self.assertEqual(data["actor"], "admin")
        self.assertEqual(data["role"], "admin")
        self.assertTrue("wsi_session=" in cookie)
        admin_cookie = cookie.split(";", 1)[0]

        # 2. Register doctor and researcher accounts
        status, msg, _ = self.api_request("/api/register", {"username": "doc_smith", "password": "DocPass123456!", "role": "doctor"})
        self.assertEqual(status, 202)
        status, msg, _ = self.api_request("/api/register", {"username": "res_carter", "password": "ResPass123456!", "role": "researcher"})
        self.assertEqual(status, 202)

        # 3. Unapproved account cannot log in
        status, err, _ = self.api_request("/api/login", {"username": "doc_smith", "password": "DocPass123456!"})
        self.assertEqual(status, 403)
        self.assertIn("approval", err.get("error", "").lower())

        # 4. Admin approves doc_smith and res_carter
        status, users, _ = self.api_request("/api/users", {"username": "doc_smith", "role": "doctor", "active": True}, cookie=admin_cookie)
        self.assertEqual(status, 200)
        status, users, _ = self.api_request("/api/users", {"username": "res_carter", "role": "researcher", "active": True}, cookie=admin_cookie)
        self.assertEqual(status, 200)

        # 5. Now doctor and researcher can log in
        status, doc_data, doc_cookie = self.api_request("/api/login", {"username": "doc_smith", "password": "DocPass123456!"})
        self.assertEqual(status, 200)
        self.assertEqual(doc_data["role"], "doctor")

        status, res_data, res_cookie = self.api_request("/api/login", {"username": "res_carter", "password": "ResPass123456!"})
        self.assertEqual(status, 200)
        self.assertEqual(res_data["role"], "researcher")

    def test_02_slide_and_tile_serving(self):
        # Login as doctor
        _, _, doc_cookie = self.api_request("/api/login", {"username": "doc_smith", "password": "DocPass123456!"})
        doc_cookie = doc_cookie.split(";", 1)[0]

        # Get slides list
        status, data, _ = self.api_request("/api/slides", method="GET", cookie=doc_cookie)
        self.assertEqual(status, 200)
        slides = data["slides"]
        self.assertTrue(len(slides) >= 1)
        slide_id = slides[0]["id"]

        # Open slide metadata
        status, meta, _ = self.api_request(f"/api/slide/{slide_id}/open", {}, cookie=doc_cookie)
        self.assertEqual(status, 200)
        self.assertIn("levels", meta)
        self.assertEqual(meta["tile"], 256)

        # Fetch level 0 tile
        status, tile_data, _ = self.api_request(f"/api/slide/{slide_id}/tile/0/0/0", method="GET", cookie=doc_cookie)
        self.assertEqual(status, 200)
        tile_img = Image.open(io.BytesIO(tile_data))
        self.assertEqual(tile_img.format, "JPEG")
        self.assertEqual(tile_img.size, (256, 256))

    def test_03_roi_processing_and_measurements(self):
        _, _, doc_cookie = self.api_request("/api/login", {"username": "doc_smith", "password": "DocPass123456!"})
        doc_cookie = doc_cookie.split(";", 1)[0]

        roi_body = {"x": 100, "y": 100, "w": 256, "h": 256, "value": 130}

        # 1. Test Gaussian blur
        status, img_data, _ = self.api_request("/api/slide/demo/process", {**roi_body, "mode": "blur", "value": 3}, cookie=doc_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(Image.open(io.BytesIO(img_data)).format, "PNG")

        # 2. Test Median filter
        status, img_data, _ = self.api_request("/api/slide/demo/process", {**roi_body, "mode": "median", "value": 5}, cookie=doc_cookie)
        self.assertEqual(status, 200)

        # 3. Test Sharpen
        status, img_data, _ = self.api_request("/api/slide/demo/process", {**roi_body, "mode": "sharpen"}, cookie=doc_cookie)
        self.assertEqual(status, 200)

        # 4. Test Colour Normalization
        status, img_data, _ = self.api_request("/api/slide/demo/process", {**roi_body, "mode": "normalize"}, cookie=doc_cookie)
        self.assertEqual(status, 200)

        # 5. Test Stain Separation
        status, img_data, _ = self.api_request("/api/slide/demo/process", {**roi_body, "mode": "stain1", "stain": "he"}, cookie=doc_cookie)
        self.assertEqual(status, 200)

        # 6. Test Measurement (Quantitative Parameters)
        status, metrics, _ = self.api_request("/api/slide/demo/measure", {**roi_body, "mode": "threshold"}, cookie=doc_cookie)
        self.assertEqual(status, 200)
        self.assertIn("dark_pixels", metrics)
        self.assertIn("tissue_pixels", metrics)
        self.assertIn("tissue_fraction", metrics)
        self.assertIn("nuclei_count", metrics)
        self.assertIn("nuclei_density", metrics)
        self.assertIn("mean_intensity", metrics)

    def test_04_rbac_and_audit(self):
        # 1. Doctor can export PNG
        _, _, doc_cookie = self.api_request("/api/login", {"username": "doc_smith", "password": "DocPass123456!"})
        doc_cookie = doc_cookie.split(";", 1)[0]
        status, data, _ = self.api_request("/api/slide/demo/export", {"x": 50, "y": 50, "w": 100, "h": 100, "mode": "original"}, cookie=doc_cookie)
        self.assertEqual(status, 200)

        # 2. Researcher CANNOT export PNG (403 forbidden)
        _, _, res_cookie = self.api_request("/api/login", {"username": "res_carter", "password": "ResPass123456!"})
        res_cookie = res_cookie.split(";", 1)[0]
        status, err, _ = self.api_request("/api/slide/demo/export", {"x": 50, "y": 50, "w": 100, "h": 100, "mode": "original"}, cookie=res_cookie)
        self.assertEqual(status, 403)

        # 3. Admin verifies audit log records export
        _, _, admin_cookie = self.api_request("/api/login", {"username": "admin", "password": "AdminPass1234!"})
        admin_cookie = admin_cookie.split(";", 1)[0]
        status, audit, _ = self.api_request("/api/audit", method="GET", cookie=admin_cookie)
        self.assertEqual(status, 200)
        actions = [a["action"] for a in audit]
        actors = [a["actor"] for a in audit]
        self.assertIn("export", actions)
        self.assertIn("doc_smith", actors)

    # ---- helpers for the newer tests -------------------------------------------------
    def login(self, user, password):
        _, _, cookie = self.api_request("/api/login", {"username": user, "password": password})
        return cookie.split(";", 1)[0]

    def test_05_quantitative_analysis_values(self):
        cookie = self.login("doc_smith", "DocPass123456!")
        status, slides, _ = self.api_request("/api/slides", method="GET", cookie=cookie)
        real = next(s["id"] for s in slides["slides"] if s["id"] == "public-sample")
        status, r, _ = self.api_request(f"/api/slide/{real}/measure",
                                        {"x": 800, "y": 1700, "w": 500, "h": 500, "value": 160, "stain": "he"},
                                        cookie=cookie)
        self.assertEqual(status, 200)
        self.assertGreater(r["tissue_fraction"], 0.5)
        self.assertGreater(r["nuclei_count"], 50)
        self.assertGreater(r["nuclei_per_mm2"], 500)
        self.assertTrue(0 <= r["stain2_fraction"] <= 1)
        self.assertTrue(0 <= r["orientation"]["coherence"] <= 1)
        self.assertEqual(len(r["orientation"]["histogram"]), 18)
        self.assertIn("texture", r.get("plugins", {}))
        # Overlays render as PNG
        for mode in ("tissue_mask", "nuclei_overlay"):
            status, data, _ = self.api_request(f"/api/slide/{real}/process",
                                               {"x": 800, "y": 1700, "w": 256, "h": 256, "mode": mode}, cookie=cookie)
            self.assertEqual(status, 200)
            self.assertEqual(Image.open(io.BytesIO(data)).format, "PNG")

    def test_06_slide_info_thumbnail_annotations(self):
        cookie = self.login("res_carter", "ResPass123456!")
        status, info, _ = self.api_request("/api/slide/public-sample/info", method="GET", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(info["levels"]), 2)
        status, thumb, _ = self.api_request("/api/slide/public-sample/thumbnail", method="GET", cookie=cookie)
        self.assertEqual(Image.open(io.BytesIO(thumb)).format, "JPEG")
        status, _, _ = self.api_request("/api/slide/public-sample/annotations",
                                        {"x": 10, "y": 10, "w": 50, "h": 40, "label": "test region"}, cookie=cookie)
        self.assertEqual(status, 201)
        status, notes, _ = self.api_request("/api/slide/public-sample/annotations", method="GET", cookie=cookie)
        note = notes[-1]
        status, geo, _ = self.api_request("/api/slide/public-sample/annotations.geojson", method="GET", cookie=cookie)
        self.assertEqual(json.loads(geo)["type"], "FeatureCollection")
        # Another non-admin user may not delete it; the author may.
        doc = self.login("doc_smith", "DocPass123456!")
        status, _, _ = self.api_request("/api/slide/public-sample/annotations/delete", {"id": note["id"]}, cookie=doc)
        self.assertEqual(status, 403)
        status, _, _ = self.api_request("/api/slide/public-sample/annotations/delete", {"id": note["id"]}, cookie=cookie)
        self.assertEqual(status, 200)

    def test_07_admin_only_features(self):
        researcher = self.login("res_carter", "ResPass123456!")
        for path, method in (("/api/audit", "GET"), ("/api/audit.csv", "GET"), ("/api/users", "GET"),
                             ("/api/slide/demo/benchmark", "POST")):
            status, _, _ = self.api_request(path, {} if method == "POST" else None, cookie=researcher, method=method)
            self.assertEqual(status, 403, path)
        admin = self.login("admin", "AdminPass1234!")
        status, bench, _ = self.api_request("/api/slide/public-sample/benchmark", {}, cookie=admin)
        self.assertEqual(status, 200)
        self.assertGreater(bench["levels"][0]["tiles_per_sec"], 1)
        status, csv_bytes, _ = self.api_request("/api/audit.csv", method="GET", cookie=admin)
        self.assertTrue(csv_bytes.decode().startswith("timestamp_utc,actor,action,target"))

    def test_08_security_controls(self):
        # Unauthenticated API access is refused
        status, _, _ = self.api_request("/api/slides", method="GET")
        self.assertEqual(status, 401)
        # Cross-origin write is refused even with valid credentials
        status, _, _ = self.api_request("/api/login", {"username": "admin", "password": "AdminPass1234!"},
                                        origin="https://evil.example")
        self.assertEqual(status, 403)
        # Wrong password is rejected with a generic message
        status, err, _ = self.api_request("/api/login", {"username": "admin", "password": "wrong-password-123"})
        self.assertEqual(status, 401)
        # Security headers are present on every response
        with urlopen(self.origin + "/", timeout=5) as resp:
            self.assertIn("default-src 'self'", resp.headers["Content-Security-Policy"])
            self.assertEqual(resp.headers["X-Frame-Options"], "DENY")
            self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")
        # Out-of-range tiles and ROIs are rejected, not crashed
        admin = self.login("admin", "AdminPass1234!")
        status, _, _ = self.api_request("/api/slide/public-sample/tile/0/999/999", method="GET", cookie=admin)
        self.assertEqual(status, 400)
        status, _, _ = self.api_request("/api/slide/public-sample/process",
                                        {"x": -5, "y": 0, "w": 10, "h": 10, "mode": "original"}, cookie=admin)
        self.assertEqual(status, 400)
        # SQL-injection style username is refused by validation
        status, _, _ = self.api_request("/api/login", {"username": "admin' OR '1'='1", "password": "x" * 12})
        self.assertEqual(status, 400)

    def test_09_pseudonymisation_strips_label_and_metadata(self):
        import openslide
        source = ROOT / "samples" / "CMU-1-Small-Region.svs"
        out = self.test_dir / "pseudo"
        out.mkdir(exist_ok=True)
        case, dest = deidentify.convert(source, out)
        self.assertNotIn("CMU", dest.name)
        with openslide.OpenSlide(str(source)) as original, openslide.OpenSlide(str(dest)) as clean:
            self.assertIn("label", original.associated_images)
            self.assertEqual(dict(clean.associated_images), {})
            self.assertEqual(original.dimensions, clean.dimensions)
            self.assertNotIn("aperio.Filename", clean.properties)

    def test_10_encrypted_backup_roundtrip(self):
        import backup
        key = self.test_dir / "backup.key"
        backup.keygen(key)
        blob = backup.backup(self.test_db, key, self.test_dir / "backups")
        self.assertFalse(b"SQLite format" in blob.read_bytes())
        restored = self.test_dir / "restored.sqlite3"
        backup.restore(blob, key, restored)
        with sqlite3.connect(restored) as db:
            self.assertGreater(db.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0)

    def test_11_prepare_slide_builds_a_pyramid(self):
        import openslide
        import prepare_slide
        dest = self.test_dir / "pyramid.tif"
        result = prepare_slide.convert(ROOT / "samples" / "CMU-1-Small-Region.svs", dest, workers=2)
        with openslide.OpenSlide(str(dest)) as slide:
            self.assertEqual(slide.dimensions, (2220, 2967))
            self.assertGreaterEqual(slide.level_count, 2)
            self.assertEqual(dict(slide.associated_images), {})
            self.assertAlmostEqual(float(slide.properties["openslide.mpp-x"]), 0.499, places=2)
        self.assertEqual(result["levels"], 2)


if __name__ == "__main__":
    unittest.main()
