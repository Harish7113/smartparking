# app.py — SmartPark Pro v3
# Changes from v2:
#   1. USB webcam: improved reader thread — set backend, cap properties, frame skip
#   2. Admin login: password only (no Google). Student login: Google OAuth only.
#   3. Plate Recognizer API (replaces EasyOCR)
#   4. Students see only their own reservations
#   5. Reservations start as 'pending', admin approves/rejects
#   6. Multi-tab: session cookie stays alive across tabs automatically
#
# Google OAuth setup:
#   pip install authlib requests
#   Create project at https://console.cloud.google.com (free)
#   Enable "Google+ API" → Credentials → OAuth 2.0 Client ID → Web application
#   Authorized redirect URI: http://localhost:5000/google/callback
#   Copy Client ID and Client Secret into GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET below

import cv2, json, os, threading, time, base64, sqlite3, secrets, re, queue
import numpy as np
import requests as http_requests
from flask import (Flask, render_template, jsonify, request,
                   send_from_directory, session, redirect, url_for, make_response)
from datetime import datetime, timedelta
from ultralytics import YOLO
from collections import defaultdict
import qrcode, io
from functools import wraps

try:
    from authlib.integrations.flask_client import OAuth
    OAUTH_AVAILABLE = True
except ImportError:
    OAUTH_AVAILABLE = False
    print("authlib not installed — Google login disabled. pip install authlib requests")

try:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.lib import colors
    from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer,
                                    Table, TableStyle, HRFlowable)
    PDF_AVAILABLE = True
except ImportError:
    PDF_AVAILABLE = False
    print("reportlab not installed — pip install reportlab")

# ─────────────────────── CONFIG ──────────────────────────────
MODEL_PATH       = "yolov8n.pt"
ZONE_PATH        = "data/parking_zone.json"
OUTPUT_DIR       = "output"
REPORTS_DIR      = "reports"
UPLOAD_DIR       = "uploads"
DB_PATH          = "database/parking.db"
CONFIDENCE       = 0.35
VEHICLE_CLASSES  = [1, 2, 3, 5, 7]
NUM_SLOTS        = 4
SECRET_KEY       = secrets.token_hex(24)
NOTIFY_THRESHOLD = 80
FRAME_W, FRAME_H = 640, 360

# ── Admin credentials ─────────────────────────────────────────
ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "harolk123")   # change this!

# ── Google OAuth — paste your credentials here ────────────────
# Get these FREE from https://console.cloud.google.com
# Step-by-step setup in README.md
GOOGLE_CLIENT_ID     = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")

# ── Plate Recognizer API ──────────────────────────────────────
# Free: 2500 calls/month at https://platerecognizer.com
PLATE_RECOGNIZER_TOKEN   = os.getenv("PLATE_RECOGNIZER_TOKEN", "")
PLATE_RECOGNIZER_URL     = "https://api.platerecognizer.com/v1/plate-reader/"
PLATE_RECOGNIZER_REGIONS = ["in"]   # "in"=India, "us"=USA, "gb"=UK
LPR_EVERY_N_FRAMES       = 5    # check every 5 frames per vehicle (was 20 — too infrequent)

CLASS_INFO = {
    1: {"name": "Bicycle",    "color": (0, 255, 0),   "group": "two_wheeler"},
    3: {"name": "Motorcycle", "color": (0, 200, 50),  "group": "two_wheeler"},
    2: {"name": "Car",        "color": (255, 120, 0), "group": "four_wheeler"},
    5: {"name": "Bus",        "color": (255, 0, 120), "group": "four_wheeler"},
    7: {"name": "Truck",      "color": (180, 0, 255), "group": "four_wheeler"},
}
OUTSIDE_COLOR = (90, 90, 90)

SLOT_CONFIG = {
    0: {"name": "Block A", "max_cars": 50, "max_bikes": 300, "area": 625.0},
    1: {"name": "Block B", "max_cars": 50, "max_bikes": 300, "area": 625.0},
    2: {"name": "Block C", "max_cars": 50, "max_bikes": 325, "area": 625.0},
    3: {"name": "Block D", "max_cars": 50, "max_bikes": 325, "area": 625.0},
}

for d in [OUTPUT_DIR, REPORTS_DIR, UPLOAD_DIR, "database", "data", "static/icons"]:
    os.makedirs(d, exist_ok=True)

# ─────────────────────── FLASK + OAUTH ───────────────────────
app = Flask(__name__)
app.secret_key = SECRET_KEY
app.permanent_session_lifetime = timedelta(hours=8)

oauth = None
if OAUTH_AVAILABLE and GOOGLE_CLIENT_ID != "YOUR_GOOGLE_CLIENT_ID_HERE":
    oauth = OAuth(app)
    oauth.register(
        name="google",
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )

# ─────────────────────── DATABASE ────────────────────────────
def _hash(pw):
    import hashlib
    return hashlib.sha256(pw.encode()).hexdigest()

