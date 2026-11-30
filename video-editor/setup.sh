#!/usr/bin/env bash
# sketchcut 환경 설치 — 클라우드 세션이 새로 시작될 때마다 1회 실행 (멱등)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! command -v ffmpeg >/dev/null; then
  apt-get update -q && apt-get install -y -q ffmpeg
fi
if ! fc-list :lang=ko 2>/dev/null | grep -qi "Noto Sans CJK"; then
  apt-get install -y -q fonts-noto-cjk || (apt-get update -q && apt-get install -y -q fonts-noto-cjk)
fi

BSP=""
python3 -m pip install --help 2>/dev/null | grep -q -- "--break-system-packages" && BSP="--break-system-packages"
# non-headless opencv-python (5.x) shadows cv2 and lacks CascadeClassifier → keep only headless 4.x
python3 -m pip uninstall -y -q $BSP opencv-python >/dev/null 2>&1 || true
python3 -m pip install -q $BSP -r "$HERE/requirements.txt"
python3 -m pip install -q $BSP --no-deps "scenedetect>=0.6.4"

python3 - <<'EOF'
import cv2, librosa, scenedetect, opentimelineio, gdown
assert hasattr(cv2, "CascadeClassifier"), "opencv 4.x headless 필요"
print("sketchcut 준비 완료:", "opencv", cv2.__version__, "librosa", librosa.__version__,
      "scenedetect", scenedetect.__version__, "otio", opentimelineio.__version__)
EOF
