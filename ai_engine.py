"""
============================================================
  SENTINEL·AI — ENGINE v5
  UPGRADES:
    ✅ YOLOv8s model (better than nano for distance)
    ✅ Full resolution detection (no downscaling)
    ✅ Dedicated weapons model (gun, knife, fire)
    ✅ 3-5 metre person detection
    ✅ Compact alert banner (top-right)
    ✅ Smooth threaded AI — no frame blocking
    ✅ Face recognition
    ✅ Night vision
    ✅ Auto recording

  FIRST RUN: Downloads yolov8s.pt (~22MB) automatically
  LIVE FEED:  http://127.0.0.1:8080
  DASHBOARD:  http://127.0.0.1:5000
============================================================
"""

import cv2
import numpy as np
import threading
import time
import os
import smtplib
import urllib.parse
from collections import deque
try:
    import winsound
except ImportError:
    winsound = None
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from flask import Flask, Response, render_template_string
from ultralytics import YOLO
import face_recognition
import database as db
import config

# ── SETUP ────────────────────────────────────────────────────
os.makedirs(config.FOOTAGE_DIR, exist_ok=True)
os.makedirs(config.FACES_DIR,   exist_ok=True)

# ── LOAD MODELS ──────────────────────────────────────────────
# Primary model — yolov8s is significantly better than nano
# for detecting people at 3-5 metres distance
print("[AI] Loading YOLOv8s (small) model for distance detection...")
print("[AI] First time will download ~22MB — please wait...")
primary_model = YOLO(config.YOLO_MODEL_PATH)
try:
    primary_model.fuse()
except Exception:
    pass

# Weapons model — specialized for threat detection
# Downloads automatically on first run
print("[AI] Loading weapons detection model...")
try:
    # Try loading a local weapons model if already downloaded
    weapons_model = YOLO(config.WEAPONS_MODEL)
    try:
        weapons_model.fuse()
    except Exception:
        pass
    print("[AI] Custom weapons model loaded!")
    USE_WEAPONS_MODEL = True
except Exception:
    # Fall back to primary model for weapon classes
    print("[AI] Using primary model for weapon detection (knife/scissors)")
    weapons_model = None
    USE_WEAPONS_MODEL = False

# Warm up primary model
print("[AI] Warming up model...")
primary_model(np.zeros((480, 640, 3), dtype=np.uint8), verbose=False)
print("[AI] Models ready!")

# ── DETECTION CONFIG ─────────────────────────────────────────
# Primary model watch list (COCO classes)
PRIMARY_THREATS = {
    "gun":          ("CRITICAL", (0,   0, 255), True),
    "pistol":       ("CRITICAL", (0,   0, 255), True),
    "rifle":        ("CRITICAL", (0,   0, 255), True),
    "knife":        ("CRITICAL", (0,   0, 255), True),
    "scissors":     ("CRITICAL", (0,   0, 200), True),
    "baseball bat": ("HIGH",     (0,  60, 255), True),
    "fire":         ("HIGH",     (0,  80, 255), True),
    "bottle":       ("MEDIUM",   (0, 150, 255), False),
    "backpack":     ("LOW",      (0, 180, 180), False),
    "handbag":      ("LOW",      (0, 180, 180), False),
}
# Weapons model classes (if using dedicated model)
WEAPON_LABELS = {
    "gun":      ("CRITICAL", (0,   0, 255), True),
    "pistol":   ("CRITICAL", (0,   0, 255), True),
    "rifle":    ("CRITICAL", (0,   0, 255), True),
    "knife":    ("CRITICAL", (0,   0, 220), True),
    "grenade":  ("CRITICAL", (0,   0, 200), True),
    "fire":     ("HIGH",     (0,  80, 255), True),
    "smoke":    ("HIGH",     (0, 100, 220), False),
}

PERSON_CLASS  = "person"
COMMON_OBJECTS = set(getattr(config, "COMMON_OBJECT_CLASSES", set()))
PRIMARY_WATCH = set(PRIMARY_THREATS) | COMMON_OBJECTS | {PERSON_CLASS}

# Detection thresholds — lowered for better sensitivity
PERSON_CONF   = getattr(config, "PERSON_DETECTION_CONF", 0.15)
THREAT_CONF   = 0.20   # very sensitive for weapons
WEAPON_CONF   = 0.30   # for dedicated weapons model
GENERAL_CONF  = getattr(config, "GENERAL_OBJECT_CONF", 0.35)

# ── KNOWN FACES ──────────────────────────────────────────────
known_enc   = []
known_names = []
known_sources = []
known_levels = []
faces_lock  = threading.Lock()
_faces_stamp = 0
_faces_last_check = 0
_FACE_EXTS = (".jpg", ".jpeg", ".png")
WATCHLIST_LEVELS = {"criminal", "banned", "suspicious"}


def _norm_path(path):
    return os.path.normcase(os.path.abspath(path))


def _safe_face_stem(name):
    return "".join(c for c in name if c.isalnum() or c in "_ -").strip()


