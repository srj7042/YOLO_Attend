#!/usr/bin/env bash
# SmartAttend One-Click Run Script

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "=========================================================="
echo "          SmartAttend AI Attendance System (v4.0)"
echo "=========================================================="

# Check Python version
PYTHON_BIN="$(which python3 || which python)"
if [ -z "$PYTHON_BIN" ]; then
    echo "❌ Error: Python 3 not found in PATH."
    exit 1
fi

echo "✓ Using Python: $PYTHON_BIN ($($PYTHON_BIN --version))"

# Check dependencies
echo "✓ Checking dependencies..."
$PYTHON_BIN -c "import flask, flask_sqlalchemy, flask_login, flask_wtf, werkzeug, numpy, pandas, openpyxl, PIL, cv2" 2>/dev/null || {
    echo "⚠️  Missing core dependencies. Installing..."
    $PYTHON_BIN -m pip install --user -r requirements.txt
}

echo ""
echo "🚀 Starting SmartAttend server on http://127.0.0.1:5000"
echo "=========================================================="
echo "🔑 AVAILABLE SYSTEM CREDENTIALS (ROLE-BASED):"
echo "----------------------------------------------------------"
echo "1. MASTER ADMINISTRATOR:"
echo "   Username:  admin"
echo "   Password:  admin"
echo "   Access:    Full institutional & model management"
echo ""
echo "2. HEAD OF DEPARTMENT (HOD):"
echo "   Username:  HOD001"
echo "   Password:  hod123"
echo "   Name:      Dr. Robert Vance"
echo "   Access:    Department analytics, approvals & monitoring"
echo ""
echo "3. DIRECTOR:"
echo "   Username:  DIR001"
echo "   Password:  dir123"
echo "   Name:      Dr. Eleanor Sterling"
echo "   Access:    Executive macro dashboard & cross-department stats"
echo ""
echo "4. TEACHER / FACULTY:"
echo "   Username:  TCH001"
echo "   Password:  tch123"
echo "   Name:      Prof. Alan Turing"
echo "   Access:    Classes, deep scan attendance, photo reviews"
echo ""
echo "5. STUDENTS:"
echo "   Username:  TEST_STU_A  (or TEST_STU_B)"
echo "   Password:  password123"
echo "   Name:      Alice Student"
echo "   Access:    Attendance dashboard, photo verification submission"
echo "=========================================================="
echo ""

exec $PYTHON_BIN app.py
