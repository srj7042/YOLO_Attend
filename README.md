# 🎓 SmartAttend (`YOLO_Attend`)
### AI-Powered Facial Recognition Attendance & Student Training System

![Python](https://img.shields.io/badge/Python-3.9%2B-blue.svg)
![Flask](https://img.shields.io/badge/Flask-3.0.0-green.svg)
![YOLOv8](https://img.shields.io/badge/YOLO-v8-orange.svg)
![DeepFace](https://img.shields.io/badge/DeepFace-FaceNet-red.svg)
![OpenCV](https://img.shields.io/badge/OpenCV-Restoration-brightgreen.svg)
![Version](https://img.shields.io/badge/Version-v4.6-blueviolet.svg)
![Owner](https://img.shields.io/badge/Owner-srj7042-blueviolet.svg)
![License](https://img.shields.io/badge/License-Proprietary-red.svg)

**SmartAttend** is a full-stack, enterprise-grade AI attendance management platform designed for educational institutions. It automates classroom attendance by detecting and identifying faces in group classroom photographs using **YOLOv8** computer vision, **OpenCV image restoration**, and **DeepFace / FaceNet** biometric embeddings.

---

## 👤 Repository Owner & Maintainer
- **Owners**:
- **Suraj Jaiswal** ([@srj7042](https://github.com/srj7042))
- **Sujal Kumar** ([@sujalkumar1029-gif](https://github.com/sujalkumar1029-gif))
- **Repository**: [https://github.com/srj7042/YOLO_Attend.git](https://github.com/srj7042/YOLO_Attend.git)

---

## 🌟 Key Features

### 1. 🤖 AI Attendance Marking (YOLOv8 + OpenCV + DeepFace)
- **High-Resolution Crowd Detection**: Uses YOLOv8 Medium (`yolov8m.pt`) with adaptive resolution scaling (`imgsz=1280` or `1536`) to accurately localize students in dense classroom rows.
- **Blur & Low-Light Image Restoration**:
  - **Adaptive Unsharp Masking**: Sharpens blurred photos using unsharp masking ($1.6 \times I - 0.6 \times \text{GaussianBlur}(I)$) based on Laplacian variance blur scoring.
  - **CLAHE Lighting Normalization**: Applies Contrast Limited Adaptive Histogram Equalization on LAB color space to equalize dim lighting.
  - **Bicubic Crop Upscaling**: Automatically rescales small or distant face crops ($<160\times 160\text{px}$) to standard resolution with edge enhancement.
  - **OpenCV Haar Cascade Fallback**: Auto-triggers Haar Cascade frontal face detection if YOLO yields zero boxes on extremely blurry images.
- **Deep Biometric Embeddings**: Generates 128-dimensional L2-normalized facial vectors via FaceNet.
- **Vectorized BLAS Cosine Search (`StudentBiometricIndex`)**: Stacks all enrolled student face encodings into a single contiguous matrix in memory and performs a single BLAS matrix dot product (`(N_detected, 128) @ (128, Total_Enrolled)`), evaluating hundreds of biometric vectors in under 5 milliseconds.
- **Calibrated Matching Thresholds**: Calibrated cosine similarity threshold ($\ge 0.55$; Deep Scan $\ge 0.58$) with ensemble top-3 scoring and 1-to-1 greedy face allocation.
- **Asynchronous Processing with Live Modal Progress**: Offline attendance execution via `AttendanceJobManager` (`ThreadPoolExecutor`), eliminating HTTP request timeouts and streaming live detection, extraction, and matching progress to the browser modal.
- **WebP Storage & Fast Thumbnails**: Automatically converts uploaded photos into lightweight WebP format and creates 160×160 thumbnails for fast loading across dashboards.
- **Deep Scan Retry**: Enhanced secondary scan pass with lower detection thresholds (`conf=0.12`) and expanded crop padding (`pad=20`px) for difficult lighting or partial face occlusions.

### 2. 📸 Biometric Training & Image Requirements
- **Student Registration (Training)**:
  - **Minimum Required**: **1 photo** (2–4 photos recommended).
  - **Multi-Stage Augmentation**: Generates 4 L2-normalized embeddings per crop (Original, Horizontal Mirroring, CLAHE Lighting, Unsharp Masking). Even a 1–2 photo upload yields 4–8 distinct biometric profile vectors in the database.
- **Classroom Attendance Marking**:
  - **Minimum Required**: **1 wide-angle classroom photo** (2–3 photos recommended for large lecture halls to prevent student occlusion).

### 3. 🧠 Student AI Training Center (Admin Panel)
- **Dynamic Student Dataset Grid**: View all registered students with real-time biometric training statuses (`Trained`, `Training`, `Not Trained`).
- **Per-Student Photo Management**: Drag-and-drop multiple facial photos per student with isolated storage (`uploads/training_images/student_<id>/`).
- **Individual & Bulk Training**: One-click single student training or batch "Train All Students" across the entire institution.
- **Dynamic Multi-Filters**: Client-side filtering by Department, Class/Division, Training Status, and Search.

### 4. 📋 Student Registration & Verification Workflow
- **Application Queue**: Multi-tab interface separating `Pending Applications`, `Verified Students`, `Add Student`, and `CSV Upload`.
- **Automatic Identity Generation**: Auto-generates official branch registration numbers (`ACSE`, `ACOE`, `AIFT`) and roll numbers upon verification.
- **Bulk CSV Import & Preview**: Validates schema integrity, email/phone uniqueness, and branch assignments.

### 5. 👥 Role-Based Access Control (RBAC)
- **Master Admin**: Institutional oversight, Department & Division management, Staff approvals, Student Training Center, Permissions matrix, and Audit Logging.
- **Director / Dean**: Executive cross-department statistics, faculty performance indicators, and institutional trends.
- **HOD (Head of Department)**: Department-level class performance analytics and subject oversight.
- **Teacher**: Lecture scheduling, classroom image upload & AI attendance processing, manual overrides, discrepancy tracking, and CSV/Excel exports.
- **Student**: Personal attendance ledger, monthly participation charts, and subject-wise breakdown.

### 6. 📊 Analytics & Reporting
- Real-time weekly participation trends powered by **Chart.js**.
- One-click export to **CSV** and **Excel** for division-wise and subject-wise attendance ledgers.

### 7. 🗓️ Faculty Personal Timetable Console
- **Dedicated Timetable View (`/teacher/timetable`)**: Complete weekly schedule matrix (Monday–Saturday, Periods 1–7 + Recess) strictly isolated to the logged-in teacher/faculty member.
- **Today's Live Schedule Hero**: Dynamic dashboard widget highlighting the teacher's active classes for the current day with direct shortcuts to mark attendance.
- **Timetable REST API (`/teacher/api/my-timetable`)**: Provides structured JSON payloads for seamless frontend or mobile integrations.

### 8. ⚡ CyberVidya Style Attendance Marking
- **Dual-Mode Attendance Console**: Seamlessly toggle between **CyberVidya Roll-Call Grid** and **Vision AI Scanner**.
- **1-Click Batch Operations**: Rapid "Mark All Present", "Mark All Absent", and instant synchronization to save faculty time.
- **3-Way Segmented Switchers `[ P | A | OD ]`**: High-contrast, tactile status toggles with live presence counters and attendance percentage chips.
- **Topic Covered & Lecture Slot Logging**: Records specific syllabus topic covered along with the assigned lecture period slot into `attendance_records.topic_covered`.
- **Integrated OD & Hackathon Approvals**: Full modal workflow for On-Duty approvals with mandatory remarks and audit history.

### 9. 🏢 Department-wise Student Segregation & Class Allotment
- **Direct Department Linkage**: Direct foreign key relation (`students.department_id`) ensuring strict department isolation and robust reporting.
- **Department-wise Segregation**: Instant department filtering and visual badges across admin student registration, rosters, and attendance sheets.
- **Department-wise Class Allotment (`/admin/allot-class-department`)**: Admin functionality to allot or transfer classes under departments, cascading department updates to all enrolled students and timetable schedules.

### 10. 📋 Institutional Detention & Monthly Attendance Register
- **Institutional Detention Workflow (`/hod/detention-list`, `/teacher/defaulters`)**: Automated threshold categorization with borderline AI review and disciplinary action logging.
- **CyberVidya Monthly Attendance Register (`/teacher/monthly-register`)**: Month-at-a-glance roll sheet with visual presence percentages and export capabilities.
- **Timetable Clash Detection & Bulk CSV Onboarding**: Real-time faculty and classroom conflict checks with automated CSV timetable ingestion.
- **Biometric Anti-Spoofing & Replay Attack Protection**: Liveness texture evaluation for digital screen and photo replay prevention during classroom attendance.

### 11. 📚 Academic Curriculum Management
- **University Teaching & Evaluation Schemes (`/hod/curriculum`)**: Manage institutional, department, program, academic year, semester (1–8), and section curricula with **L/T/P** weekly hours, configurable credits, and **TAE/CAE/ESE/INT/EXT** evaluation marks.
- **Version History & Archival Protection**: Immutable `CurriculumVersionLog` snapshots on every change; blocks permanent deletion of courses referenced by historical attendance records and supports safe archiving.
- **Operational Subject Sync & CSV/Excel Import-Export**: Downloadable CSV/Excel templates, row-by-row validation preview, transactional import, export, and one-click sync to class `Subject` records without duplicates.
- **Role-Scoped Views**: Class Teachers view their assigned division's curriculum (`/teacher/class-curriculum`), and Students have read-only access to their enrolled class curriculum (`/student/curriculum`).

### 12. 🧪 Dynamic Practical Batch Management
- **Per-Subject, Per-Division Configuration (`/hod/practical-batches/<subject_id>`)**: Independently configure batch counts and naming conventions for Practical and Theory + Practical subjects (Theory-only subjects remain excluded).
- **Deterministic Balanced Allocation**: Distributes eligible enrolled students using `baseSize = floor(N / B)` and `remainder = N % B` across the first batches, with **Preview Before Confirmation** and transactional persistence.
- **Enrollment Drift Reconciliation & Transfers**: Detects newly enrolled or departed students, supports incremental reconciliation or explicit rebalancing, allows manual student transfers with `AllocationAuditLog` trails, and preserves historical attendance linked to original `batch_id` and `allocation_version`.
- **Timetable, Class Teacher & YOLO Attendance Integration**: Schedule separate practical timetable slots (distinct faculty, lab/room, and time) per batch; Class Teachers view division batches (`/teacher/class-batches`, with reassignment gated by HOD permission); YOLO attendance sessions scoped to a `batch_id` restrict recognition strictly to that batch's roster.

### 13. 🔍 Enhanced Admin & HOD Directory Controls
- **HOD Subject Management (`/hod/subjects`)**: Year/Class selector blocks, multi-class subject creation, `Theory` / `Practical` / `Elective` categorization, and inline Edit/Delete actions.
- **Multi-Branch HOD Students Directory (`/hod/students`)**: Cross-branch visibility with quick branch pills, Filter button, and alphabetical sorting by student name (`A–Z`) across directories and filter dropdowns (`Name (Code)`).
- **Admin Dashboard, Analytics & Settings**: Dynamic department branch filters, `FY/SY/TY/Final` attendance trends API, multi-parameter Analytics filter bar, and Forgot Password / password management in Admin Settings.

---

## 🏗️ System Architecture

```
┌────────────────────────────────────────────────────────┐
│                   WEB CLIENT BROWSER                   │
│   (Admin / Teacher / HOD / Director / Student Portals) │
└───────────────────────────┬────────────────────────────┘
                            │  HTTP / REST APIs
┌───────────────────────────▼────────────────────────────┐
│                    FLASK APPLICATION                   │
│  ┌───────────────┐ ┌───────────────┐ ┌───────────────┐ │
│  │   routes/     │ │   routes/     │ │   routes/     │ │
│  │   auth.py     │ │   admin.py    │ │   teacher.py  │ │
│  └───────────────┘ └───────────────┘ └───────────────┘ │
│  ┌───────────────┐ ┌───────────────┐ ┌───────────────┐ │
│  │   routes/     │ │   routes/     │ │   routes/     │ │
│  │   hod.py      │ │  director.py  │ │   student.py  │ │
│  └───────────────┘ └───────────────┘ └───────────────┘ │
│                           │                            │
│  ┌────────────────────────▼─────────────────────────┐  │
│  │              AI COMPUTER VISION ENGINE           │  │
│  │  enhance_image_quality ──► Unsharp Mask + CLAHE  │  │
│  │  ai/detector.py        ──► YOLOv8 + Haar Cascade │  │
│  │  ai/recognizer.py      ──► DeepFace FaceNet 128-d│  │
│  │  Cosine Matrix Match   ──► Vectorized Similarity │  │
│  └──────────────────────────────────────────────────┘  │
│                           │                            │
│  ┌────────────────────────▼─────────────────────────┐  │
│  │              DATABASE & PERSISTENCE              │  │
│  │  SQLite / MySQL (via Flask-SQLAlchemy)           │  │
│  │  Users · Students · Departments · Classes        │  │
│  │  StudentTrainingImages · AttendanceRecords       │  │
│  └──────────────────────────────────────────────────┘  │
└────────────────────────────────────────────────────────┘
```

---

## 🛠️ Complete Technology Stack

| Layer | Technology | Version / Spec | Purpose in SmartAttend |
|---|---|---|---|
| **Backend Web Framework** | **Python** | `3.9` - `3.14+` | Core programming language |
| | **Flask** | `>= 3.0.0` | Lightweight WSGI web application framework & REST routing |
| | **Werkzeug** | `>= 3.0.1` | HTTP utilities, secure filename validation, password hashing |
| | **Flask-Login** | `>= 0.6.3` | User session management and RBAC authentication |
| | **Flask-WTF / WTForms** | `>= 1.2.1` | Form validation and CSRF protection |
| **Object & Face Detection** | **Ultralytics YOLOv8** | `YOLOv8m` (`yolov8m.pt`) | Deep learning object detector for dense crowd & classroom student localization (`classes=[0]`) |
| | **OpenCV Haar Cascade** | `haarcascade_frontalface_default` | Secondary fallback face detector for severely blurred images |
| **Face Recognition & Biometrics** | **DeepFace** | `>= 0.0.90` | Unified face recognition pipeline wrapper |
| | **FaceNet** | 128-dimensional | Google FaceNet architecture mapping facial crops into $L_2$-normalized unit hypersphere vectors |
| | **TensorFlow** | `>= 2.15.0` | Deep learning backbone executing FaceNet weight graphs |
| | **tf-keras** | `>= 2.15.0` | Legacy Keras execution layer with custom runtime compatibility shim |
| **Computer Vision & Image Restoration** | **OpenCV (`cv2`)** | `>= 4.8.0` | Laplacian blur detection, CLAHE contrast adjustment, unsharp masking, bicubic upscaling |
| | **Pillow (PIL)** | `>= 10.0.0` | WebP compression (saving ~70% disk space), EXIF orientation handling, 160×160 avatar generation |
| **High-Performance Vector Math** | **NumPy** | `>= 1.24.0` | BLAS-accelerated matrix multiplication (`StudentBiometricIndex`) for instant cosine similarity search |
| **Asynchronous Job Management** | **Python ThreadPoolExecutor** | Built-in concurrent worker | Non-blocking background worker (`AttendanceJobManager`) preventing HTTP request timeouts |
| **Database & Persistence** | **Flask-SQLAlchemy** | `>= 3.1.1` | Declarative ORM abstraction layer |
| | **SQLite / PostgreSQL / MySQL** | `psycopg2-binary>=2.9.9` | Relational database storage for users, classes, biometrics, and attendance logs |
| **Data Processing & Export** | **Pandas** | `>= 2.0.0` | Tabular data manipulation for student ledgers and reports |
| | **OpenPyXL** | `>= 3.1.0` | Automated styled Microsoft Excel (`.xlsx`) ledger export |
| **Frontend UI / UX** | **Jinja2** | Integrated | Server-rendered dynamic HTML templates |
| | **Vanilla CSS Design Tokens** | Custom Glassmorphism | Dark/light hybrid theme with smooth micro-animations and zero bloat |
| | **FontAwesome** | `v6.5` | Iconography throughout all 5 role dashboards |
| | **Chart.js** | `v4.4` | Interactive SVG/Canvas charts for institutional attendance metrics and trends |

---

## 📂 Project Structure

```
YOLO_Attend/
├── ai/
│   ├── detector.py             # YOLOv8 face detection, OpenCV blur restoration & vector extraction
│   └── recognizer.py           # Cosine matching engine & batch embedding generator
├── routes/
│   ├── admin.py                # Admin portal, student training, staff & dept management
│   ├── auth.py                 # Login, registration, session management
│   ├── teacher.py              # Attendance marking, timetable, manual overrides
│   ├── student.py              # Student dashboard & personal attendance
│   ├── hod.py                  # Departmental oversight & analytics
│   └── director.py             # Executive dashboard & institute analytics
├── templates/
│   ├── base.html               # Master layout with responsive sidebar & theme tokens
│   ├── admin/
│   │   ├── student_training.html # Student AI Training Center (Dataset & YOLO Training)
│   │   ├── student_registration.html # Student applications & verification
│   │   ├── dashboard.html      # Admin overview & system metrics
│   │   ├── analytics.html      # Institutional reports
│   │   ├── staff_log.html      # Faculty management & class division mapping
│   │   ├── approvals.html      # Staff account & subject approval requests
│   │   └── permissions.html    # RBAC permissions matrix
│   ├── teacher/                # Teacher attendance & lecture management views
│   ├── student/                # Student attendance portal
│   ├── hod/                    # HOD department, curriculum, subjects & practical batch views
│   ├── director/               # Director executive views
│   └── auth/                   # Authentication & login templates
├── migrations/
│   └── safe_migrate.py         # Idempotent schema migrations, indexes & rollback helpers
├── uploads/
│   └── training_images/        # Isolated per-student dataset image storage
├── utils/
│   ├── auth_utils.py           # Permission helpers & role-based redirection
│   ├── hod_service.py          # HOD scoping, faculty allotments & student search
│   ├── curriculum_service.py   # Curriculum validation, versioning, sync & CSV/Excel import-export
│   └── batch_service.py        # Practical batch balancing, reconciliation & audit service
├── models.py                   # SQLAlchemy database schemas & helper methods
├── app.py                      # Application factory, blueprint registration & seeders
├── config.py                   # Database & application configurations
├── extensions.py               # Shared DB & LoginManager instances
├── download_models.py          # Script to pre-download YOLOv8 weights
├── test_accuracy.py            # Quality check & detection benchmark script
├── requirements.txt            # Python dependencies
└── README.md                   # Project documentation
```

---

## 🚀 Getting Started

### 1. Prerequisites
- **Python 3.9+** (Python 3.10 / 3.11 recommended)
- **Git**
- **pip** package manager

### 2. Clone Repository
```bash
git clone https://github.com/srj7042/YOLO_Attend.git
cd YOLO_Attend
```

### 3. Create & Activate Virtual Environment
```bash
# macOS / Linux
python3 -m venv venv
source venv/bin/activate

# Windows
python -m venv venv
venv\Scripts\activate
```

### 4. Install Dependencies
```bash
pip install -r requirements.txt
```

### 5. Download YOLO Weights & Initialize Models
```bash
python download_models.py
```
*(Alternatively, YOLOv8 will automatically download `yolov8m.pt` upon first execution).*

### 6. Run the Application
```bash
python app.py
```
Access the application in your browser at: **`http://127.0.0.1:3000`**

---

## 🔐 Default Demo Accounts

Upon initial startup, the database is pre-seeded with role-based demo accounts:

| Role | Username | Password | Notes |
|---|---|---|---|
| **Admin** | `admin` | `admin` | Full Master Admin access |
| **Director** | `DIR001` | `dir123` | Executive institute reports |
| **HOD** | `HOD001` | `hod123` | Head of CSE Department |
| **Teacher** | `TCH001` | `tch123` | Prof. Alan Turing |
| **Student** | `STU101` | `101` | Alex Morgan (Roll: 101) |

---

## 📖 How to Use Student Training

1. Log in as an **Admin** (`admin` / `admin`).
2. Click **Student Training** in the sidebar.
3. Use the top filters (Department, Class, Status, Search) to locate any student.
4. Click **Manage Photos** on a student card:
   - Drag and drop or browse 1–4 facial photos per student.
   - Preview uploaded dataset photos or delete poor-quality images.
5. Click **Train Student** to extract YOLO + FaceNet embeddings for that student, or click **Train All Students** on the top-right to batch-train the entire institution.
6. Once marked as **Trained**, teachers can immediately upload classroom photos to identify those students during lecture attendance!

---

## 🧪 Testing & Verification

Run the complete automated test suites (covering Academic Curriculum Management, Dynamic Practical Batches, CyberVidya attendance, faculty timetable, detention, department segregation, photo verification, and HOD workflows):
```bash
pytest test_curriculum_management.py test_practical_batches.py test_detention_and_addons.py -v
python -m unittest test_cybervidya_and_timetable.py test_approved_attendance.py test_hod_and_class_teacher_allotment.py test_photo_verification_workflow.py
```

Run the accuracy diagnostic script to test quality scoring, unsharp blur sharpening, detection, and face encoding on sample classroom images:
```bash
python test_accuracy.py path/to/classroom_photo.jpg
```
---

## 📄 License & Proprietary Terms

**Copyright © 2026 Suraj Jaiswal. All Rights Reserved.**

This repository and project (`SmartAttend` / `YOLO_Attend`) are distributed under a **proprietary, All Rights Reserved** license. It is **not** an open-source project and is not licensed under the MIT License, Apache License, GPL, or any copyleft license.

- **No Public Permission**: No general, implied, or public permission is granted to copy, download, clone, modify, distribute, sublicense, publish, or commercially exploit this software or any part thereof without prior explicit written permission from the copyright owner, **Suraj Jaiswal**.
- **Authorized Collaboration Only**: Collaboration, code contributions, and development work are strictly permitted only for individually authorized contributors who have obtained prior explicit written authorization from Suraj Jaiswal, within the agreed-upon scope of permission.
- **Contributor Guidelines**: To request authorization to contribute or collaborate, please review [CONTRIBUTING.md](CONTRIBUTING.md).
- **Full License**: For complete licensing terms, restrictions, and liability disclaimers, please see the [LICENSE](LICENSE) file.

### 🧩 Third-Party Open-Source Attribution
This software interfaces with and utilizes third-party open-source libraries, computer vision frameworks, and pre-trained deep learning models (such as OpenCV, DeepFace, FaceNet, PyTorch, Flask, and Ultralytics YOLO). Each third-party component remains subject to its original open-source license and copyright terms. This proprietary license applies to the custom source code and architectural implementation created by the copyright owner and does not supersede or override third-party open-source rights or licenses.

For commercial licensing or collaboration authorization, please contact **Suraj Jaiswal** ([@srj7042](https://github.com/srj7042)).