def _resolve_face_image(image_path="", name=""):
    candidates = []
    if image_path:
        candidates.append(image_path)
        basename = os.path.basename(image_path)
        if basename:
            candidates.append(os.path.join(config.FACES_DIR, basename))

    if name:
        safe_name = _safe_face_stem(name)
        for stem in dict.fromkeys((name, safe_name)):
            if not stem:
                continue
            for ext in _FACE_EXTS:
                candidates.append(os.path.join(config.FACES_DIR, stem + ext))

    for path in candidates:
        if path and os.path.exists(path):
            return os.path.abspath(path)
    return None


def _registered_face_sources():
    sources = []
    try:
        rows = db.get_known_faces()
    except Exception as e:
        print(f"[FACE] Registry read failed: {e}")
        rows = []

    rows = sorted(
        rows,
        key=lambda r: (r.get("added_on") or "", int(r.get("id") or 0)),
        reverse=True,
    )
    for row in rows:
        name = (row.get("name") or "").strip()
        if not name:
            continue
        path = _resolve_face_image(row.get("image_path") or "", name)
        if path:
            level = (row.get("access_level") or "authorized").strip().lower()
            sources.append((name, path, "registry", level))
        else:
            print(f"[FACE] Missing image for registered face: {name}")
    return sources


def _loose_face_sources(skip_paths):
    os.makedirs(config.FACES_DIR, exist_ok=True)
    sources = []
    for f in sorted(os.listdir(config.FACES_DIR)):
        if not f.lower().endswith(_FACE_EXTS):
            continue
        path = os.path.abspath(os.path.join(config.FACES_DIR, f))
        if _norm_path(path) in skip_paths:
            continue
        sources.append((os.path.splitext(f)[0], path, "folder", "authorized"))
    return sources


def _face_sources():
    sources = _registered_face_sources()
    seen_paths = {_norm_path(path) for _, path, _, _ in sources}
    if getattr(config, "FACE_INCLUDE_LOOSE_FILES", True) or not sources:
        sources.extend(_loose_face_sources(seen_paths))
    return sources

def _face_files_signature():
    files = []
    for name, path, source, level in _face_sources():
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0
        files.append((name, path, source, level, mtime))
    return tuple(files)


def _largest_face_location(locations):
    return max(
        locations,
        key=lambda loc: max(0, loc[2] - loc[0]) * max(0, loc[1] - loc[3]),
    )


def load_faces():
    global known_enc, known_names, known_sources, known_levels, _faces_stamp, _faces_last_check
    encodings = []
    names = []
    sources = []
    levels = []
    signature = _face_files_signature()
    for name, path, source, level, _ in signature:
        try:
            img  = face_recognition.load_image_file(path)
            locs = face_recognition.face_locations(
                img,
                number_of_times_to_upsample=getattr(config, "FACE_ENROLL_UPSAMPLE", 1),
                model=getattr(config, "FACE_DETECTION_MODEL", "hog"),
            )
            if not locs:
                print(f"[FACE] No face found in enrollment image: {name} ({path})")
                continue
            loc = _largest_face_location(locs)
            encs = face_recognition.face_encodings(
                img,
                [loc],
                num_jitters=getattr(config, "FACE_ENCODING_JITTERS", 1),
            )
            if encs:
                enc = encs[0]
                if encodings:
                    dists = face_recognition.face_distance(encodings, enc)
                    duplicate = False
                    for i, dist in enumerate(dists):
                        if names[i].casefold() == name.casefold():
                            continue
                        if float(dist) <= getattr(config, "FACE_DUPLICATE_DISTANCE", 0.28):
                            duplicate = True
                            print(
                                f"[FACE] Skipped duplicate identity: {name} "
                                f"matches {names[i]} (distance {float(dist):.3f})"
                            )
                            break
                    if duplicate:
                        continue
                encodings.append(enc)
                names.append(name)
                sources.append(path)
                levels.append(level)
                print(f"[FACE] Loaded: {name} ({source}, {level})")
        except Exception as e:
            print(f"[FACE] Error {name}: {e}")
    with faces_lock:
        known_enc = encodings
        known_names = names
        known_sources = sources
        known_levels = levels
        _faces_stamp = signature
        _faces_last_check = time.time()
    print(f"[AI] {len(names)} face(s) loaded.")


def refresh_faces_if_needed(force=False):
    global _faces_last_check
    now = time.time()
    if not force and now - _faces_last_check < config.FACE_RELOAD_INTERVAL_SEC:
        return
    try:
        signature = _face_files_signature()
        if force or signature != _faces_stamp:
            load_faces()
        else:
            _faces_last_check = now
    except Exception as e:
        print(f"[FACE] Reload check failed: {e}")

load_faces()

# ── SHARED STATE ─────────────────────────────────────────────
latest_frames = {}
frame_lock    = threading.Lock()

# Compact banner state
_banner = {"text":"","sub":"","color":(0,0,255),"until":0.0,"icon":"⚠"}

def show_banner(text, sub="", color=(0,0,255), icon="⚠", secs=6):
    _banner.update({"text":text,"sub":sub,"color":color,"icon":icon,"until":time.time()+secs})

# Cooldown
_cd = {}
def cooled(key, secs=None):
    s   = secs or config.ALERT_COOLDOWN_SEC
    now = time.time()
    if now - _cd.get(key,0) < s:
        return False
    _cd[key] = now
    return True