def init_db():
    con = sqlite3.connect(DB_PATH)
    c = con.cursor()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS google_users (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        google_id   TEXT UNIQUE NOT NULL,
        email       TEXT NOT NULL,
        name        TEXT DEFAULT '',
        picture     TEXT DEFAULT '',
        created_at  TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS detections (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        ts        TEXT NOT NULL,
        hour      INTEGER NOT NULL,
        slot_id   INTEGER NOT NULL,
        slot_name TEXT NOT NULL,
        two_zone  INTEGER DEFAULT 0,
        four_zone INTEGER DEFAULT 0,
        total     INTEGER DEFAULT 0,
        plates    TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS plates (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        ts         TEXT NOT NULL,
        slot_id    INTEGER NOT NULL,
        plate      TEXT NOT NULL,
        confidence REAL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS reservations (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        qr_code       TEXT UNIQUE NOT NULL,
        slot_id       INTEGER NOT NULL,
        slot_name     TEXT NOT NULL,
        student_user  TEXT DEFAULT '',
        name          TEXT NOT NULL,
        vehicle_no    TEXT NOT NULL,
        date          TEXT NOT NULL,
        start_time    TEXT NOT NULL,
        end_time      TEXT NOT NULL,
        status        TEXT DEFAULT 'pending',
        created_at    TEXT NOT NULL,
        reviewed_at   TEXT DEFAULT '',
        reviewed_by   TEXT DEFAULT '',
        reject_reason TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS hourly_stats (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        date      TEXT NOT NULL,
        hour      INTEGER NOT NULL,
        slot_id   INTEGER NOT NULL,
        avg_two   REAL DEFAULT 0,
        avg_four  REAL DEFAULT 0,
        avg_total REAL DEFAULT 0,
        samples   INTEGER DEFAULT 0
    );
    """)
    con.commit(); con.close()

init_db()

def get_db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def upsert_google_user(google_id, email, name, picture):
    """Insert or update a Google-authenticated user. Returns the row."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    con = get_db()
    row = con.execute("SELECT * FROM google_users WHERE google_id=?", (google_id,)).fetchone()
    if row:
        con.execute("UPDATE google_users SET email=?,name=?,picture=? WHERE google_id=?",
                    (email, name, picture, google_id))
    else:
        con.execute("INSERT INTO google_users (google_id,email,name,picture,created_at) VALUES (?,?,?,?,?)",
                    (google_id, email, name, picture, now))
    con.commit()
    row = con.execute("SELECT * FROM google_users WHERE google_id=?", (google_id,)).fetchone()
    con.close()
    return dict(row)

def log_detection(slot_id, two_zone, four_zone, plates_list):
    now = datetime.now(); ts = now.strftime("%Y-%m-%d %H:%M:%S"); hour = now.hour
    total = two_zone + four_zone
    try:
        con = get_db()
        con.execute("INSERT INTO detections (ts,hour,slot_id,slot_name,two_zone,four_zone,total,plates) VALUES (?,?,?,?,?,?,?,?)",
                    (ts, hour, slot_id, SLOT_CONFIG[slot_id]["name"], two_zone, four_zone, total, ",".join(plates_list)))
        date_str = now.strftime("%Y-%m-%d")
        row = con.execute("SELECT id,avg_two,avg_four,avg_total,samples FROM hourly_stats WHERE date=? AND hour=? AND slot_id=?",
                          (date_str, hour, slot_id)).fetchone()
        if row:
            n = row["samples"] + 1
            con.execute("UPDATE hourly_stats SET avg_two=?,avg_four=?,avg_total=?,samples=? WHERE id=?",
                        (((row["avg_two"]*row["samples"])+two_zone)/n,
                         ((row["avg_four"]*row["samples"])+four_zone)/n,
                         ((row["avg_total"]*row["samples"])+total)/n, n, row["id"]))
        else:
            con.execute("INSERT INTO hourly_stats (date,hour,slot_id,avg_two,avg_four,avg_total,samples) VALUES (?,?,?,?,?,?,1)",
                        (date_str, hour, slot_id, two_zone, four_zone, total))
        con.commit(); con.close()
    except Exception as e:
        print(f"DB log error: {e}")

def log_plate(slot_id, plate, conf):
    try:
        con = get_db()
        con.execute("INSERT INTO plates (ts,slot_id,plate,confidence) VALUES (?,?,?,?)",
                    (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), slot_id, plate, conf))
        con.commit(); con.close()
    except Exception as e:
        print(f"Plate log error: {e}")

# ─────────────────────── MODEL ───────────────────────────────
_model = None; _model_lock = threading.Lock()

def get_model():
    global _model
    with _model_lock:
        if _model is None:
            print("Loading YOLOv8 model…")
            _model = YOLO(MODEL_PATH)
    return _model

# ─────────────────────── ZONE HELPERS ────────────────────────
def load_zone_for_slot(slot_idx):
    per  = f"data/parking_zone_slot{slot_idx}.json"
    path = per if os.path.exists(per) else ZONE_PATH
    if not os.path.exists(path):
        return np.array([[0,0],[FRAME_W,0],[FRAME_W,FRAME_H],[0,FRAME_H]], dtype=np.int32)
    with open(path) as f:
        data = json.load(f)
    pts = data.get("zone_points", [])
    if len(pts) < 3:
        return np.array([[0,0],[FRAME_W,0],[FRAME_W,FRAME_H],[0,FRAME_H]], dtype=np.int32)
    orig_w = data.get("frame_width", None); orig_h = data.get("frame_height", None)
    if orig_w is None or orig_h is None:
        xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
        orig_w = max(xs) if max(xs) > FRAME_W else FRAME_W
        orig_h = max(ys) if max(ys) > FRAME_H else FRAME_H
    sx = FRAME_W / orig_w; sy = FRAME_H / orig_h
    return np.array([[int(p[0]*sx), int(p[1]*sy)] for p in pts], dtype=np.int32)

def point_in_zone(cx, cy, poly):
    if poly is None: return True
    return cv2.pointPolygonTest(poly, (cx, cy), False) >= 0

def draw_zone_overlay(frame, poly, label="PARKING ZONE"):
    if poly is None: return frame
    overlay = frame.copy()
    cv2.fillPoly(overlay, [poly], (0, 80, 200))
    cv2.addWeighted(overlay, 0.15, frame, 0.85, 0, frame)
    cv2.polylines(frame, [poly], isClosed=True, color=(0,255,100), thickness=2)
    tlx, tly = poly[:,0].min(), poly[:,1].min()
    cv2.putText(frame, label, (tlx, max(tly-8,16)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0,255,100), 2)
    return frame

# ─────────────────────── PLATE RECOGNIZER API ────────────────
LPR_COOLDOWN = {}   # key: "slot:grid_x:grid_y:plate" -> timestamp

def _upscale_roi(roi, min_width=400):
    """
    Upscale a vehicle crop so the plate region is large enough for the API.
    Plate Recognizer needs the plate to be at least ~130px wide to read reliably.
    At 640x360 processing resolution, distant vehicles can be as small as 80-100px
    wide — their plates are only ~20-25px. Upscaling before sending is critical.
    Uses Lanczos interpolation (sharpest for text).
    """
    h, w = roi.shape[:2]
    if w < min_width:
        scale = min_width / w
        roi = cv2.resize(roi, (int(w * scale), int(h * scale)),
                         interpolation=cv2.INTER_LANCZOS4)
    return roi

def try_read_plate_api(frame, x1, y1, x2, y2, slot_idx):
    """
    Improved Plate Recognizer API call with 5 key fixes:

    1. Upscales every crop to min 400px wide before sending (was sending tiny crops)
    2. Tries a tight crop first, then retries with a wider context window if no result
       (catches plates that sit just outside the YOLO bounding box — e.g. front bumpers)
    3. Score threshold lowered 0.5 → 0.3 (API is well-calibrated; 0.3 is reliable)
    4. Min plate length lowered 4 → 3 chars
    5. Per-vehicle position cooldown so two different vehicles side-by-side each
       get their own independent cooldown (old code used one shared key per slot)
    """
    if PLATE_RECOGNIZER_TOKEN == "YOUR_TOKEN_HERE":
        return None

    fh, fw = frame.shape[:2]

    # ── Crop 1: tight — vehicle box + 25% vertical padding ──────────────────
    pad_y = int((y2 - y1) * 0.25)
    t_y1 = max(0, y1 - pad_y);  t_y2 = min(fh, y2 + pad_y)
    t_x1 = max(0, x1 - 8);      t_x2 = min(fw, x2 + 8)
    crop_tight = frame[t_y1:t_y2, t_x1:t_x2]

    # ── Crop 2: wide — 60% extra context (catches front/rear bumper plates) ──
    pad_big = int(max(y2 - y1, x2 - x1) * 0.6)
    w_y1 = max(0, y1 - pad_big);  w_y2 = min(fh, y2 + pad_big)
    w_x1 = max(0, x1 - pad_big);  w_x2 = min(fw, x2 + pad_big)
    crop_wide = frame[w_y1:w_y2, w_x1:w_x2]

    for crop in [crop_tight, crop_wide]:
        if crop.size == 0:
            continue

        # Upscale small crops before sending — this is the biggest improvement
        crop = _upscale_roi(crop, min_width=400)

        ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 95])
        if not ok:
            continue

        try:
            resp = http_requests.post(
                PLATE_RECOGNIZER_URL,
                files={"upload": ("crop.jpg", buf.tobytes(), "image/jpeg")},
                data={"regions": PLATE_RECOGNIZER_REGIONS},
                headers={"Authorization": f"Token {PLATE_RECOGNIZER_TOKEN}"},
                timeout=5,
            )
        except http_requests.exceptions.Timeout:
            continue
        except Exception:
            continue

        if resp.status_code not in (200, 201):
            continue

        results = resp.json().get("results", [])
        if not results:
            continue

        # Use combined plate score + detection score for best candidate
        best = max(results, key=lambda r: r.get("score", 0) + r.get("dscore", 0))
        plate = re.sub(r'[^A-Z0-9]', '', best.get("plate", "").upper())
        score = best.get("score", 0)

        if len(plate) < 3 or score < 0.3:   # lowered from 4 chars / 0.5 score
            continue

        # Per-vehicle cooldown keyed on bounding-box grid cell + plate text
        # Dividing by 30 means vehicles must move >30px before getting a new cooldown
        cx_g = (x1 + x2) // 2 // 30
        cy_g = (y1 + y2) // 2 // 30
        cool_key = f"{slot_idx}:{cx_g}:{cy_g}:{plate}"
        now = time.time()
        if now - LPR_COOLDOWN.get(cool_key, 0) < 15:
            return None   # same vehicle+plate seen recently — skip

        LPR_COOLDOWN[cool_key] = now
        log_plate(slot_idx, plate, score)
        return plate

    return None

# ─────────────────────── SLOT STATE ──────────────────────────
def make_slot_state():
    return {
        "running": False, "source": None, "source_type": None,
        "frame_b64": None, "fps": 0.0,
        "counts_zone":  {"two_wheeler": 0, "four_wheeler": 0},
        "counts_class": {k: 0 for k in CLASS_INFO},
        "counts_frame": {k: 0 for k in CLASS_INFO},
        "history": [], "zone_poly": None, "detected_plates": [],
        "lock": threading.Lock(), "stop_event": threading.Event(),
        "thread": None, "reader_thread": None,
        "frame_queue": queue.Queue(maxsize=2),
        "_log_counter": 0, "_lpr_counter": 0,
    }

slots = [make_slot_state() for _ in range(NUM_SLOTS)]
notif_state = {sid: {"sent_80": False, "sent_full": False} for sid in range(NUM_SLOTS)}
notif_queue = []; notif_lock = threading.Lock()

def push_notif(title, body):
    with notif_lock:
        notif_queue.append({"title": title, "body": body,
                            "ts": datetime.now().strftime("%H:%M:%S"), "id": secrets.token_hex(4)})
        if len(notif_queue) > 50: notif_queue.pop(0)

# ─────────────────────── FRAME PROCESSOR ─────────────────────
def process_frame_for_slot(frame, slot_idx):
    mdl  = get_model(); slot = slots[slot_idx]; poly = slot["zone_poly"]
    results = mdl(frame, conf=CONFIDENCE, classes=VEHICLE_CLASSES, verbose=False)
    cz = {k: 0 for k in CLASS_INFO}; cz["two_wheeler"] = cz["four_wheeler"] = 0
    cf = {k: 0 for k in CLASS_INFO}; new_plates = []

    for result in results:
        for box in result.boxes:
            cls_id = int(box.cls[0]); conf = float(box.conf[0])
            if cls_id not in CLASS_INFO: continue
            x1, y1, x2, y2 = map(int, box.xyxy[0]); cx, cy = (x1+x2)//2, (y1+y2)//2
            in_zone = point_in_zone(cx, cy, poly)
            cf[cls_id] += 1
            if in_zone: cz[cls_id] += 1; cz[CLASS_INFO[cls_id]["group"]] += 1
            color = CLASS_INFO[cls_id]["color"] if in_zone else OUTSIDE_COLOR
            lbl = f"{CLASS_INFO[cls_id]['name']} {conf:.0%}"
            cv2.rectangle(frame,(x1,y1),(x2,y2),color,2)
            (lw,lh),_ = cv2.getTextSize(lbl,cv2.FONT_HERSHEY_SIMPLEX,0.45,1)
            cv2.rectangle(frame,(x1,y1-lh-6),(x1+lw+4,y1),color,-1)
            cv2.putText(frame,lbl,(x1+2,y1-3),cv2.FONT_HERSHEY_SIMPLEX,0.45,(0,0,0),1)
            cv2.circle(frame,(cx,cy),3,color,-1)
            if not in_zone:
                cv2.putText(frame,"outside",(x1+2,y2-4),cv2.FONT_HERSHEY_SIMPLEX,0.3,(140,140,140),1)
            # LPR — extended to motorcycles (3) and buses (5), not just cars (2) and trucks (7)
            # Per-vehicle counter keyed on position so each vehicle tracked independently
            if in_zone and cls_id in [2, 3, 5, 7]:
                vkey = f"{slot_idx}:{cx//20}:{cy//20}"
                slot.setdefault("_lpr_vcounters", {})
                slot["_lpr_vcounters"][vkey] = slot["_lpr_vcounters"].get(vkey, 0) + 1
                if slot["_lpr_vcounters"][vkey] % LPR_EVERY_N_FRAMES == 0:
                    plate = try_read_plate_api(frame, x1, y1, x2, y2, slot_idx)
                    if plate:
                        new_plates.append(plate)
                        cv2.putText(frame, plate, (x1, y2+16),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)

    h, w = frame.shape[:2]; cv2.rectangle(frame,(0,0),(w,26),(0,0,0),-1)
    two_z, four_z = cz["two_wheeler"], cz["four_wheeler"]
    cv2.putText(frame,SLOT_CONFIG[slot_idx]["name"],(6,18),cv2.FONT_HERSHEY_SIMPLEX,0.5,(0,255,100),1)
    cv2.putText(frame,f"2W:{two_z}  4W:{four_z}  T:{two_z+four_z}",(w-165,18),cv2.FONT_HERSHEY_SIMPLEX,0.42,(255,255,255),1)
    frame = draw_zone_overlay(frame, poly, f"ZONE {chr(65+slot_idx)}")

    with slot["lock"]:
        slot["counts_zone"] = cz; slot["counts_class"] = {k: cz[k] for k in CLASS_INFO}
        slot["counts_frame"] = cf
        slot["history"].append({"time": datetime.now().strftime("%H:%M:%S"), "two": two_z, "four": four_z})
        if len(slot["history"]) > 60: slot["history"].pop(0)
        if new_plates: slot["detected_plates"] = (slot["detected_plates"] + new_plates)[-20:]

    slot["_log_counter"] = slot.get("_log_counter",0) + 1
    if slot["_log_counter"] % 30 == 0: log_detection(slot_idx, two_z, four_z, new_plates)

    cfg = SLOT_CONFIG[slot_idx]; car_pct = (four_z/cfg["max_cars"]*100) if cfg["max_cars"] else 0
    ns = notif_state[slot_idx]
    if car_pct >= 100 and not ns["sent_full"]:
        push_notif(f"🚨 {cfg['name']} FULL", f"Car parking full ({four_z}/{cfg['max_cars']})"); ns["sent_full"]=True
    elif car_pct >= NOTIFY_THRESHOLD and not ns["sent_80"]:
        push_notif(f"⚠️ {cfg['name']} at {car_pct:.0f}%", f"{four_z}/{cfg['max_cars']} car slots used!"); ns["sent_80"]=True
    if car_pct < NOTIFY_THRESHOLD: ns["sent_80"] = ns["sent_full"] = False
    return frame

def encode_frame(frame):
    _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 78])
    return base64.b64encode(buf).decode("utf-8")

