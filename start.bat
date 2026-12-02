@echo off
cd /d %~dp0
if not exist .venv\Scripts\python.exe (
  python -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install -q -r requirements.txt
echo.
echo Patient:  http://localhost:8000/
echo Guardian: http://localhost:8000/guardian/
echo API docs: http://localhost:8000/docs
echo.
python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