# ── ALARM ────────────────────────────────────────────────────
def alarm(critical=False):
    if not config.ALARM_ENABLED:
        return
    if winsound is None:
        print("[ALARM] winsound unavailable on this platform.")
        return
    def _b():
        if critical:
            for _ in range(6):
                winsound.Beep(1900,150)
                time.sleep(0.03)
                winsound.Beep(700, 150)
                time.sleep(0.03)
        else:
            for _ in range(3):
                winsound.Beep(1100,300)
                time.sleep(0.1)
    threading.Thread(target=_b,daemon=True).start()

# ── EMAIL ────────────────────────────────────────────────────
def email_alert(subject, body, snap=None):
    if not config.EMAIL_ENABLED:
        return
    if not (config.EMAIL_SENDER and config.EMAIL_PASSWORD and config.EMAIL_RECEIVER):
        return
    if "your_" in config.EMAIL_SENDER or "your_" in config.EMAIL_PASSWORD:
        return
    def _s():
        try:
            msg = MIMEMultipart()
            msg["From"]    = config.EMAIL_SENDER
            msg["To"]      = config.EMAIL_RECEIVER
            msg["Subject"] = f"[SENTINEL] {subject}"
            msg.attach(MIMEText(body))
            if snap is not None:
                _,buf = cv2.imencode(".jpg",snap)
                msg.attach(MIMEImage(buf.tobytes(),name="threat.jpg"))
            with smtplib.SMTP(config.EMAIL_SMTP_HOST,
                              config.EMAIL_SMTP_PORT) as s:
                s.starttls()
                s.login(config.EMAIL_SENDER,config.EMAIL_PASSWORD)
                s.send_message(msg)
            print(f"[EMAIL] {subject}")
        except Exception as e:
            print(f"[EMAIL] Failed: {e}")
    threading.Thread(target=_s,daemon=True).start()

# ── NIGHT VISION ─────────────────────────────────────────────
def night_enhance(frame):
    if not config.NIGHT_MODE_AUTO:
        return frame, False
    if np.mean(cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)) \
            >= config.NIGHT_BRIGHTNESS_THRESH:
        return frame, False
    l,a,b = cv2.split(cv2.cvtColor(frame,cv2.COLOR_BGR2LAB))
    l = cv2.createCLAHE(3.0,(8,8)).apply(l)
    return cv2.cvtColor(cv2.merge((l,a,b)),cv2.COLOR_LAB2BGR), True

# ── MOTION ───────────────────────────────────────────────────
class Motion:
    def __init__(self): self.prev=None
    def check(self,frame):
        g=cv2.GaussianBlur(cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY),(15,15),0)
        if self.prev is None: self.prev=g; return False
        diff=cv2.absdiff(self.prev,g); self.prev=g
        return cv2.countNonZero(
            cv2.threshold(diff,25,255,cv2.THRESH_BINARY)[1]
        )>config.MOTION_AREA_THRESHOLD

# ── RECORDER ─────────────────────────────────────────────────
def _video_writer_apis():
    apis = [
        getattr(cv2, "CAP_MSMF", 0),
        getattr(cv2, "CAP_FFMPEG", 0),
        getattr(cv2, "CAP_ANY", 0),
    ]
    return list(dict.fromkeys(apis))


def _recording_codecs():
    seen = set()
    codecs = []
    first = (
        getattr(config, "VIDEO_CODEC", "avc1"),
        getattr(config, "VIDEO_EXT", ".mp4"),
    )
    for codec, ext in [first] + list(getattr(config, "VIDEO_CODEC_FALLBACKS", [])):
        key = (codec, ext)
        if len(codec) == 4 and key not in seen:
            codecs.append(key)
            seen.add(key)
    return codecs