# ════════════════════════════════════════════════════════════
#  USB WEBCAM FIX — dedicated reader thread with frame drop
# ════════════════════════════════════════════════════════════
def _reader_thread_fn(slot_idx, cap, src_is_webcam):
    """
    Reads raw frames in a tight loop independently of the processing thread.
    For webcams: always drops stale frames so the consumer always gets the
    most recent frame — this is what prevents the 'stuck' / frozen feed.
    For video files: preserves every frame (no drop).
    """
    slot = slots[slot_idx]; q = slot["frame_queue"]
    while not slot["stop_event"].is_set():
        ret, frame = cap.read()
        if not ret:
            if not src_is_webcam:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0); continue
            break
        frame = cv2.resize(frame, (FRAME_W, FRAME_H))
        if src_is_webcam:
            # Drop any waiting stale frame before adding the new one
            try: q.get_nowait()
            except queue.Empty: pass
        try: q.put_nowait(frame)
        except queue.Full: pass
    try: q.put_nowait(None)   # sentinel — signals end of stream
    except queue.Full: pass

def capture_loop(slot_idx, source):
    slot = slots[slot_idx]; slot["stop_event"].clear()
    # Drain leftover frames from previous run
    while not slot["frame_queue"].empty():
        try: slot["frame_queue"].get_nowait()
        except queue.Empty: break

    src_is_webcam = str(source).isdigit()
    src = int(source) if src_is_webcam else source

    # ── USB webcam: choose the right backend ──────────────────
    if src_is_webcam:
        # Try platform-specific backends in order; they connect faster
        # and respect CAP_PROP_BUFFERSIZE properly
        for backend in [cv2.CAP_DSHOW,   # Windows DirectShow  (fastest on Windows)
                        cv2.CAP_V4L2,    # Linux V4L2
                        cv2.CAP_ANY]:    # fallback
            cap = cv2.VideoCapture(src, backend)
            if cap.isOpened():
                break
        if not cap.isOpened():
            cap = cv2.VideoCapture(src)  # last resort with no backend hint
    else:
        cap = cv2.VideoCapture(src)

    if not cap.isOpened():
        print(f"Slot {slot_idx}: Cannot open {source}")
        with slot["lock"]: slot["running"] = False
        return

    if src_is_webcam:
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)    # keep OS buffer at 1 frame
        cap.set(cv2.CAP_PROP_FPS, 30)           # request 30 FPS from driver
        cap.set(cv2.CAP_PROP_FRAME_WIDTH,  1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT,  720)
        # Grab a few dummy frames to let the camera warm up
        for _ in range(3): cap.grab()

    print(f"Slot {slot_idx}: Started — {source}")
    rt = threading.Thread(target=_reader_thread_fn, args=(slot_idx, cap, src_is_webcam), daemon=True)
    rt.start()
    with slot["lock"]: slot["reader_thread"] = rt

    prev = time.time()
    while not slot["stop_event"].is_set():
        try: frame = slot["frame_queue"].get(timeout=2.0)
        except queue.Empty: continue
        if frame is None: break
        annotated = process_frame_for_slot(frame, slot_idx)
        cur = time.time(); fps = 1.0 / (cur - prev + 1e-6); prev = cur
        b64 = encode_frame(annotated)
        with slot["lock"]: slot["fps"] = round(fps,1); slot["frame_b64"] = b64

    cap.release()
    with slot["lock"]: slot["running"] = False
    print(f"Slot {slot_idx}: Stopped.")

