import argparse
import csv
import hashlib
import io
import json
import math
import os
import secrets
import sqlite3
import statistics
import subprocess
import sys
import time
import webbrowser
from contextlib import closing, contextmanager
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock, Timer
from urllib.parse import parse_qs, urlsplit

import accounts
import analysis
import storage

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent
STATIC = ROOT/"static"
PUBLIC_SAMPLE = ROOT/"samples"/"CMU-1-Pyramid.tif"
DEMO_USERS = (("doctor.demo", "doctor"), ("researcher.demo", "researcher"))
WSI_EXTENSIONS = {".svs", ".tif", ".tiff", ".ndpi", ".scn", ".mrxs", ".bif", ".vms", ".svslide"}
PICKER_LOCK = Lock()
TRANSFER_SLOTS = BoundedSemaphore(2)
TILE = 256
DEMO_LEVELS = [(32768 // 2**i, 24576 // 2**i, 2**i) for i in range(8)]
STAIN = np.array([[.65, .70, .29], [.07, .99, .11]])
STAIN_INVERSE = np.linalg.pinv(STAIN)
DAB_INVERSE = np.linalg.pinv(np.array([[.65, .70, .29], [.27, .57, .78]]))


@contextmanager
def database(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        yield db


def init_db(path):
    with database(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        accounts.init(db)
        db.executescript("""
        CREATE TABLE IF NOT EXISTS slides (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE);
        CREATE TABLE IF NOT EXISTS annotations (
            id INTEGER PRIMARY KEY, slide TEXT NOT NULL, x INTEGER NOT NULL,
            y INTEGER NOT NULL, w INTEGER NOT NULL, h INTEGER NOT NULL,
            label TEXT NOT NULL, actor TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS audit (
            at TEXT DEFAULT CURRENT_TIMESTAMP, actor TEXT NOT NULL,
            action TEXT NOT NULL, slide TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS restricted_slides (slide TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS slide_grants (
            slide TEXT NOT NULL, username TEXT NOT NULL, PRIMARY KEY (slide, username));
        CREATE TABLE IF NOT EXISTS slide_reviews (
            slide TEXT PRIMARY KEY, source TEXT NOT NULL, created_by TEXT NOT NULL,
            reviewer TEXT, destination TEXT, approval TEXT, sha256 TEXT, reviewed_at TEXT);
        INSERT OR IGNORE INTO slides VALUES ('demo', 'Synthetic H&E (generated)', '');
        """)
        columns = {r["name"] for r in db.execute("PRAGMA table_info(annotations)")}
        if "created" not in columns:
            db.execute("ALTER TABLE annotations ADD COLUMN created TEXT")
        if PUBLIC_SAMPLE.is_file():
            db.execute("""INSERT INTO slides VALUES ('public-sample', ?, ?)
                       ON CONFLICT(id) DO UPDATE SET path=excluded.path, name=excluded.name""",
                       ("CMU-1 breast tissue, H&E (public)", str(PUBLIC_SAMPLE)))
        # Slides in samples/, data/public (public) and data/dataset (course dataset, never committed)
        # are registered automatically.
        data_dir = Path(path).resolve().parent
        for folder in (ROOT/"samples", data_dir/"public", data_dir/"dataset"):
            if not folder.is_dir():
                continue
            for item in sorted(folder.iterdir()):
                if item == PUBLIC_SAMPLE or item.suffix.lower() not in WSI_EXTENSIONS:
                    continue
                db.execute("""INSERT INTO slides VALUES (?,?,?)
                              ON CONFLICT(id) DO UPDATE SET path=excluded.path""",
                           ("pub-" + hashlib.sha1(item.name.encode(), usedforsecurity=False).hexdigest()[:10], item.name, str(item)))


def slide_mpp(slide):
    if slide is None:
        return None
    try:
        value = float(slide.properties.get("openslide.mpp-x", "") or 0)
    except ValueError:
        return None
    return value if 0.05 < value < 50 else None


def slide_info(slide, row):
    pyramid = levels(slide)
    info = {"id": row["id"], "name": row["name"], "levels": pyramid, "tile": TILE,
            "width": pyramid[0][0], "height": pyramid[0][1], "mpp": slide_mpp(slide)}
    if slide is None:
        info.update({"vendor": "synthetic", "objective": None, "associated": [],
                     "format": "generated in memory", "file_bytes": 0, "properties": 0})
        return info
    props = slide.properties
    info.update({
        "vendor": props.get("openslide.vendor", "generic-tiff"),
        "objective": props.get("openslide.objective-power"),
        "associated": sorted(slide.associated_images.keys()),
        "format": Path(row["path"]).suffix.lstrip(".").upper(),
        "file_bytes": Path(row["path"]).stat().st_size if Path(row["path"]).is_file() else 0,
        "properties": len(props),
    })
    return info


def pick_windows_file():
    if sys.platform != "win32":
        raise ValueError("Enter the path to your slide in the text box.")
    if not PICKER_LOCK.acquire(blocking=False):
        raise ValueError("A file selection window is already open.")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-STA",
             "-File", str(ROOT/"Pick-Slide.ps1")],
            capture_output=True, encoding="utf-8", timeout=300, check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        raise ValueError("The Windows file picker could not open. Enter the path manually.") from exc
    finally:
        PICKER_LOCK.release()
    return result.stdout.strip()


def synthetic(level, x, y, w, h):
    width, height, _ = DEMO_LEVELS[0]   # the tissue shape is defined in level-0 coordinates
    step = DEMO_LEVELS[level][2]
    xx = (x + np.arange(w)[None, :] + .5) * step
    yy = (y + np.arange(h)[:, None] + .5) * step
    contour = ((xx-width*.51)/(width*.44))**2 + ((yy-height*.51)/(height*.42))**2
    tissue = contour + .19*np.sin(xx/1250)*np.cos(yy/930) < 1
    glands = np.sin(xx/335 + .8*np.sin(yy/620)) * np.cos(yy/270)
    cell_x, cell_y = xx // 36, yy // 36
    jitter_x = (cell_x*31 + cell_y*17) % 21 - 10
    jitter_y = (cell_x*19 + cell_y*29) % 21 - 10
    nuclei = np.exp(-(((xx%36-18-jitter_x)/4.8)**2 +
                       ((yy%36-18-jitter_y)/6.8)**2)) * min(1, 12/step)
    matrix = .82 + .13*np.sin(xx/62 + yy/94) + .05*np.cos(yy/16)
    eosin = tissue * matrix * np.where(glands > .77, .12, .70)
    hema = tissue * (.12 + .95*nuclei + .26*((glands > .65) & (glands < .8)))
    od = hema[..., None]*STAIN[0] + eosin[..., None]*STAIN[1]
    return Image.fromarray(np.uint8(250*np.exp(-od)))


@contextmanager
def slide_reader(path):
    if not path:
        yield None
        return
    try:
        import openslide
    except ImportError as exc:
        raise ValueError("OpenSlide is unavailable. Restart using Start-Workbench.cmd.") from exc
    try:
        with openslide.OpenSlide(path) as slide:
            yield slide
    except openslide.OpenSlideError as exc:
        raise ValueError("OpenSlide could not read this image.") from exc


def levels(slide):
    if slide is None:
        return DEMO_LEVELS
    return [(w, h, d) for (w, h), d in zip(slide.level_dimensions, slide.level_downsamples)]


def read_region(slide, level, x, y, w, h):
    if slide is None:
        return synthetic(level, x, y, w, h)
    step = slide.level_downsamples[level]
    rgba = slide.read_region((round(x*step), round(y*step)), level, (w, h))
    rgb = Image.new("RGB", rgba.size, "white")
    rgb.paste(rgba, mask=rgba.getchannel("A"))
    return rgb


def stain_matrix(preset, vectors):
    if preset == "he":
        return STAIN_INVERSE
    if preset == "hdab":
        return DAB_INVERSE
    if (preset != "custom" or not isinstance(vectors, list) or len(vectors) != 6 or
            any(type(v) not in (float, int) or not 0 <= v <= 1 for v in vectors)):
        raise ValueError("Enter six optical-density values between 0 and 1.")
    rows = np.array(vectors).reshape(2, 3)
    norm = np.linalg.norm(rows, axis=1)
    if np.any(norm < .01) or np.linalg.cond(rows) > 30:
        raise ValueError("Stain vectors must be non-zero and sufficiently distinct.")
    return np.linalg.pinv(rows/norm[:, None])


def process(image, mode, value, preset="he", vectors=None, mpp=None):
    if mode == "blur":
        return image.filter(ImageFilter.GaussianBlur(value))
    if mode == "median":
        size = int(max(3, min(15, value or 3)))
        if size % 2 == 0:
            size += 1
        return image.filter(ImageFilter.MedianFilter(size))
    if mode == "sharpen":
        return image.filter(ImageFilter.SHARPEN)
    if mode == "threshold":
        return image.convert("L").point(lambda pixel: 255 if pixel <= value else 0)
    pixels = np.asarray(image, dtype=np.float32)
    if mode == "normalize":
        # Apply robust per-channel contrast stretch using the ROI distribution.
        low, high = np.percentile(pixels, [2, 98], axis=(0, 1))
        result = np.where(high-low >= 1, 15 + 230*(pixels-low)/np.maximum(high-low, 1), pixels)
    elif mode in {"hematoxylin", "eosin", "stain1", "stain2"}:
        od = -np.log((pixels+1)/256)
        basis = STAIN_INVERSE if mode in {"hematoxylin", "eosin"} else stain_matrix(preset, vectors)
        concentration = np.maximum(od @ basis, 0)
        result = 255*np.exp(-concentration[..., 0 if mode in {"hematoxylin", "stain1"} else 1])
    elif mode in {"tissue_mask", "nuclei_overlay"}:
        basis = stain_matrix(preset, vectors) if preset in {"he", "hdab", "custom"} else STAIN_INVERSE
        result = analysis.overlay(pixels.astype(np.uint8), basis, mode, mpp=mpp)
    elif mode == "original":
        return image
    else:
        raise ValueError("Unknown processing mode.")
    return Image.fromarray(np.uint8(np.clip(result, 0, 255)))


VERSION = "2.0.0"
PUBLIC_ROUTES = {
    "/": ("signin.html", "text/html; charset=utf-8"),
    "/signin.js": ("signin.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/api/config": None,
    "/assets/hero.jpg": None,
}
PRIVATE_ASSETS = {
    "/workspace": ("workspace.html", "text/html; charset=utf-8"),
    "/ui.js": ("ui.js", "text/javascript; charset=utf-8"),
}
_HERO = {}


def hero_image():
    """A crop of the public CC0 CMU-1 sample, used as the sign-in illustration."""
    if "jpg" not in _HERO:
        try:
            with slide_reader(str(PUBLIC_SAMPLE)) as slide:
                image = read_region(slide, 0, 620, 1180, 900, 1100)
        except Exception:
            image = synthetic(3, 900, 700, 900, 1100)
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=86)
        _HERO["jpg"] = buffer.getvalue()
    return _HERO["jpg"]


def thumbnail(slide, size=320):
    if slide is None:
        width, height, _ = DEMO_LEVELS[-1]
        image = synthetic(len(DEMO_LEVELS)-1, 0, 0, width, height)
    else:
        image = slide.get_thumbnail((size, size)).convert("RGB")
    image.thumbnail((size, size))
    return image


def analysis_params(raw):
    params = {}
    if isinstance(raw, dict):
        for key, (low, high) in {"tissue_od": (0.02, 1.5), "nucleus_min_um2": (1, 200),
                                 "nucleus_max_um2": (20, 5000), "stain2_threshold": (0.02, 2)}.items():
            value = raw.get(key)
            if type(value) in (int, float) and math.isfinite(value) and low <= value <= high:
                params[key] = float(value)
    return params


def process_memory_mib():
    try:
        import psutil
        return round(psutil.Process().memory_info().rss / 1024**2, 1)
    except Exception:
        return None


def benchmark_slide(path, tiles_per_level=48):
    """Open time, per-tile latency and throughput on three pyramid levels, plus memory."""
    memory_before = process_memory_mib()
    started = time.perf_counter()
    with slide_reader(path) as slide:
        open_ms = round(1000*(time.perf_counter()-started), 1)
        pyramid = levels(slide)
        file_bytes = Path(path).stat().st_size if path and Path(path).is_file() else 0
        results = []
        for level in sorted({0, len(pyramid)//2, len(pyramid)-1}):
            lw, lh, down = pyramid[level]
            cols, rows = max(1, (lw+TILE-1)//TILE), max(1, (lh+TILE-1)//TILE)
            coords = [(c, r) for r in range(rows) for c in range(cols)][:tiles_per_level]
            times, sizes = [], []
            level_start = time.perf_counter()
            for c, r in coords:
                t0 = time.perf_counter()
                x, y = c*TILE, r*TILE
                tile = read_region(slide, level, x, y, min(TILE, lw-x), min(TILE, lh-y))
                buffer = io.BytesIO()
                tile.save(buffer, "JPEG", quality=88)
                times.append(time.perf_counter()-t0)
                sizes.append(buffer.tell())
            elapsed = time.perf_counter()-level_start
            results.append({"level": level, "dimensions": [lw, lh], "downsample": round(down, 2),
                            "tiles": len(coords), "median_ms": round(1000*statistics.median(times), 2),
                            "tiles_per_sec": round(len(coords)/elapsed, 1),
                            "mpixels_per_sec": round(sum(TILE*TILE for _ in coords)/elapsed/1e6, 2),
                            "jpeg_kib": round(sum(sizes)/1024, 1)})
    full_pixels = pyramid[0][0]*pyramid[0][1]
    return {"file_mib": round(file_bytes/1024**2, 1), "full_megapixels": round(full_pixels/1e6, 1),
            "uncompressed_gib": round(full_pixels*3/1024**3, 2), "open_ms": open_ms,
            "memory_before_mib": memory_before, "memory_after_mib": process_memory_mib(),
            "levels": results}


def batch_results(db_path):
    folder = Path(db_path).resolve().parent/"batch_results"
    rows = []
    if folder.is_dir():
        for item in sorted(folder.glob("*_analysis.json")):
            try:
                rows.append(json.loads(item.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    return {"folder": "data/batch_results", "results": rows}


def validate_roi(data, width, height):
    raw_values = [data.get(k) for k in ("x", "y", "w", "h")]
    if any(v is None or not isinstance(v, (int, float)) or not math.isfinite(v) for v in raw_values):
        raise ValueError("ROI coordinates must be valid numbers.")
    x, y, w, h = [int(round(v)) for v in raw_values]
    if x < 0 or y < 0 or w < 1 or h < 1 or x+w > width or y+h > height:
        raise ValueError("ROI is outside the slide.")
    return x, y, w, h


class Handler(BaseHTTPRequestHandler):
    timeout = 90

    def log_message(self, *_args):
        # Avoid logging identifiers or query strings to the console.
        pass

    def send_data(self, data, mime, *, status=200, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        if "Cache-Control" not in (headers or {}):
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' blob: data:; object-src 'none'; "
                         "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if self.server.origin.startswith("https://"):
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def json(self, data, status=200, headers=None):
        self.send_data(json.dumps(data).encode(), "application/json", status=status, headers=headers)

    def image(self, image, kind, export=False, cache=False):
        buffer = io.BytesIO()
        image.save(buffer, kind, **({"quality": 88} if kind == "JPEG" else {}))
        headers = {"Content-Disposition": 'attachment; filename="roi.png"'} if export else {}
        if cache:
            headers["Cache-Control"] = "private, max-age=600"
        self.send_data(buffer.getvalue(), "image/jpeg" if kind == "JPEG" else "image/png", headers=headers)

    def session_token(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            item = cookie.get("wsi_session")
            return item.value if item else ""
        except CookieError:
            return ""

    def cookie(self, token, age):
        secure = "; Secure" if self.server.origin.startswith("https://") else ""
        return {"Set-Cookie": f"wsi_session={token}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict{secure}"}

    def sign(self, path, body):
        username, password = body.get("username"), body.get("password")
        accounts.validate(username, password)
        registering = path == "/api/register"
        key = ("signup:" if registering else "login:") + self.client_address[0]
        with database(self.server.db) as db:
            allowed = accounts.count_attempt(db, key, 12 if registering else 40)
            if not registering and allowed:
                allowed = accounts.count_attempt(db, "user:" + username, 8)
        if not allowed:
            self.json({"error": "Too many attempts. Try again in five minutes."}, 429)
            return
        if registering:
            role = body.get("role")
            if role not in accounts.ROLES:
                raise ValueError("Select an account role.")
            password_hash = accounts.encode(password)
            with database(self.server.db) as db:
                db.execute("INSERT OR IGNORE INTO users (username,password,role) VALUES (?,?,?)",
                           (username, password_hash, role))
            self.json({"message": "Request received. Ask an administrator to approve the account."}, 202)
            return
        with database(self.server.db) as db:
            user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not accounts.check_password(user["password"] if user else self.server.dummy_password, password):
            self.json({"error": "Invalid credentials."}, 401)
            return
        if not user or not user["active"]:
            self.json({"error": "This account is waiting for approval."}, 403)
            return
        with database(self.server.db) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if not current or not current["active"] or current["password"] != user["password"]:
                self.json({"error": "This account changed. Sign in again."}, 403)
                return
            token = accounts.new_session(db, username)
            db.execute("DELETE FROM login_attempts WHERE key=?", ("user:" + username,))
            db.execute("INSERT INTO audit (actor,action,slide) VALUES (?,'login','')", (username,))
        self.json({"actor": username, "role": current["role"]}, headers=self.cookie(token, accounts.LIFETIME))

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def dispatch(self, method):
        try:
            if self.headers.get("Host") != self.server.host:
                if method == "GET" and self.server.desktop:
                    # e.g. http://localhost:8765 -> the canonical loopback origin
                    self.send_data(b"", "text/plain", status=307,
                                   headers={"Location": self.server.origin + urlsplit(self.path).path})
                    return
                self.json({"error": "Invalid host."}, 403)
                return
            url = urlsplit(self.path)
            body = {}
            if method == "POST":
                if (self.headers.get("Origin") != self.server.origin or
                        self.headers.get("X-WSI-Request") != "1"):
                    self.json({"error": "Cross-origin request rejected."}, 403)
                    return
                length = int(self.headers.get("Content-Length", "0"))
                if url.path != "/api/upload":
                    if not 0 < length <= 16384:
                        raise ValueError("Invalid request size.")
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError("Expected a JSON object.")
                    if url.path in {"/api/login", "/api/register"}:
                        self.sign(url.path, body)
                        return
            if method == "GET" and url.path in PUBLIC_ROUTES:
                self.public(url.path)
                return
            self.token = self.session_token()
            with database(self.server.db) as db:
                user = accounts.identity(db, self.token)
            if not user:
                if method == "GET" and url.path == "/workspace":
                    self.send_data(b"", "text/plain", status=303, headers={"Location": "/"})
                else:
                    self.json({"error": "Sign in to continue."}, 401)
                return
            self.actor, self.role = user["username"], user["role"]
            self.route(method, url.path, parse_qs(url.query), body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            return
        except ValueError as exc:
            self.json({"error": str(exc)}, 400)
        except OSError:
            self.json({"error": "The source file or local storage could not be accessed."}, 400)
        except sqlite3.Error:
            self.json({"error": "Local storage operation failed."}, 500)
        except Exception as exc:
            # Details go to the server console only; clients get a generic message.
            print(f"[error] {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            self.json({"error": "Internal server error."}, 500)

    def audit(self, action, slide):
        with database(self.server.db) as db:
            db.execute("INSERT INTO audit (actor, action, slide) VALUES (?, ?, ?)",
                       (self.actor, action, slide))

    def public(self, path):
        if path == "/api/config":
            self.json({"demo": self.server.demo, "demo_password": self.server.demo_password if self.server.demo else None,
                       "demo_users": [u for u, _ in DEMO_USERS] if self.server.demo else [],
                       "version": VERSION})
            return
        if path == "/assets/hero.jpg":
            self.send_data(hero_image(), "image/jpeg", headers={"Cache-Control": "max-age=3600"})
            return
        name, mime = PUBLIC_ROUTES[path]
        self.send_data((STATIC/name).read_bytes(), mime)

    def route(self, method, path, query, body):
        if method == "GET" and path in PRIVATE_ASSETS:
            name, mime = PRIVATE_ASSETS[path]
            self.send_data((STATIC/name).read_bytes(), mime)
            return
        if method == "GET" and path == "/api/me":
            self.json({"actor": self.actor, "role": self.role})
            return
        if method == "GET" and path in {"/api/audit.csv", "/api/batch-results"}:
            if path == "/api/audit.csv":
                if self.role != "admin":
                    self.json({"error": "Administrator access required."}, 403)
                    return
                self.audit("audit:export", "")
                with database(self.server.db) as db:
                    rows = db.execute("SELECT at, actor, action, slide FROM audit ORDER BY rowid DESC").fetchall()
                out = io.StringIO()
                writer = csv.writer(out)
                writer.writerow(["timestamp_utc", "actor", "action", "target"])
                writer.writerows([tuple(r) for r in rows])
                self.send_data(out.getvalue().encode(), "text/csv; charset=utf-8",
                               headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'})
            else:
                self.json(batch_results(self.server.db))
            return
        if method == "GET" and path == "/api/slides":
            with database(self.server.db) as db:
                slides = [dict(r) for r in db.execute("""
                    SELECT id, name FROM slides
                    WHERE ? = 'admin'
                       OR NOT EXISTS (SELECT 1 FROM restricted_slides WHERE slide=slides.id)
                       OR EXISTS (SELECT 1 FROM slide_grants WHERE slide=slides.id AND username=?)
                    ORDER BY rowid
                    """, (self.role, self.actor))]
            self.json({"actor": self.actor, "role": self.role, "slides": slides,
                       "s3": bool(storage.s3_config()[0]), "desktop": self.server.desktop,
                       "local": bool(storage.allowed_roots()) or self.server.desktop})
            return
        if path == "/api/slide-access":
            self.slide_access(method, query, body)
            return
        if path in {"/api/s3-check", "/api/slide-review"}:
            if self.role != "admin":
                self.json({"error": "Administrator access required."}, 403)
                return
            if method == "POST" and path == "/api/s3-check":
                storage.check_s3(body.get("key"))
                self.audit("s3:read-check", "")
                self.json({"ok": True})
            elif path == "/api/slide-review":
                self.slide_review(method, body)
            else:
                self.json({"error": "Route not found."}, 404)
            return
        if method == "POST" and path == "/api/logout":
            with database(self.server.db) as db:
                db.execute("DELETE FROM sessions WHERE token=?", (accounts.token_hash(self.token),))
            self.json({"ok": True}, headers=self.cookie("", 0))
            return
        if path == "/api/users":
            if self.role != "admin":
                self.json({"error": "Administrator access required."}, 403)
                return
            with database(self.server.db) as db:
                if method == "POST":
                    username, role, active = body.get("username"), body.get("role"), body.get("active")
                    if not isinstance(username, str) or role not in accounts.ROLES or type(active) is not bool:
                        raise ValueError("Invalid account update.")
                    if username == self.actor:
                        raise ValueError("You cannot modify your own administrator account.")
                    db.execute("BEGIN IMMEDIATE")
                    requester = accounts.identity(db, self.token)
                    if not requester or requester["role"] != "admin":
                        self.json({"error": "Administrator access required."}, 403)
                        return
                    row = db.execute("UPDATE users SET role=?,active=? WHERE username=?", (role, active, username))
                    if not row.rowcount:
                        raise ValueError("User not found.")
                    db.execute("DELETE FROM sessions WHERE username=?", (username,))
                    db.execute("INSERT INTO audit (actor,action,slide) VALUES (?,?,?)",
                               (self.actor, f"account:{role}:{'enabled' if active else 'disabled'}", username))
                users = [dict(row) for row in db.execute(
                    "SELECT username,role,active,created FROM users ORDER BY active,username")]
            self.json(users)
            return
        if method == "GET" and path == "/api/audit":
            if self.role != "admin":
                self.json({"error": "Administrator access required."}, 403)
                return
            with database(self.server.db) as db:
                self.json([dict(r) for r in db.execute("SELECT * FROM audit ORDER BY rowid DESC LIMIT 100")])
            return
        if method == "POST" and path == "/api/import":
            self.import_slide(body)
            return
        if method == "POST" and path in {"/api/upload", "/api/s3"}:
            if path == "/api/s3" and self.role != "admin":
                self.json({"error": "Administrator access required."}, 403)
                return
            if not TRANSFER_SLOTS.acquire(blocking=False):
                self.json({"error": "Two transfers are already running. Try again shortly."}, 503)
                return
            try:
                self.ingest(path, query, body)
            finally:
                TRANSFER_SLOTS.release()
            return
        if method == "POST" and path == "/api/pick-slide":
            if self.role != "admin" or not self.server.desktop:
                self.json({"error": "Administrator access required."}, 403)
                return
            selected = pick_windows_file()
            if selected:
                self.import_slide({"path": selected})
            else:
                self.json({"cancelled": True})
            return
        parts = path.strip("/").split("/")
        if len(parts) < 4 or parts[:2] != ["api", "slide"]:
            self.json({"error": "Route not found."}, 404)
            return
        slide_id, action = parts[2:4]
        with database(self.server.db) as db:
            row = db.execute("""
                SELECT * FROM slides WHERE id=? AND (
                    ? = 'admin'
                    OR NOT EXISTS (SELECT 1 FROM restricted_slides WHERE slide=slides.id)
                    OR EXISTS (SELECT 1 FROM slide_grants WHERE slide=slides.id AND username=?)
                )
                """, (slide_id, self.role, self.actor)).fetchone()
            review = db.execute("SELECT reviewer FROM slide_reviews WHERE slide=?", (slide_id,)).fetchone()
        if row is None:
            self.json({"error": "Slide not found."}, 404)
            return
        if method == "GET" and action in {"annotations", "annotations.geojson"}:
            with database(self.server.db) as db:
                notes = [dict(r) for r in db.execute(
                    "SELECT * FROM annotations WHERE slide=? ORDER BY id", (slide_id,))]
            if action == "annotations":
                self.json(notes)
                return
            features = [{"type": "Feature", "id": n["id"],
                         "geometry": {"type": "Polygon", "coordinates": [[
                             [n["x"], n["y"]], [n["x"]+n["w"], n["y"]], [n["x"]+n["w"], n["y"]+n["h"]],
                             [n["x"], n["y"]+n["h"]], [n["x"], n["y"]]]]},
                         "properties": {"label": n["label"], "author": n["actor"], "created": n.get("created")}}
                        for n in notes]
            self.audit("annotations:export", slide_id)
            self.send_data(json.dumps({"type": "FeatureCollection", "features": features}, indent=1).encode(),
                           "application/geo+json",
                           headers={"Content-Disposition": f'attachment; filename="annotations-{slide_id}.geojson"'})
            return
        if method == "POST" and action == "annotations" and len(parts) == 5 and parts[4] == "delete":
            note = body.get("id")
            if type(note) is not int:
                raise ValueError("Select an annotation.")
            with database(self.server.db) as db:
                found = db.execute("SELECT actor FROM annotations WHERE id=? AND slide=?", (note, slide_id)).fetchone()
                if not found:
                    raise ValueError("Annotation not found.")
                if found["actor"] != self.actor and self.role != "admin":
                    self.json({"error": "Only the author or an administrator can delete this annotation."}, 403)
                    return
                db.execute("DELETE FROM annotations WHERE id=?", (note,))
                db.execute("INSERT INTO audit (actor,action,slide) VALUES (?,?,?)",
                           (self.actor, "annotation:deleted", slide_id))
            self.json({"deleted": True})
            return
        with slide_reader(row["path"]) as slide:
            pyramid = levels(slide)
            width, height, _ = pyramid[0]
            mpp = slide_mpp(slide)
            if method == "POST" and action == "open":
                self.audit("open", slide_id)
                self.json({"levels": pyramid, "tile": TILE, "mpp": mpp})
            elif method == "GET" and action == "info":
                self.json(slide_info(slide, row))
            elif method == "GET" and action == "thumbnail":
                self.image(thumbnail(slide), "JPEG", cache=True)
            elif method == "POST" and action == "benchmark":
                if self.role != "admin":
                    self.json({"error": "Administrator access required."}, 403)
                    return
                self.audit("benchmark", slide_id)
                self.json(benchmark_slide(row["path"]))
            elif method == "GET" and action == "tile" and len(parts) == 7:
                level, col, row_index = map(int, parts[4:])
                if not 0 <= level < len(pyramid):
                    raise ValueError("Invalid pyramid level.")
                lw, lh, _ = pyramid[level]
                x, y = col*TILE, row_index*TILE
                if not (0 <= x < lw and 0 <= y < lh):
                    raise ValueError("Invalid tile coordinates.")
                self.image(read_region(slide, level, x, y, min(TILE, lw-x), min(TILE, lh-y)), "JPEG")
            elif method == "POST" and action == "annotations":
                roi = validate_roi(body, width, height)
                label = body.get("label")
                if not isinstance(label, str) or not 1 <= len(label.strip()) <= 120:
                    raise ValueError("Enter a label of 1 to 120 characters.")
                with database(self.server.db) as db:
                    db.execute("INSERT INTO annotations (slide,x,y,w,h,label,actor,created) "
                               "VALUES (?,?,?,?,?,?,?,CURRENT_TIMESTAMP)",
                               (slide_id, *roi, label.strip(), self.actor))
                    db.execute("INSERT INTO audit (actor,action,slide) VALUES (?,?,?)",
                               (self.actor, "annotation:created", slide_id))
                self.json({"saved": True}, 201)
            elif method == "POST" and action in {"process", "export", "measure"}:
                x, y, w, h = validate_roi(body, width, height)
                if action == "export" and self.role == "researcher":
                    self.json({"error": "Export requires clinician or administrator access."}, 403)
                    return
                if action == "export" and review is not None and not review["reviewer"]:
                    self.json({"error": "Record the visual review before exporting this derivative."}, 403)
                    return
                value = body.get("value", 0)
                if type(value) not in (float, int) or not math.isfinite(value) or not 0 <= value <= 255:
                    raise ValueError("Invalid processing value.")
                mode = body.get("mode", "original")
                if not isinstance(mode, str):
                    raise ValueError("Invalid processing mode.")
                if mode == "blur" and value > 20:
                    raise ValueError("Blur radius must be between 0 and 20.")
                if mode == "median" and (value < 1 or value > 15):
                    raise ValueError("Median filter size must be between 1 and 15.")
                if max(w, h) > 2048:
                    raise ValueError("Select an ROI up to 2048 × 2048 pixels at full resolution.")
                original = read_region(slide, 0, x, y, w, h)
                if action == "measure":
                    preset = body.get("stain", "he")
                    if preset not in {"he", "hdab", "custom"}:
                        preset = "he"
                    basis = stain_matrix(preset, body.get("vectors"))
                    started = time.perf_counter()
                    result = analysis.analyze(np.asarray(original), basis, preset=preset, mpp=mpp,
                                              threshold=value, params=analysis_params(body.get("params")))
                    result["elapsed_ms"] = round(1000*(time.perf_counter()-started), 1)
                    result["roi"] = {"x": x, "y": y, "w": w, "h": h}
                    self.audit("analysis", slide_id)
                    self.json(result)
                    return
                image = process(original, mode, value, body.get("stain", "he"), body.get("vectors"), mpp)
                if action == "export":
                    self.audit("export", slide_id)
                self.image(image, "PNG", action == "export")
            else:
                self.json({"error": "Route not found."}, 404)

    def slide_review(self, method, body):
        if method == "GET":
            with database(self.server.db) as db:
                reviews = [dict(row) for row in db.execute(
                    "SELECT slide, reviewer, destination, approval, sha256, reviewed_at FROM slide_reviews ORDER BY rowid DESC")]
            self.json(reviews)
            return
        action, slide = body.get("action"), body.get("slide")
        if not isinstance(slide, str) or action not in ("create", "approve"):
            raise ValueError("Select a slide and a review action.")
        with database(self.server.db) as db:
            row = db.execute("""
                SELECT slides.path, slide_reviews.slide AS derivative, slide_reviews.reviewer
                FROM slides LEFT JOIN slide_reviews ON slide_reviews.slide=slides.id WHERE slides.id=?
                """, (slide,)).fetchone()
        if not row or not row["path"]:
            raise ValueError("Select an imported slide with a source file.")
        if action == "create":
            if row["derivative"]:
                raise ValueError("Select an original slide.")
            if not TRANSFER_SLOTS.acquire(blocking=False):
                self.json({"error": "Try again when the running transfers are complete."}, 503)
                return
            try:
                from deidentify import convert

                output = self.server.db.resolve().parent / "review"
                output.mkdir(exist_ok=True)
                case, dest = convert(Path(row["path"]), output)
                try:
                    with database(self.server.db) as db:
                        db.execute("INSERT INTO slides VALUES (?,?,?)", (case, dest.name, str(dest)))
                        db.execute("INSERT INTO restricted_slides VALUES (?)", (case,))
                        db.execute("INSERT INTO slide_reviews (slide,source,created_by) VALUES (?,?,?)",
                                   (case, slide, self.actor))
                        db.execute("INSERT INTO audit (actor,action,slide) VALUES (?,?,?)",
                                   (self.actor, "review:created", case))
                except sqlite3.Error:
                    dest.unlink(missing_ok=True)
                    raise
            finally:
                TRANSFER_SLOTS.release()
            self.json({"id": case}, 201)
            return
        if not row["derivative"] or row["reviewer"]:
            raise ValueError("Select a derivative awaiting review.")
        destination, approval = body.get("destination"), body.get("approval")
        if body.get("visual_review_complete") is not True or any(
            not isinstance(value, str) or not 1 <= len(value.strip()) <= 160
            for value in (destination, approval)
        ):
            raise ValueError("Confirm visual review and enter the approved destination and reference.")
        with open(row["path"], "rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        with database(self.server.db) as db:
            changed = db.execute("""
                UPDATE slide_reviews SET reviewer=?,destination=?,approval=?,sha256=?,reviewed_at=CURRENT_TIMESTAMP
                WHERE slide=? AND reviewer IS NULL
                """, (self.actor, destination.strip(), approval.strip(), digest, slide))
            if not changed.rowcount:
                raise ValueError("This derivative has already been reviewed.")
            db.execute("INSERT INTO audit (actor,action,slide) VALUES (?,?,?)",
                       (self.actor, "review:approved", slide))
        self.json({"sha256": digest})

    def slide_access(self, method, query, body):
        if self.role != "admin":
            self.json({"error": "Administrator access required."}, 403)
            return
        slide = body.get("slide") if method == "POST" else query.get("slide", [""])[0]
        if not isinstance(slide, str):
            raise ValueError("Select a slide.")
        with database(self.server.db) as db:
            if method == "POST":
                db.execute("BEGIN IMMEDIATE")
                requester = accounts.identity(db, self.token)
                if not requester or requester["role"] != "admin":
                    self.json({"error": "Administrator access required."}, 403)
                    return
            if not db.execute("SELECT 1 FROM slides WHERE id=?", (slide,)).fetchone():
                self.json({"error": "Slide not found."}, 404)
                return
            if db.execute("SELECT 1 FROM slide_reviews WHERE slide=?", (slide,)).fetchone():
                raise ValueError("Review derivatives are available to administrators only.")
            users = [r["username"] for r in db.execute("SELECT username FROM users WHERE role!='admin' ORDER BY username")]
            if method == "POST":
                restricted, selected = body.get("restricted"), body.get("users")
                if type(restricted) is not bool or not isinstance(selected, list) or any(
                    not isinstance(user, str) for user in selected
                ) or not set(selected).issubset(users):
                    raise ValueError("Select valid accounts and an access policy.")
                db.execute("DELETE FROM slide_grants WHERE slide=?", (slide,))
                if restricted:
                    db.execute("INSERT OR IGNORE INTO restricted_slides VALUES (?)", (slide,))
                    db.executemany("INSERT INTO slide_grants VALUES (?,?)",
                                   [(slide, user) for user in sorted(set(selected))])
                else:
                    db.execute("DELETE FROM restricted_slides WHERE slide=?", (slide,))
                db.execute("INSERT INTO audit (actor,action,slide) VALUES (?,?,?)",
                           (self.actor, "access:restricted" if restricted else "access:shared", slide))
            restricted = db.execute("SELECT 1 FROM restricted_slides WHERE slide=?", (slide,)).fetchone()
            granted = [r["username"] for r in db.execute("SELECT username FROM slide_grants WHERE slide=?", (slide,))]
        self.json({"restricted": bool(restricted), "granted": granted, "users": users})

    def import_slide(self, body):
        if self.role != "admin":
            self.json({"error": "Administrator access required."}, 403)
            return
        path = storage.source_path(body.get("path"), self.server.desktop)
        self.register_slide(path, path.name, "import")

    def ingest(self, route, query, body):
        key = body.get("key")
        if route == "/api/s3" and not isinstance(key, str):
            raise ValueError("Enter an S3 object key.")
        raw_name = key.rsplit("/", 1)[-1] if route == "/api/s3" else query.get("name", [""])[0]
        name, suffix = storage.filename(raw_name)
        if suffix == ".mrxs":
            raise ValueError("Multi-file slides must be opened from an approved local folder.")
        dest = self.server.store / (secrets.token_hex(16) + suffix)
        try:
            if route == "/api/upload":
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= self.server.max_bytes:
                    raise ValueError("The file exceeds the configured transfer limit or is empty.")
                storage.copy_exact(self.rfile, dest, length)
            else:
                storage.download(key, dest, self.server.max_bytes)
            self.register_slide(dest, name, "upload" if route == "/api/upload" else "s3-import")
        finally:
            with database(self.server.db) as db:
                registered = db.execute("SELECT 1 FROM slides WHERE path=?", (str(dest),)).fetchone()
            if not registered:
                dest.unlink(missing_ok=True)

    def register_slide(self, path, name, action):
        with slide_reader(str(path)) as slide:
            if slide is not None and slide.level_count == 1 and max(slide.dimensions) > 4096:
                raise ValueError("Large slides must have a native multi-resolution pyramid.")
        with database(self.server.db) as db:
            db.execute("INSERT OR IGNORE INTO slides VALUES (?, ?, ?)",
                       (secrets.token_hex(12), name, str(path)))
            row = db.execute("SELECT id FROM slides WHERE path=?", (str(path),)).fetchone()
            db.execute("INSERT INTO audit (actor,action,slide) VALUES (?,?,?)",
                       (self.actor, action, row["id"]))
        self.json({"id": row["id"]}, 201)


def main():
    parser = argparse.ArgumentParser(description="WSI Workbench server")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    parser.add_argument("--db", type=Path, default=ROOT/"data"/"workbench.sqlite3")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--server-mode", action="store_true")
    parser.add_argument("--reset-admin", help="Reset the admin password to this value")
    args = parser.parse_args()
    if not args.server_mode and args.listen != "127.0.0.1":
        parser.error("Desktop mode only listens on 127.0.0.1.")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    init_db(args.db)
    with database(args.db) as db:
        db.execute("BEGIN IMMEDIATE")
        if args.reset_admin:
            accounts.validate("admin", args.reset_admin)
            admin_user = db.execute("SELECT 1 FROM users WHERE username='admin'").fetchone()
            if admin_user:
                db.execute("UPDATE users SET password=?, active=1 WHERE username='admin'",
                           (accounts.encode(args.reset_admin),))
            else:
                db.execute("INSERT INTO users (username,password,role,active) VALUES ('admin',?,'admin',1)",
                           (accounts.encode(args.reset_admin),))
            print("Administrator password updated.", flush=True)
        elif not db.execute("SELECT 1 FROM users WHERE role='admin' AND active=1").fetchone():
            password = os.environ.get("WSI_ADMIN_PASSWORD")
            secret_path = os.environ.get("WSI_ADMIN_PASSWORD_FILE")
            if secret_path:
                password = Path(secret_path).read_text().strip()
            if not password and args.server_mode:
                parser.error("Set WSI_ADMIN_PASSWORD_FILE for the initial administrator.")
            if not password:
                password = secrets.token_urlsafe(18)
                print(f"Initial account: admin / {password}", flush=True)
            accounts.validate("admin", password)
            db.execute("INSERT OR REPLACE INTO users (username,password,role,active) VALUES (?,?,?,1)",
                       ("admin", accounts.encode(password), "admin"))
        # Public demonstration deployments: read-only style demo accounts on public data.
        demo = os.environ.get("WSI_DEMO", "").lower() in {"1", "true", "yes"}
        demo_password = os.environ.get("WSI_DEMO_PASSWORD", "histology-demo-2026")
        if demo:
            accounts.validate("doctor.demo", demo_password)
            for username, role in DEMO_USERS:
                db.execute("""INSERT INTO users (username,password,role,active) VALUES (?,?,?,1)
                              ON CONFLICT(username) DO UPDATE SET password=excluded.password,
                              role=excluded.role, active=1""",
                           (username, accounts.encode(demo_password), role))
    with ThreadingHTTPServer((args.listen, args.port), Handler) as server:
        server.daemon_threads = True
        server.db = args.db
        server.demo = demo
        server.demo_password = demo_password
        local_origin = f"http://127.0.0.1:{server.server_port}"
        if not args.server_mode and os.environ.get("WSI_PUBLIC_ORIGIN", "").startswith("http://127.0.0.1"):
            os.environ.pop("WSI_PUBLIC_ORIGIN")
        # Hosting platforms announce their public HTTPS address in different variables.
        hosted = (os.environ.get("WSI_PUBLIC_ORIGIN") or os.environ.get("RENDER_EXTERNAL_URL") or
                  (f"https://{os.environ['SPACE_HOST']}" if os.environ.get("SPACE_HOST") else ""))
        server.origin = (hosted if args.server_mode else os.environ.get("WSI_PUBLIC_ORIGIN", local_origin)) or local_origin
        server.origin = server.origin.rstrip("/")
        parsed = urlsplit(server.origin)
        if args.server_mode:
            if parsed.scheme != "https" or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username:
                parser.error("Server mode requires an HTTPS public origin with no path or credentials.")
        elif server.origin != local_origin:
            parser.error("Desktop mode requires its default loopback origin.")
        server.host = parsed.netloc
        server.desktop = not args.server_mode
        server.store = args.db.parent.resolve()/"slides"
        server.store.mkdir(parents=True, exist_ok=True)
        server.max_bytes = int(os.environ.get("WSI_MAX_BYTES", str(4*1024**3)))
        server.dummy_password = accounts.encode(secrets.token_urlsafe(20))
        url = server.origin + "/"
        print(f"WSI Workbench  |  {url}  |  PID {os.getpid()}\n", flush=True)
        print("\nUse public or synthetic data only. Press Ctrl+C to stop.", flush=True)
        if not args.no_browser:
            Timer(.3, webbrowser.open, [url]).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