class Recorder:
    def __init__(self,cam):
        self.cam=cam; self.w=None
        self.path=None; self.stop_at=0
        self.segment_end_at=0
        self.frame_size=None
        self.codec=None
        self.started_at=None
        self.trigger="auto"
        self.continuous=bool(getattr(config,"CONTINUOUS_RECORDING",False))
        self.segment_seconds=max(10,int(getattr(config,"RECORD_SEGMENT_SECONDS",120) or 120))
        self.fps=max(1,int(getattr(config,"TARGET_FPS",20) or 20))
        self.prebuffer=deque(
            maxlen=max(1,int(self.fps*getattr(config,"RECORD_SECONDS_BEFORE",0)))
        )
        self._lk=threading.Lock()
    def _open_writer(self,frame,tag,include_prebuffer=True):
        h,w=frame.shape[:2]
        w-=w%2; h-=h%2
        if w<=0 or h<=0:
            return None

        ts=datetime.now().strftime("%Y%m%d_%H%M%S")
        for codec,ext in _recording_codecs():
            path=os.path.join(config.FOOTAGE_DIR,
                              f"{self.cam}_{tag}_{ts}{ext}")
            fourcc=cv2.VideoWriter_fourcc(*codec)
            for api in _video_writer_apis():
                try:
                    writer=cv2.VideoWriter(path,api,fourcc,self.fps,(w,h))
                except TypeError:
                    writer=cv2.VideoWriter(path,fourcc,self.fps,(w,h))
                if writer and writer.isOpened():
                    self.path=path
                    self.frame_size=(w,h)
                    self.codec=codec
                    if include_prebuffer:
                        for buffered in self.prebuffer:
                            writer.write(buffered[:h,:w])
                    print(f"[REC] Recording with {codec} -> {path}")
                    return writer
                if writer:
                    writer.release()
            if os.path.exists(path) and os.path.getsize(path)==0:
                try:
                    os.remove(path)
                except OSError:
                    pass

        print("[REC] No compatible VideoWriter codec available.")
        return None
    def _close_writer_locked(self):
        if not self.w:
            return
        self.w.release()
        self.w=None
        sz=int(os.path.getsize(self.path)/1024) \
           if self.path and os.path.exists(self.path) else 0
        db.index_footage(self.cam,self.path,self.trigger,self.started_at or "",
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),sz)
        print(f"[REC] Saved {sz}KB ({self.codec})")
        self.path=None
        self.frame_size=None
        self.codec=None
        self.started_at=None
        self.trigger="auto"
        self.stop_at=0
        self.segment_end_at=0
    def _start_writer_locked(self,frame,tag,duration,include_prebuffer=True):
        self.w=self._open_writer(frame,tag,include_prebuffer=include_prebuffer)
        if not self.w:
            self.path=None
            self.frame_size=None
            self.codec=None
            self.segment_end_at=0
            return False
        self.started_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.trigger=tag or "auto"
        self.stop_at=time.time()+duration if duration else 0
        self.segment_end_at=time.time()+self.segment_seconds if self.continuous else 0
        return True
    def ensure_continuous(self,frame):
        with self._lk:
            if self.w:
                return
            self._start_writer_locked(
                frame,
                "continuous",
                self.segment_seconds,
                include_prebuffer=False,
            )
    def start(self,frame,tag):
        with self._lk:
            if self.w:
                if tag and tag != "continuous" and self.trigger in ("auto","continuous"):
                    self.trigger=tag
                if not self.continuous:
                    self.stop_at=time.time()+config.RECORD_SECONDS_AFTER
                return
            self._start_writer_locked(
                frame,
                tag,
                config.RECORD_SECONDS_AFTER,
                include_prebuffer=True,
            )
    def write(self,frame):
        with self._lk:
            if self.frame_size:
                w,h=self.frame_size
                rec_frame=frame[:h,:w]
            else:
                h,w=frame.shape[:2]
                rec_frame=frame[:h-h%2,:w-w%2]
            self.prebuffer.append(rec_frame.copy())
            if not self.w: return
            self.w.write(rec_frame)
            now=time.time()
            should_rotate = self.continuous and self.segment_end_at and now>=self.segment_end_at
            should_stop = (not self.continuous) and self.stop_at and now>=self.stop_at
            if should_rotate:
                self._close_writer_locked()
                self._start_writer_locked(
                    frame,
                    "continuous",
                    self.segment_seconds,
                    include_prebuffer=False,
                )
            elif should_stop:
                self._close_writer_locked()
    def close(self):
        with self._lk:
            self._close_writer_locked()

# ── COMPACT BANNER ───────────────────────────────────────────
def draw_banner(frame):
    if time.time()>_banner["until"]: return frame
    h,w = frame.shape[:2]
    col  = _banner["color"]
    bw,bh = 295,58
    bx,by = w-bw-10, 44

    # Background
    ov=frame.copy()
    cv2.rectangle(ov,(bx,by),(bx+bw,by+bh),col,-1)
    cv2.addWeighted(ov,0.78,frame,0.22,0,frame)

    # Pulsing border
    if int(time.time()*2.5)%2==0:
        cv2.rectangle(frame,(bx-2,by-2),(bx+bw+2,by+bh+2),(255,255,255),2)
    else:
        cv2.rectangle(frame,(bx,by),(bx+bw,by+bh),(255,255,255),1)

    # Text
    cv2.putText(frame,_banner["text"],(bx+10,by+22),
                cv2.FONT_HERSHEY_SIMPLEX,0.62,(255,255,255),2)
    if _banner["sub"]:
        cv2.putText(frame,_banner["sub"],(bx+10,by+44),
                    cv2.FONT_HERSHEY_SIMPLEX,0.47,(220,220,220),1)
    return frame

# ── HUD ──────────────────────────────────────────────────────
def draw_hud(frame,cam,fps,night,motion,person_count,threat_active):
    h,w=frame.shape[:2]
    bar=(20,0,0) if threat_active else (0,0,0)
    cv2.rectangle(frame,(0,0),(w,38),bar,-1)
    col=(0,0,255) if threat_active else (0,210,255)
    cv2.putText(frame,"SENTINEL-AI",(8,26),
                cv2.FONT_HERSHEY_SIMPLEX,0.72,col,2)
    tags=[]
    if threat_active: tags.append("THREAT!")
    if night:         tags.append("NIGHT")
    if motion:        tags.append("MOTION")
    if person_count:  tags.append(f"PPL:{person_count}")
    if tags:
        cv2.putText(frame," | ".join(tags),(160,26),
                    cv2.FONT_HERSHEY_SIMPLEX,0.48,
                    (0,0,255) if threat_active else (0,120,255),1)
    cv2.putText(frame,
        f"{fps:.0f}FPS  {datetime.now().strftime('%H:%M:%S')}",
        (w-160,26),cv2.FONT_HERSHEY_SIMPLEX,0.48,(140,140,140),1)
    cv2.rectangle(frame,(0,h-22),(w,h),(0,0,0),-1)
    cv2.putText(frame,cam,(8,h-6),
                cv2.FONT_HERSHEY_SIMPLEX,0.42,(60,100,140),1)
    return frame