# ─────────────────────── AUTH DECORATORS ─────────────────────
def login_required(f):
    @wraps(f)
    def d(*a, **kw):
        if not session.get("logged_in"): return redirect(url_for("admin_login_page"))
        return f(*a, **kw)
    return d

def admin_required(f):
    @wraps(f)
    def d(*a, **kw):
        if not session.get("logged_in"): return redirect(url_for("admin_login_page"))
        if session.get("role") != "admin": return jsonify({"error": "Admin only"}), 403
        return f(*a, **kw)
    return d

def student_required(f):
    @wraps(f)
    def d(*a, **kw):
        if not session.get("logged_in"): return redirect(url_for("student_login_page"))
        if session.get("role") not in ("student", "admin"):
            return redirect(url_for("student_login_page"))
        return f(*a, **kw)
    return d

# ════════════════════════════════════════════════════════════
#  ROUTES
# ════════════════════════════════════════════════════════════

# ── ADMIN LOGIN (password only — no Google) ───────────────────
@app.route("/login", methods=["GET", "POST"])
def admin_login_page():
    # Already logged in as admin → go to dashboard
    if session.get("logged_in") and session.get("role") == "admin":
        return redirect(url_for("dashboard"))
    # Already logged in as student → redirect to student portal
    if session.get("logged_in") and session.get("role") == "student":
        return redirect(url_for("student_dashboard"))

    error = None
    if request.method == "POST":
        u = request.form.get("username", "").strip()
        p = request.form.get("password", "")
        # STRICT: only exact admin credentials accepted here
        if u == ADMIN_USERNAME and p == ADMIN_PASSWORD:
            session.permanent = True
            session["logged_in"] = True
            session["username"]  = ADMIN_USERNAME
            session["role"]      = "admin"
            session["name"]      = "Administrator"
            return redirect(url_for("dashboard"))
        error = "Invalid credentials"   # do NOT hint whether user or password is wrong
    return render_template("admin_login.html", error=error)

