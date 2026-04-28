# 🅿️ SmartPark Pro

A real-time smart parking detection and management system built with Flask and YOLOv8. It detects vehicles from live webcam feeds or uploaded videos, tracks occupancy across multiple parking blocks, supports student reservations via Google login, and generates PDF reports.

---

## ✨ Features

- **Live vehicle detection** using YOLOv8 (cars, bikes, buses, trucks)
- **4 parking blocks** (A, B, C, D) with configurable capacities
- **Admin dashboard** — monitor all blocks, approve/reject reservations
- **Student portal** — Google OAuth login, view/create reservations
- **License plate recognition** via Plate Recognizer API
- **QR code reservations** — auto-generated QR for each booking
- **PDF reports** — generate daily occupancy reports by date
- **Push notifications** — browser alert when parking hits 80% capacity
- **Peak hour analytics** — visual graphs by time range
- **Zone picker tool** — draw parking zones on a custom image

---

## 📁 Project Structure

```
smartparking/
├── app.py                  ← Main Flask server
├── zone_picker.py          ← Draw parking zones on camera frame
├── requirements.txt
├── .env.example            ← Copy to .env and fill in secrets
├── GOOGLE_SETUP.md         ← Step-by-step Google OAuth guide
├── templates/
│   ├── index.html          ← Admin dashboard
│   ├── admin_login.html    ← Admin login page
│   ├── student.html        ← Student portal
│   ├── student_login.html  ← Student Google login page
│   └── verify.html         ← QR verification page
├── data/
│   ├── sample_frame.jpeg   ← Reference frame for zone drawing
│   ├── ZonePicker.png      ← Zone picker UI screenshot
│   └── parking_zone.json   ← (auto-created by zone_picker.py)
├── static/
│   └── icons/              ← PWA icons (optional)
├── database/
│   └── parking.db          ← SQLite DB (auto-created on first run)
├── output/                 ← Detection snapshots (auto-created)
├── reports/                ← PDF reports (auto-created)
└── uploads/                ← Uploaded videos (auto-created)
```

---

## ⚙️ Setup

### 1. Clone the repository

```bash
git clone https://github.com/YOUR_USERNAME/smartparking.git
cd smartparking
```

### 2. Create a virtual environment

```bash
python -m venv venv
source venv/bin/activate        # Linux/Mac
venv\Scripts\activate           # Windows
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Download YOLOv8 model weights

```bash
# Option A — automatic (runs on first launch)
# The app downloads yolov8n.pt automatically via ultralytics

# Option B — manual download
wget https://github.com/ultralytics/assets/releases/download/v0.0.0/yolov8n.pt
```

### 5. Set up environment variables

```bash
cp .env.example .env
```

Edit `.env` and fill in your values:

```env
ADMIN_PASSWORD=your_secure_password
GOOGLE_CLIENT_ID=your_google_client_id
GOOGLE_CLIENT_SECRET=your_google_client_secret
PLATE_RECOGNIZER_TOKEN=your_token_here
```

> See [GOOGLE_SETUP.md](GOOGLE_SETUP.md) for a free step-by-step Google OAuth guide.  
> Get a free Plate Recognizer token (2500 calls/month) at [platerecognizer.com](https://platerecognizer.com).

### 6. (Optional) Draw parking zones

If you have a custom camera angle, use the zone picker to define zones:

```bash
python zone_picker.py
```

This opens a GUI — draw polygons on your parking image and save `data/parking_zone.json`.

### 7. Run the server

```bash
python app.py
```

Open your browser at: **http://localhost:5000**

---

## 🔑 Login

| Role    | URL                          | Method         |
|---------|------------------------------|----------------|
| Admin   | `http://localhost:5000/`     | Username + Password |
| Student | `http://localhost:5000/student-login` | Google OAuth |

Default admin username: `admin`  
Default admin password: set via `ADMIN_PASSWORD` env variable

---

## 📸 How to Use

| Feature | Instructions |
|---------|-------------|
| Live Monitor | Dashboard → configure video source per block → click **Start All** |
| Reservations | Student portal → fill form → QR code auto-generated |
| Approve/Reject | Admin dashboard → Reservations tab |
| PDF Report | Reports tab → pick a date → click **Generate** |
| Analytics | Analytics tab → select time range → view peak hours |

---

## 🛠️ Configuration

Key settings in `app.py`:

```python
ADMIN_USERNAME   = "admin"          # Admin username
NUM_SLOTS        = 4                # Number of parking blocks
NOTIFY_THRESHOLD = 80               # Notification at X% capacity
CONFIDENCE       = 0.35             # YOLOv8 detection confidence

SLOT_CONFIG = {
    0: {"name": "Block A", "max_cars": 50, "max_bikes": 300},
    1: {"name": "Block B", "max_cars": 50, "max_bikes": 300},
    2: {"name": "Block C", "max_cars": 50, "max_bikes": 325},
    3: {"name": "Block D", "max_cars": 50, "max_bikes": 325},
}
```

---

## 📦 Tech Stack

| Layer | Technology |
|-------|-----------|
| Backend | Python, Flask |
| Detection | YOLOv8 (Ultralytics), OpenCV |
| Database | SQLite |
| Auth | Google OAuth 2.0 (Authlib) |
| LPR | Plate Recognizer API |
| Reports | ReportLab (PDF) |
| QR Codes | qrcode + Pillow |
| Frontend | HTML/CSS/JS (vanilla) |

---

## 🤝 Contributing

1. Fork the repository
2. Create a feature branch: `git checkout -b feature/your-feature`
3. Commit your changes: `git commit -m "Add your feature"`
4. Push to the branch: `git push origin feature/your-feature`
5. Open a Pull Request

---

## 📄 License

This project is open source and available under the [MIT License](LICENSE).