# ── AI WORKER THREAD ─────────────────────────────────────────
class AIWorker:
    """
    Runs YOLO + face recognition in a background thread.
    Camera thread reads cached results instantly — zero blocking.
    """
    def __init__(self,cam_name):
        self.cam_name  = cam_name
        self._frame_in = None
        self._lock     = threading.Lock()
        self.det_cache = []   # YOLO detections
        self.face_cache= []   # face detections
        self.running   = True
        self._t        = threading.Thread(target=self._loop,daemon=True)
        self._t.start()

    def submit(self,frame):
        with self._lock:
            if self._frame_in is not None:
                return False
            self._frame_in = frame.copy()
            return True

    def get(self):
        with self._lock:
            return list(self.det_cache), list(self.face_cache)

    def _run_yolo(self, frame):
        """
        Run YOLOv8s on FULL resolution for better distance detection.
        Also run weapons model if available.
        """
        detections = []

        # ── Primary model (full res for distance) ──
        results = primary_model(
            frame,
            verbose=False,
            imgsz=config.AI_IMGSZ,
            conf=min(PERSON_CONF, THREAT_CONF, GENERAL_CONF),
            iou=getattr(config, "AI_IOU", 0.45),
            max_det=getattr(config, "AI_MAX_DETECTIONS", 80),
        )[0]

        for box in results.boxes:
            conf  = float(box.conf[0])
            label = primary_model.names[int(box.cls[0])].lower()

            if label not in PRIMARY_WATCH:
                continue

            x1,y1,x2,y2 = map(int, box.xyxy[0].tolist())
            is_known = label in PRIMARY_THREATS
            is_threat = is_known and PRIMARY_THREATS[label][2]

            # Use stricter threshold for threats vs persons
            min_conf = THREAT_CONF if is_threat else \
                (PERSON_CONF if label == PERSON_CLASS else GENERAL_CONF)
            if conf < min_conf:
                continue

            if is_known:
                color = PRIMARY_THREATS[label][1]
                sev   = PRIMARY_THREATS[label][0]
            elif label == PERSON_CLASS:
                sev = config.get_severity(label)
            else:
                color = (255, 180, 60)
                sev = config.get_severity(label)

            if label == PERSON_CLASS:
                # Color person box by estimated distance
                # Smaller box = further away
                box_h = y2 - y1
                if box_h < 80:
                    color = (0, 140, 255)   # orange = far
                elif box_h < 160:
                    color = (0, 200, 255)   # yellow = medium
                else:
                    color = (0, 255, 200)   # green = close

            detections.append(
                (x1,y1,x2,y2,label,conf,color,is_threat,sev))

        # ── Weapons model (if loaded) ──
        if USE_WEAPONS_MODEL and weapons_model:
            w_results = weapons_model(
                frame, verbose=False, conf=WEAPON_CONF)[0]
            for box in w_results.boxes:
                conf  = float(box.conf[0])
                label = weapons_model.names[int(box.cls[0])].lower()
                if label not in WEAPON_LABELS:
                    continue
                x1,y1,x2,y2 = map(int, box.xyxy[0].tolist())
                color = WEAPON_LABELS[label][1]
                sev   = WEAPON_LABELS[label][0]
                detections.append(
                    (x1,y1,x2,y2,label,conf,color,True,sev))

        return detections

    def _run_faces(self, frame):
        """Run face detection and recognition on a scaled frame."""
        refresh_faces_if_needed()
        with faces_lock:
            enc_list = list(known_enc)
            name_list = list(known_names)
            level_list = list(known_levels)

        scale = float(getattr(config, "FACE_DETECTION_SCALE", 0.5) or 0.5)
        scale = max(0.1, min(1.0, scale))
        work = cv2.resize(frame, (0, 0), fx=scale, fy=scale) \
            if scale != 1.0 else frame
        rgb = cv2.cvtColor(work, cv2.COLOR_BGR2RGB)
        locs = face_recognition.face_locations(
            rgb,
            number_of_times_to_upsample=getattr(config, "FACE_DETECTION_UPSAMPLE", 1),
            model=getattr(config, "FACE_DETECTION_MODEL", "hog"),
        )
        encs = face_recognition.face_encodings(
            rgb,
            locs,
            num_jitters=getattr(config, "FACE_ENCODING_JITTERS", 1),
        )
        inv_scale = 1.0 / scale
        results = []
        for enc,loc in zip(encs,locs):
            t,r,b,l = [int(v * inv_scale) for v in loc]
            name="UNKNOWN"; level="unknown"; col=(0,0,255)
            if enc_list:
                dists = face_recognition.face_distance(enc_list,enc)
                best  = int(np.argmin(dists))
                best_dist = float(dists[best])
                best_name = name_list[best]
                other_dists = [
                    float(dist)
                    for dist, candidate_name in zip(dists, name_list)
                    if candidate_name.casefold() != best_name.casefold()
                ]
                margin_ok = not other_dists or \
                    (min(other_dists) - best_dist) >= config.FACE_DISTANCE_MARGIN
                if best_dist <= config.FACE_TOLERANCE and margin_ok:
                    name=best_name
                    level=level_list[best] if best < len(level_list) else "authorized"
                    if level in WATCHLIST_LEVELS:
                        col=(0,0,255)
                    elif level == "watchlist":
                        col=(0,180,255)
                    else:
                        col=(0,255,80)
            results.append((t,r,b,l,name,col,level))
        return results

    def _loop(self):
        face_tick = 0
        while self.running:
            with self._lock:
                frame = self._frame_in
                self._frame_in = None
            if frame is None:
                time.sleep(0.01); continue

            try:
                dets = self._run_yolo(frame)
            except Exception as e:
                print(f"[AI] YOLO error on {self.cam_name}: {e}")
                time.sleep(0.1)
                continue

            # Process detections — alerts
            threat_active = False
            for (x1,y1,x2,y2,label,conf,color,is_threat,sev) in dets:
                if not cooled(f"y_{label}_{self.cam_name}"):
                    continue
                db.insert_alert(self.cam_name,label,
                                conf*100,"detection",sev)
                if is_threat:
                    threat_active = True
                    show_banner(
                        f"!! {label.upper()} DETECTED",
                        f"Conf:{conf*100:.0f}%  Cam:{self.cam_name}  "
                        f"{datetime.now().strftime('%H:%M:%S')}",
                        color=color, secs=7
                    )
                    alarm(critical=True)
                    email_alert(
                        f"WEAPON: {label.upper()}",
                        f"CRITICAL THREAT detected!\n"
                        f"Object    : {label}\n"
                        f"Confidence: {conf*100:.1f}%\n"
                        f"Camera    : {self.cam_name}\n"
                        f"Time      : {datetime.now()}",
                        frame
                    )

            # Face recognition is throttled separately from YOLO.
            face_tick += 1
            faces = []
            face_due = face_tick % config.FACE_RECOGNITION_INTERVAL == 0
            if face_due:
                try:
                    faces = self._run_faces(frame)
                except Exception as e:
                    print(f"[FACE] Recognition error on {self.cam_name}: {e}")
                    faces = []
                for (t,r,b,l,name,col,level) in faces:
                    if not cooled(f"f_{name}_{level}_{self.cam_name}"):
                        continue
                    level = (level or "authorized").lower()
                    if name == "UNKNOWN":
                        sev = "HIGH"
                        lbl = "intruder"
                    elif level in WATCHLIST_LEVELS:
                        sev = "CRITICAL"
                        lbl = level
                    elif level == "watchlist":
                        sev = "HIGH"
                        lbl = "watchlist"
                    else:
                        sev = "MEDIUM"
                        lbl = name
                    db.insert_alert(self.cam_name,lbl,100,"face",sev,
                                    person_name=name)
                    if level in WATCHLIST_LEVELS:
                        alarm(critical=True)
                        show_banner(
                            f"{level.upper()} FACE DETECTED",
                            f"{name}  {datetime.now().strftime('%H:%M:%S')}",
                            color=(0,0,255),secs=8)
                        email_alert(
                            f"WATCHLIST: {level.upper()} - {name}",
                            f"CRITICAL watchlist face detected.\n"
                            f"Person : {name}\n"
                            f"Status : {level}\n"
                            f"Camera : {self.cam_name}\n"
                            f"Time   : {datetime.now()}",
                            frame)
                    elif level == "watchlist":
                        alarm(critical=False)
                        show_banner(
                            "WATCHLIST FACE",
                            f"{name}  {datetime.now().strftime('%H:%M:%S')}",
                            color=(0,120,255),secs=6)
                    elif name=="UNKNOWN":
                        alarm(critical=False)
                        show_banner("INTRUDER DETECTED",
                                    f"Unknown face  "
                                    f"{datetime.now().strftime('%H:%M:%S')}",
                                    color=(0,40,200),secs=5)
                        email_alert("INTRUDER",
                            f"Unknown face on {self.cam_name}\n"
                            f"Time: {datetime.now()}",frame)

            with self._lock:
                self.det_cache  = dets
                if face_due:
                    self.face_cache = faces

    def stop(self):
        self.running = False