# ── STUDENT LOGIN (Google OAuth only) ────────────────────────
@app.route("/student-login")
def student_login_page():
    if session.get("logged_in") and session.get("role") == "student":
        return redirect(url_for("student_dashboard"))
    if session.get("logged_in") and session.get("role") == "admin":
        return redirect(url_for("dashboard"))
    google_configured = (oauth is not None)
    return render_template("student_login.html", google_configured=google_configured)

@app.route("/google/login")
def google_login():
    if oauth is None:
        return redirect(url_for("student_login_page") + "?error=oauth_not_configured")
    redirect_uri = url_for("google_callback", _external=True)
    return oauth.google.authorize_redirect(redirect_uri)

@app.route("/google/callback")
def google_callback():
    if oauth is None:
        return redirect(url_for("student_login_page"))
    try:
        token = oauth.google.authorize_access_token()
        userinfo = token.get("userinfo") or oauth.google.userinfo()
        google_id = userinfo["sub"]
        email     = userinfo.get("email", "")
        name      = userinfo.get("name", email)
        picture   = userinfo.get("picture", "")

        user = upsert_google_user(google_id, email, name, picture)
        session.permanent = True
        session["logged_in"]  = True
        session["role"]       = "student"
        session["username"]   = f"g:{google_id}"   # prefixed to avoid collision
        session["name"]       = name
        session["email"]      = email
        session["picture"]    = picture
        return redirect(url_for("student_dashboard"))
    except Exception as e:
        print(f"Google OAuth error: {e}")
        return redirect(url_for("student_login_page") + "?error=oauth_failed")

@app.route("/logout")
def logout():
    session.clear()
    # Redirect to whichever login page makes sense
    return redirect(url_for("admin_login_page"))

# ── ADMIN DASHBOARD ───────────────────────────────────────────
@app.route("/")
@login_required
def dashboard():
    if session.get("role") != "admin":
        return redirect(url_for("student_dashboard"))
    return render_template("index.html", username=session.get("name","Admin"))

# ── STUDENT DASHBOARD ─────────────────────────────────────────
@app.route("/student")
@student_required
def student_dashboard():
    if session.get("role") == "admin":
        return redirect(url_for("dashboard"))
    return render_template("student.html",
                           username=session.get("name","Student"),
                           email=session.get("email",""),
                           picture=session.get("picture",""))

# ── SLOT CONTROL (admin only) ─────────────────────────────────
@app.route("/api/slot/<int:sid>/start", methods=["POST"])
@admin_required
def start_slot(sid):
    if not (0<=sid<NUM_SLOTS): return jsonify({"error":"Invalid slot"}),400
    slot=slots[sid]
    with slot["lock"]:
        if slot["running"]: return jsonify({"status":"already_running"})
    data=request.get_json(force=True); source=data.get("source","0"); source_type=data.get("source_type","video")
    slot["zone_poly"]=load_zone_for_slot(sid); slot["stop_event"].clear()
    t=threading.Thread(target=capture_loop,args=(sid,source),daemon=True); t.start()
    with slot["lock"]: slot["running"]=True; slot["source"]=source; slot["source_type"]=source_type; slot["thread"]=t
    return jsonify({"status":"started","slot":sid})

@app.route("/api/slot/<int:sid>/stop", methods=["POST"])
@admin_required
def stop_slot(sid):
    if not (0<=sid<NUM_SLOTS): return jsonify({"error":"Invalid slot"}),400
    slots[sid]["stop_event"].set()
    with slots[sid]["lock"]: slots[sid]["running"]=False; slots[sid]["frame_b64"]=None
    return jsonify({"status":"stopped","slot":sid})

@app.route("/api/stop_all", methods=["POST"])
@admin_required
def stop_all():
    for sid in range(NUM_SLOTS):
        slots[sid]["stop_event"].set()
        with slots[sid]["lock"]: slots[sid]["running"]=False; slots[sid]["frame_b64"]=None
    return jsonify({"status":"all_stopped"})

@app.route("/api/slot/<int:sid>/frame")
@admin_required
def get_slot_frame(sid):
    if not (0<=sid<NUM_SLOTS): return jsonify({"frame":None})
    with slots[sid]["lock"]: b64=slots[sid].get("frame_b64")
    return jsonify({"frame":b64})

@app.route("/api/slot/<int:sid>/status")
@admin_required
def get_slot_status(sid):
    if not (0<=sid<NUM_SLOTS): return jsonify({"error":"Invalid slot"}),400
    slot=slots[sid]; cfg=SLOT_CONFIG[sid]
    with slot["lock"]:
        cz=slot["counts_zone"].copy(); cc=slot["counts_class"].copy(); cf=slot["counts_frame"].copy()
        fps=slot["fps"]; running=slot["running"]; history=slot["history"][-20:]
        stype=slot["source_type"]; plates=list(slot["detected_plates"])
    two_z=cz.get("two_wheeler",0); four_z=cz.get("four_wheeler",0)
    return jsonify({
        "slot":sid,"name":cfg["name"],"running":running,"source_type":stype,"fps":fps,
        "two_zone":two_z,"four_zone":four_z,"total_zone":two_z+four_z,
        "two_frame":sum(cf.get(c,0) for c in [1,3]),"four_frame":sum(cf.get(c,0) for c in [2,5,7]),
        "car_pct":min(100,round(four_z/cfg["max_cars"]*100,1)) if cfg["max_cars"] else 0,
        "bike_pct":min(100,round(two_z/cfg["max_bikes"]*100,1)) if cfg["max_bikes"] else 0,
        "avail_cars":max(0,cfg["max_cars"]-four_z),"avail_bikes":max(0,cfg["max_bikes"]-two_z),
        "max_cars":cfg["max_cars"],"max_bikes":cfg["max_bikes"],
        "breakdown":[{"name":CLASS_INFO[k]["name"],"in_zone":cc.get(k,0),"in_frame":cf.get(k,0)} for k in CLASS_INFO],
        "history":history,"plates":plates[-8:],"timestamp":datetime.now().strftime("%H:%M:%S"),
    })