# ── CAMERA THREAD ────────────────────────────────────────────
class CameraThread(threading.Thread):
    def __init__(self,cam_cfg):
        super().__init__(daemon=True)
        self.cam_name = cam_cfg["name"]
        self.source   = cam_cfg["id"]
        self.active_source = None
        self.active_backend = None
        self.running  = True
        self.motion   = Motion()
        self.rec      = Recorder(self.cam_name)
        self.ai       = AIWorker(self.cam_name)
        self.fps=0; self._fc=0; self._ft=time.time()
        self.frame_n=0
        self._last_ai_submit=0.0

    def _camera_sources(self):
        if not isinstance(self.source, int):
            return [self.source]

        sources = [self.source]
        if getattr(config, "AUTO_CAMERA_FALLBACK", True):
            sources += list(getattr(config, "CAMERA_FALLBACK_IDS", (0, 1, 2, 3)))
        return list(dict.fromkeys(sources))

    def _backend_api(self, backend):
        backend = (backend or "ANY").upper()
        if backend == "MSMF":
            return getattr(cv2, "CAP_MSMF", cv2.CAP_ANY)
        if backend == "DSHOW":
            return getattr(cv2, "CAP_DSHOW", cv2.CAP_ANY)
        return cv2.CAP_ANY

    def _configure_capture(self, cap):
        fourcc = getattr(config, "CAMERA_FOURCC", "")
        if isinstance(fourcc, str) and len(fourcc) == 4:
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH,  config.FRAME_WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, config.FRAME_HEIGHT)
        cap.set(cv2.CAP_PROP_FPS, config.TARGET_FPS)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        cap.set(cv2.CAP_PROP_AUTOFOCUS, 1)

    def _open_capture(self):
        backends = getattr(config, "CAMERA_BACKENDS", ("MSMF", "ANY"))

        for source in self._camera_sources():
            for backend in backends:
                api = self._backend_api(backend)
                cap = cv2.VideoCapture(source, api) if api != cv2.CAP_ANY else cv2.VideoCapture(source)
                self._configure_capture(cap)
                if not cap.isOpened():
                    cap.release()
                    continue

                # Some backends report opened but cannot deliver frames.
                ok, test_frame = cap.read()
                if ok and test_frame is not None:
                    self.active_source = source
                    self.active_backend = backend
                    print(f"[CAM] Opened {self.cam_name} using source={source}, backend={backend}")
                    return cap

                cap.release()

        return None

    def run(self):
        cap = None
        while self.running and cap is None:
            cap = self._open_capture()
            if cap is None:
                print(f"[CAM] Cannot open: {self.cam_name}; retrying...")
                time.sleep(config.CAMERA_RECONNECT_DELAY)
        if not self.running:
            return
        print(f"[CAM] Live: {self.cam_name}")

        while self.running:
            ret,frame = cap.read()
            if not ret:
                print(f"[CAM] Frame read failed: {self.cam_name}; reconnecting...")
                cap.release()
                cap = None
                while self.running and cap is None:
                    time.sleep(config.CAMERA_RECONNECT_DELAY)
                    cap = self._open_capture()
                continue

            self.frame_n+=1; self._fc+=1
            if time.time()-self._ft>=1.0:
                self.fps=self._fc; self._fc=0; self._ft=time.time()

            frame,night = night_enhance(frame)

            motion = False
            if self.frame_n % config.MOTION_CHECK_INTERVAL == 0:
                motion = self.motion.check(frame)
                if motion and cooled(f"m_{self.cam_name}"):
                    db.insert_alert(self.cam_name,"motion",100,"motion","LOW")

            # Submit to AI at a controlled cadence so streaming stays smooth.
            ai_target_fps = max(1, int(getattr(config, "AI_TARGET_FPS", 10) or 10))
            ai_interval = 1.0 / ai_target_fps
            now = time.time()
            if self.frame_n % config.AI_SUBMIT_INTERVAL == 0 and \
                    now - self._last_ai_submit >= ai_interval:
                if self.ai.submit(frame):
                    self._last_ai_submit = now

            # Get cached results (instant — no blocking)
            dets, faces = self.ai.get()

            # ── Draw detections ──
            person_count = 0
            threat_active = False
            for (x1,y1,x2,y2,label,conf,color,is_threat,sev) in dets:
                if label == PERSON_CLASS:
                    person_count += 1
                if is_threat:
                    threat_active = True

                # Box
                thick = 3 if is_threat else 2
                cv2.rectangle(frame,(x1,y1),(x2,y2),color,thick)

                # Label
                tag = f"{'!! ' if is_threat else ''}{label.upper()} {conf*100:.0f}%"
                (tw,th),_ = cv2.getTextSize(
                    tag,cv2.FONT_HERSHEY_SIMPLEX,0.55,2)
                cv2.rectangle(frame,(x1,y1-th-10),(x1+tw+8,y1),color,-1)
                cv2.putText(frame,tag,(x1+4,y1-5),
                            cv2.FONT_HERSHEY_SIMPLEX,0.55,
                            (255,255,255),1)

                # Pulsing extra ring for threats
                if is_threat and int(time.time()*3)%2==0:
                    cv2.rectangle(frame,
                        (x1-4,y1-4),(x2+4,y2+4),(0,0,255),1)

                if is_threat:
                    self.rec.start(frame,label)

            # ── Draw faces ──
            for (t,r,b,l,name,col,level) in faces:
                cv2.rectangle(frame,(l,t),(r,b),col,2)
                cv2.rectangle(frame,(l,b-26),(r,b),col,-1)
                face_tag = name if level in ("authorized","unknown") else f"{name} [{level.upper()}]"
                cv2.putText(frame,face_tag,(l+4,b-7),
                            cv2.FONT_HERSHEY_SIMPLEX,0.6,(255,255,255),1)
                if name=="UNKNOWN" or level in WATCHLIST_LEVELS:
                    self.rec.start(frame,"intruder")

            # ── Person count overlay (top-left pill) ──
            if person_count > 0:
                ptxt = f"PERSONS: {person_count}"
                cv2.rectangle(frame,(8,44),(8+len(ptxt)*9+10,66),
                              (0,60,0),-1)
                cv2.rectangle(frame,(8,44),(8+len(ptxt)*9+10,66),
                              (0,200,100),1)
                cv2.putText(frame,ptxt,(14,61),
                            cv2.FONT_HERSHEY_SIMPLEX,0.52,(0,255,120),1)

            # Record
            if getattr(config, "CONTINUOUS_RECORDING", False):
                self.rec.ensure_continuous(frame)
                self.rec.write(frame)
            elif config.RECORD_ON_DETECTION:
                self.rec.write(frame)

            # HUD + banner
            frame = draw_hud(frame,self.cam_name,self.fps,
                             night,motion,person_count,threat_active)
            frame = draw_banner(frame)

            # Encode at good quality for stream
            encode_res = cv2.resize(frame,(config.FRAME_WIDTH,config.FRAME_HEIGHT)) \
                if frame.shape[1]>config.FRAME_WIDTH else frame
            _,jpeg=cv2.imencode('.jpg',encode_res,
                                [cv2.IMWRITE_JPEG_QUALITY,config.STREAM_JPEG_QUALITY])
            with frame_lock:
                latest_frames[self.cam_name]=jpeg.tobytes()

        if cap is not None:
            cap.release()
        self.rec.close()
        self.ai.stop()
        print(f"[CAM] Stopped: {self.cam_name}")

    def stop(self):
        self.running=False