@app.route("/api/all_status")
@admin_required
def all_status():
    all_data=[]; cum_two=cum_four=0; chm={}
    for sid in range(NUM_SLOTS):
        slot=slots[sid]; cfg=SLOT_CONFIG[sid]
        with slot["lock"]: cz=slot["counts_zone"].copy(); running=slot["running"]; history=slot["history"][-20:]
        two_z=cz.get("two_wheeler",0); four_z=cz.get("four_wheeler",0)
        cum_two+=two_z; cum_four+=four_z
        for h in history:
            t=h["time"]
            if t not in chm: chm[t]={"time":t,"two":0,"four":0}
            chm[t]["two"]+=h["two"]; chm[t]["four"]+=h["four"]
        all_data.append({"slot":sid,"name":cfg["name"],"running":running,"two":two_z,"four":four_z,"total":two_z+four_z})
    tmc=sum(SLOT_CONFIG[s]["max_cars"] for s in SLOT_CONFIG); tmb=sum(SLOT_CONFIG[s]["max_bikes"] for s in SLOT_CONFIG)
    return jsonify({
        "slots":all_data,"cum_two":cum_two,"cum_four":cum_four,"cum_total":cum_two+cum_four,
        "cum_car_pct":min(100,round(cum_four/tmc*100,1)) if tmc else 0,
        "cum_bike_pct":min(100,round(cum_two/tmb*100,1)) if tmb else 0,
        "cum_avail_cars":max(0,tmc-cum_four),"cum_avail_bikes":max(0,tmb-cum_two),
        "total_max_cars":tmc,"total_max_bikes":tmb,
        "cum_history":sorted(chm.values(),key=lambda x:x["time"])[-20:],
        "timestamp":datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "active_slots":sum(1 for s in all_data if s["running"]),
    })

# ── SLOT AVAILABILITY (both roles — students see this) ────────
@app.route("/api/slot_availability")
@login_required
def slot_availability():
    rows=[]
    for sid,cfg in SLOT_CONFIG.items():
        slot=slots[sid]
        with slot["lock"]: cz=slot["counts_zone"].copy()
        four_z=cz.get("four_wheeler",0)
        rows.append({"slot_id":sid,"name":cfg["name"],"max_cars":cfg["max_cars"],
                     "used_cars":four_z,"avail_cars":max(0,cfg["max_cars"]-four_z)})
    return jsonify({"slots":rows})

# ── UPLOAD & SNAPSHOT (admin) ─────────────────────────────────
@app.route("/api/slot/<int:sid>/upload", methods=["POST"])
@admin_required
def upload_video(sid):
    if "video" not in request.files: return jsonify({"error":"No file"}),400
    f=request.files["video"]; ext=os.path.splitext(f.filename)[1].lower()
    if ext not in [".mp4",".avi",".mov",".mkv",".webm"]: return jsonify({"error":"Unsupported"}),400
    name=f"slot{sid}_{datetime.now().strftime('%Y%m%d_%H%M%S')}{ext}"; path=os.path.join(UPLOAD_DIR,name); f.save(path)
    return jsonify({"status":"uploaded","path":path,"filename":name})

@app.route("/api/slot/<int:sid>/snapshot", methods=["POST"])
@admin_required
def snapshot_slot(sid):
    with slots[sid]["lock"]: b64=slots[sid].get("frame_b64")
    if not b64: return jsonify({"error":"No frame"}),400
    fname=f"slot{sid}_snap_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
    with open(os.path.join(OUTPUT_DIR,fname),"wb") as fout: fout.write(base64.b64decode(b64))
    return jsonify({"status":"saved","file":fname})

# ── NOTIFICATIONS (admin) ─────────────────────────────────────
@app.route("/api/notifications")
@admin_required
def get_notifications():
    with notif_lock: items=list(notif_queue)
    return jsonify({"notifications":items})

@app.route("/api/notifications/clear", methods=["POST"])
@admin_required
def clear_notifications():
    with notif_lock: notif_queue.clear()
    return jsonify({"status":"cleared"})

# ── LICENSE PLATES (admin) ────────────────────────────────────
@app.route("/api/plates")
@admin_required
def get_plates():
    limit=request.args.get("limit",50,type=int); slot_filter=request.args.get("slot",None,type=int)
    try:
        con=get_db()
        if slot_filter is not None:
            rows=con.execute("SELECT ts,slot_id,plate,confidence FROM plates WHERE slot_id=? ORDER BY ts DESC LIMIT ?",(slot_filter,limit)).fetchall()
        else:
            rows=con.execute("SELECT ts,slot_id,plate,confidence FROM plates ORDER BY ts DESC LIMIT ?",(limit,)).fetchall()
        con.close(); return jsonify({"plates":[dict(r) for r in rows]})
    except Exception as e: return jsonify({"error":str(e)}),500

# ── PEAK HOURS (admin) ────────────────────────────────────────
@app.route("/api/peak_hours")
@admin_required
def peak_hours():
    days=request.args.get("days",7,type=int)
    try:
        con=get_db(); since=(datetime.now()-timedelta(days=days)).strftime("%Y-%m-%d")
        rows=con.execute("""
            SELECT hour,slot_id,AVG(avg_two) as avg_two,AVG(avg_four) as avg_four,
                   AVG(avg_total) as avg_total,SUM(samples) as samples
            FROM hourly_stats WHERE date>=? GROUP BY hour,slot_id ORDER BY hour,slot_id""",(since,)).fetchall()
        con.close()
        by_hour=defaultdict(lambda:{"hour":0,"avg_two":0,"avg_four":0,"avg_total":0,"slots":{}})
        for r in rows:
            h=r["hour"]; by_hour[h]["hour"]=h; by_hour[h]["avg_two"]+=r["avg_two"]
            by_hour[h]["avg_four"]+=r["avg_four"]; by_hour[h]["avg_total"]+=r["avg_total"]
            by_hour[h]["slots"][str(r["slot_id"])]=round(r["avg_total"],1)
        hourly=sorted(by_hour.values(),key=lambda x:x["hour"])
        peak=max(hourly,key=lambda x:x["avg_total"]) if hourly else None
        return jsonify({
            "hourly":[{"hour":h["hour"],"label":f"{h['hour']:02d}:00","avg_two":round(h["avg_two"],1),
                       "avg_four":round(h["avg_four"],1),"avg_total":round(h["avg_total"],1),"slots":h["slots"]} for h in hourly],
            "peak_hour":peak["hour"] if peak else None,
            "peak_label":f"{peak['hour']:02d}:00–{peak['hour']+1:02d}:00" if peak else "N/A",
            "peak_total":round(peak["avg_total"],1) if peak else 0,"days_analyzed":days,
        })
    except Exception as e: return jsonify({"error":str(e)}),500