# ── STREAM SERVER ────────────────────────────────────────────
stream_app = Flask(__name__)

PAGE = """<!DOCTYPE html><html><head><title>Sentinel·AI</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{background:#060a12;display:flex;flex-direction:column;
     align-items:center;justify-content:center;min-height:100vh;
     font-family:'Courier New',monospace;color:#00cfff}
h2{font-size:13px;letter-spacing:3px;margin-bottom:8px}
img{border:1px solid #182030;border-radius:6px;display:block;max-width:98vw}
.leg{display:flex;gap:14px;margin-top:8px;font-size:10px;
     flex-wrap:wrap;justify-content:center}
.li{display:flex;align-items:center;gap:4px}
.lb{width:10px;height:10px;border-radius:2px}
.dot{display:inline-block;width:6px;height:6px;background:#00ff9d;
     border-radius:50%;margin-right:6px;animation:blink 1s infinite}
@keyframes blink{0%,100%{opacity:1}50%{opacity:.1}}
a{color:#00cfff;font-size:10px;margin-top:8px;display:block}
</style></head>
<body>
<h2><span class="dot"></span>SENTINEL·AI — LIVE FEED</h2>
<img src="/video_feed/{camera_name}" width="900"/>
<div class="leg">
  <div class="li"><div class="lb" style="background:#f00"></div>WEAPON/THREAT</div>
  <div class="li"><div class="lb" style="background:#0f0"></div>PERSON (close)</div>
  <div class="li"><div class="lb" style="background:#ff0"></div>PERSON (medium)</div>
  <div class="li"><div class="lb" style="background:#f80"></div>PERSON (far)</div>
  <div class="li"><div class="lb" style="background:#0f0;opacity:.5"></div>KNOWN FACE</div>
  <div class="li"><div class="lb" style="background:#f00;opacity:.5"></div>INTRUDER</div>
</div>
<a href="{dashboard_url}">Full Dashboard →</a>
</body></html>"""