# ── RESERVATIONS ──────────────────────────────────────────────
@app.route("/api/reservations")
@login_required
def get_reservations():
    """Admin sees all. Student sees only their own (by student_user = their session username)."""
    try:
        con=get_db()
        if session.get("role")=="admin":
            rows=con.execute("SELECT * FROM reservations ORDER BY created_at DESC LIMIT 200").fetchall()
        else:
            rows=con.execute(
                "SELECT * FROM reservations WHERE student_user=? ORDER BY created_at DESC LIMIT 50",
                (session["username"],)).fetchall()
        con.close(); return jsonify({"reservations":[dict(r) for r in rows]})
    except Exception as e: return jsonify({"error":str(e)}),500

@app.route("/api/reservations/create", methods=["POST"])
@login_required
def create_reservation():
    data=request.get_json(force=True)
    for f in ["slot_id","name","vehicle_no","date","start_time","end_time"]:
        if not data.get(f): return jsonify({"error":f"Missing: {f}"}),400
    sid=int(data["slot_id"])
    if not (0<=sid<NUM_SLOTS): return jsonify({"error":"Invalid slot"}),400
    qr_code=secrets.token_urlsafe(12); now=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # Admin reservations go straight to 'active'; students need approval
    status="active" if session.get("role")=="admin" else "pending"
    try:
        con=get_db()
        con.execute("""INSERT INTO reservations
            (qr_code,slot_id,slot_name,student_user,name,vehicle_no,date,start_time,end_time,status,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (qr_code,sid,SLOT_CONFIG[sid]["name"],session.get("username",""),
             data["name"],data["vehicle_no"],data["date"],data["start_time"],data["end_time"],status,now))
        con.commit(); con.close()
        return jsonify({"status":"created","qr_code":qr_code,
                        "slot_name":SLOT_CONFIG[sid]["name"],"approval_required":status=="pending"})
    except Exception as e: return jsonify({"error":str(e)}),500

@app.route("/api/reservations/<qr_code>/approve", methods=["POST"])
@admin_required
def approve_reservation(qr_code):
    try:
        con=get_db()
        con.execute("UPDATE reservations SET status='active',reviewed_at=?,reviewed_by=? WHERE qr_code=?",
                    (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),session["username"],qr_code))
        con.commit(); con.close(); return jsonify({"status":"approved"})
    except Exception as e: return jsonify({"error":str(e)}),500

@app.route("/api/reservations/<qr_code>/reject", methods=["POST"])
@admin_required
def reject_reservation(qr_code):
    reason=request.get_json(force=True).get("reason","")
    try:
        con=get_db()
        con.execute("UPDATE reservations SET status='cancelled',reviewed_at=?,reviewed_by=?,reject_reason=? WHERE qr_code=?",
                    (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),session["username"],reason,qr_code))
        con.commit(); con.close(); return jsonify({"status":"rejected"})
    except Exception as e: return jsonify({"error":str(e)}),500

@app.route("/api/reservations/<qr_code>/cancel", methods=["POST"])
@login_required
def cancel_reservation(qr_code):
    try:
        con=get_db()
        if session.get("role")=="admin":
            con.execute("UPDATE reservations SET status='cancelled' WHERE qr_code=?",(qr_code,))
        else:
            # Students can only cancel their own reservations
            con.execute("UPDATE reservations SET status='cancelled' WHERE qr_code=? AND student_user=?",
                        (qr_code,session["username"]))
        con.commit(); con.close(); return jsonify({"status":"cancelled"})
    except Exception as e: return jsonify({"error":str(e)}),500

@app.route("/api/reservations/<qr_code>/qr_image")
@login_required
def get_qr_image(qr_code):
    try:
        con=get_db()
        if session.get("role")=="admin":
            row=con.execute("SELECT * FROM reservations WHERE qr_code=?",(qr_code,)).fetchone()
        else:
            row=con.execute("SELECT * FROM reservations WHERE qr_code=? AND student_user=?",
                            (qr_code,session["username"])).fetchone()
        con.close()
        if not row: return jsonify({"error":"Not found"}),404
        r=dict(row); host=request.host_url.rstrip('/'); verify_url=f"{host}/verify/{r['qr_code']}"
        qr=qrcode.QRCode(version=2,box_size=8,border=3,error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(verify_url); qr.make(fit=True)
        img=qr.make_image(fill_color="#0b0f18",back_color="white")
        buf=io.BytesIO(); img.save(buf,format="PNG"); buf.seek(0)
        resp=make_response(buf.getvalue()); resp.headers["Content-Type"]="image/png"; return resp
    except Exception as e: return jsonify({"error":str(e)}),500

# ── PUBLIC QR VERIFY (no login needed) ───────────────────────
@app.route("/verify/<qr_code>")
def verify_reservation(qr_code):
    try:
        con=get_db(); row=con.execute("SELECT * FROM reservations WHERE qr_code=?",(qr_code,)).fetchone(); con.close()
        if not row: return render_template("verify.html",valid=False,r=None)
        return render_template("verify.html",valid=True,r=dict(row))
    except: return render_template("verify.html",valid=False,r=None)

# ── PDF REPORT (admin) ────────────────────────────────────────
@app.route("/api/report/pdf")
@admin_required
def generate_pdf_report():
    if not PDF_AVAILABLE: return jsonify({"error":"reportlab not installed"}),500
    report_date=request.args.get("date",datetime.now().strftime("%Y-%m-%d"))
    try:
        con=get_db()
        slot_rows=con.execute("""SELECT slot_id,slot_name,SUM(two_zone) as total_two,SUM(four_zone) as total_four,
            SUM(total) as grand_total,AVG(total) as avg_occ FROM detections WHERE ts LIKE ? GROUP BY slot_id ORDER BY slot_id""",
            (f"{report_date}%",)).fetchall()
        hourly_rows=con.execute("""SELECT hour,SUM(avg_total*samples)/SUM(samples) as weighted_avg
            FROM hourly_stats WHERE date=? GROUP BY hour ORDER BY hour""",(report_date,)).fetchall()
        plate_rows=con.execute("SELECT ts,slot_id,plate,confidence FROM plates WHERE ts LIKE ? ORDER BY ts DESC LIMIT 30",
            (f"{report_date}%",)).fetchall()
        peak_row=con.execute("""SELECT hour,SUM(avg_total*samples)/SUM(samples) as w
            FROM hourly_stats WHERE date=? GROUP BY hour ORDER BY w DESC LIMIT 1""",(report_date,)).fetchone()
        res_rows=con.execute("""SELECT name,vehicle_no,slot_name,date,start_time,end_time,status
            FROM reservations WHERE date=? ORDER BY created_at""",(report_date,)).fetchall()
        con.close()

        fname=f"parking_report_{report_date}.pdf"; fpath=os.path.join(REPORTS_DIR,fname)
        doc=SimpleDocTemplate(fpath,pagesize=A4,rightMargin=2*cm,leftMargin=2*cm,topMargin=2*cm,bottomMargin=2*cm)
        story=[]; DARK=colors.HexColor("#0b0f18"); GREEN=colors.HexColor("#00dba0")
        BLUE=colors.HexColor("#4da8ff"); LIGHT=colors.HexColor("#cdd5e0")
        GREY=colors.HexColor("#677a92"); PANEL=colors.HexColor("#111827")
        h1=ParagraphStyle("H1",fontName="Helvetica-Bold",fontSize=22,textColor=GREEN,spaceAfter=4)
        h2=ParagraphStyle("H2",fontName="Helvetica-Bold",fontSize=13,textColor=BLUE,spaceBefore=14,spaceAfter=6)
        body=ParagraphStyle("Body",fontName="Helvetica",fontSize=10,textColor=LIGHT,leading=14)
        sub=ParagraphStyle("Sub",fontName="Helvetica",fontSize=9,textColor=GREY)
        TS=TableStyle([("BACKGROUND",(0,0),(-1,0),DARK),("TEXTCOLOR",(0,0),(-1,0),GREEN),
            ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),("FONTSIZE",(0,0),(-1,-1),9),
            ("TEXTCOLOR",(0,1),(-1,-1),LIGHT),("ROWBACKGROUNDS",(0,1),(-1,-1),[PANEL,colors.HexColor("#1a2436")]),
            ("ALIGN",(1,0),(-1,-1),"CENTER"),("GRID",(0,0),(-1,-1),0.4,colors.HexColor("#344556")),
            ("TOPPADDING",(0,0),(-1,-1),5),("BOTTOMPADDING",(0,0),(-1,-1),5)])
        story.append(Paragraph("SmartPark — Daily Parking Report",h1))
        story.append(Paragraph(f"Date: {report_date}  |  Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",sub))
        story.append(HRFlowable(width="100%",thickness=1,color=GREEN,spaceAfter=12))
        story.append(Paragraph("Daily Summary — All Slots",h2))
        sd=[["Block","2-Wheelers","Cars/Heavy","Total","Avg Occ"]]
        for r in slot_rows:
            sd.append([r["slot_name"],str(r["total_two"] or 0),str(r["total_four"] or 0),
                       str(r["grand_total"] or 0),f"{r['avg_occ']:.1f}" if r["avg_occ"] else "0.0"])
        sd.append(["TOTAL",str(sum(r["total_two"] or 0 for r in slot_rows)),
                   str(sum(r["total_four"] or 0 for r in slot_rows)),str(sum(r["grand_total"] or 0 for r in slot_rows)),""])
        story.append(Table(sd,colWidths=[3.5*cm]*5,style=TS)); story.append(Spacer(1,0.4*cm))
        if peak_row:
            ph=peak_row["hour"]; story.append(Paragraph("Peak Hour Analysis",h2))
            story.append(Paragraph(f"Busiest hour: <b>{ph:02d}:00–{ph+1:02d}:00</b> avg {peak_row['w']:.1f} vehicles",body))
        if hourly_rows:
            story.append(Spacer(1,0.3*cm)); story.append(Paragraph("Hourly Vehicle Count",h2))
            hd=[["Hour","Avg Vehicles","Traffic Level"]]
            for r in hourly_rows:
                avg=r["weighted_avg"] or 0; level="High" if avg>80 else ("Medium" if avg>40 else "Low")
                hd.append([f"{r['hour']:02d}:00",f"{avg:.1f}",level])
            story.append(Table(hd,colWidths=[4*cm,5*cm,5*cm],style=TS))
        if plate_rows:
            story.append(Spacer(1,0.3*cm)); story.append(Paragraph("Detected License Plates",h2))
            pd_=[["Time","Slot","Plate"]]
            for r in plate_rows: pd_.append([r["ts"][11:19],f"Block {chr(65+r['slot_id'])}",r["plate"]])
            story.append(Table(pd_,colWidths=[4.5*cm,4.5*cm,9*cm],style=TS))
        if res_rows:
            story.append(Spacer(1,0.3*cm)); story.append(Paragraph("Reservations for the Day",h2))
            rd=[["Name","Vehicle","Block","Time","Status"]]
            for r in res_rows: rd.append([r["name"],r["vehicle_no"],r["slot_name"],f"{r['start_time']}–{r['end_time']}",r["status"].upper()])
            story.append(Table(rd,colWidths=[4*cm,3.5*cm,3*cm,4*cm,3.5*cm],style=TS))
        story.append(Spacer(1,0.5*cm)); story.append(HRFlowable(width="100%",thickness=0.5,color=GREY))
        story.append(Paragraph("SmartPark — College Parking Detection System | Auto-generated report",sub))
        doc.build(story)
        return send_from_directory(REPORTS_DIR,fname,as_attachment=True)
    except Exception as e:
        import traceback; traceback.print_exc(); return jsonify({"error":str(e)}),500

# ── ANALYTICS (admin) ─────────────────────────────────────────
@app.route("/api/analytics/daily")
@admin_required
def daily_analytics():
    days=request.args.get("days",7,type=int)
    try:
        con=get_db(); since=(datetime.now()-timedelta(days=days)).strftime("%Y-%m-%d")
        rows=con.execute("""SELECT date(ts) as day,slot_id,SUM(two_zone) as two,
            SUM(four_zone) as four,SUM(total) as total
            FROM detections WHERE ts>=? GROUP BY day,slot_id ORDER BY day""",(since,)).fetchall()
        con.close(); return jsonify({"data":[dict(r) for r in rows]})
    except Exception as e: return jsonify({"error":str(e)}),500

# ── STATIC ────────────────────────────────────────────────────
@app.route("/output/<filename>")
@login_required
def serve_output(filename): return send_from_directory(OUTPUT_DIR,filename)

@app.route("/uploads/<filename>")
@admin_required
def serve_upload(filename): return send_from_directory(UPLOAD_DIR,filename)

@app.route("/reports/<filename>")
@admin_required
def serve_report(filename): return send_from_directory(REPORTS_DIR,filename)

# ─────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 50)
    print("SmartPark Pro v3")
    print("=" * 50)
    print("Admin portal:   http://localhost:5000/login")
    print("Student portal: http://localhost:5000/student-login")
    print("Admin login:    admin / smartpark2024")
    print("Student login:  Google OAuth (configure GOOGLE_CLIENT_ID)")
    print("=" * 50)
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