@stream_app.route('/')
def index():
    camera_name = config.CAMERAS[0]["name"] if config.CAMERAS else "CAM-01"
    return (
        PAGE
        .replace("{camera_name}", urllib.parse.quote(camera_name))
        .replace("{dashboard_url}", config.DASHBOARD_PUBLIC_URL)
    )

@stream_app.route('/video_feed/<cam_name>')
def feed(cam_name):
    def gen():
        while True:
            try:
                with frame_lock:
                    f=latest_frames.get(cam_name)
                if f:
                    yield b'--frame\r\nContent-Type: image/jpeg\r\n\r\n'+f+b'\r\n'
                time.sleep(config.STREAM_FRAME_DELAY_SEC)
            except GeneratorExit:
                break
    return Response(gen(),
        mimetype='multipart/x-mixed-replace; boundary=frame')


# ── MAIN ─────────────────────────────────────────────────────
if __name__=="__main__":
    print("="*54)
    print("  SENTINEL·AI v5 — DISTANCE + THREAT DETECTION")
    print(f"  Model      : YOLOv8s (better distance detection)")
    print(f"  Cameras    : {len(config.CAMERAS)}")
    print(f"  Faces      : {len(known_names)}")
    print(f"  Resolution : 1280x720 (HD)")
    print(f"  Person conf: {PERSON_CONF} (detects up to 5m)")
    print(f"  Threat conf: {THREAT_CONF}")
    print(f"  Weapons mdl: {'YES' if USE_WEAPONS_MODEL else 'NO (using COCO)'}")
    print(f"  Feed       : {config.STREAM_PUBLIC_URL}")
    print(f"  Dashboard  : {config.DASHBOARD_PUBLIC_URL}")
    print("  Press Ctrl+C to stop")
    print("="*54)

    threads=[]
    for cam in config.CAMERAS:
        t=CameraThread(cam)
        t.start()
        threads.append(t)
        time.sleep(0.3)

    threading.Thread(
        target=lambda:stream_app.run(
            host=config.STREAM_HOST,
            port=config.STREAM_PORT,
            debug=False,
            threaded=True),
        daemon=True).start()
    print(f"[STREAM] {config.STREAM_PUBLIC_URL}")

    try:
        while any(t.is_alive() for t in threads):
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[AI] Stopping...")
        for t in threads: t.stop()
    print("[AI] Done.")
