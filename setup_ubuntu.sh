#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -eq 0 ]]; then
  echo "[HATA] Bu betigi dogrudan 'root' olarak veya 'sudo ./setup_ubuntu.sh' ile calistirmayin." >&2
  echo "       Sanal ortamin (.venv) root sahipliginde olusmamasi icin normal kullanici ile calistirin:" >&2
  echo "       ./setup_ubuntu.sh" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if ! command -v apt-get >/dev/null 2>&1; then
  echo "[HATA] 'apt-get' bulunamadi. Bu betik Ubuntu / Debian sistemler icindir." >&2
  exit 1
fi

if [[ -r /etc/os-release ]]; then
  OS_PRETTY="$(grep -E '^PRETTY_NAME=' /etc/os-release | cut -d= -f2- | tr -d '"')"
  echo "[BILGI] Isletim Sistemi: ${OS_PRETTY}"
fi

APT_PACKAGES=(
  gstreamer1.0-tools
  gstreamer1.0-plugins-base
  gstreamer1.0-plugins-good
  gstreamer1.0-plugins-bad
  gstreamer1.0-plugins-ugly
  gstreamer1.0-libav
  python3-opencv
  python3-venv
  libzbar0
  v4l-utils
  iperf3
  ethtool
  pv
  netcat-openbsd
  rsync
  openssh-client
  openssh-server
  nload
)

echo "[1/5] Sistem paketleri guncelleniyor ve APT bagimliliklari kuruluyor..."
sudo apt-get update
sudo apt-get install -y "${APT_PACKAGES[@]}"

echo "[2/5] Python sanal ortami (--system-site-packages) hazirlaniyor..."
if [[ -d ".venv" ]]; then
  if [[ ! -f ".venv/pyvenv.cfg" ]] || ! grep -q "include-system-site-packages = true" ".venv/pyvenv.cfg"; then
    echo "[UYARI] Mevcut .venv '--system-site-packages' olmadan olusturulmus; yeniden olusturuluyor..."
    rm -rf ".venv"
  fi
fi

if [[ ! -d ".venv" ]]; then
  python3 -m venv --system-site-packages .venv
fi

echo "[3/5] Sanal ortam ici pip paketleri kuruluyor (requirements.txt)..."
".venv/bin/python" -m pip install --upgrade pip
".venv/bin/python" -m pip install -r requirements.txt

echo "[4/5] PyPI OpenCV cakisma kontrolu yapiliyor..."
FORBIDDEN_OPENCV_PKGS=(
  opencv-python
  opencv-contrib-python
  opencv-python-headless
  opencv-contrib-python-headless
)
INSTALLED_FORBIDDEN=()
PIP_FREEZE_OUT="$(".venv/bin/python" -m pip list --format=freeze)"
for pkg in "${FORBIDDEN_OPENCV_PKGS[@]}"; do
  if grep -iq "^${pkg}==" <<<"${PIP_FREEZE_OUT}"; then
    INSTALLED_FORBIDDEN+=("${pkg}")
  fi
done

if [[ ${#INSTALLED_FORBIDDEN[@]} -gt 0 ]]; then
  echo "[UYARI] Yasakli PyPI OpenCV paketleri tespit edildi: ${INSTALLED_FORBIDDEN[*]}"
  echo "        Sistem 'python3-opencv' (GStreamer destekli) kullanilmasi icin kaldiriliyor..."
  ".venv/bin/python" -m pip uninstall -y "${INSTALLED_FORBIDDEN[@]}"
fi

echo "[5/5] Kurulum dogrulamasi calistiriliyor..."
".venv/bin/python" - <<'PY'
import re
import sys
import cv2

print(f"cv2.__version__ : {cv2.__version__}")
print(f"cv2.__file__    : {cv2.__file__}")

gst_lines = [line.strip() for line in cv2.getBuildInformation().splitlines() if "GStreamer" in line]
print("GStreamer bilgisi:", gst_lines)

if not any(re.search(r"GStreamer:\s+YES\b", line) for line in gst_lines):
    print("[HATA] OpenCV GStreamer destegi aktif degil (GStreamer: YES bulunamadi)!", file=sys.stderr)
    sys.exit(1)
PY

".venv/bin/python" -c "import pyzbar, zmq, qrcode; print('Python paketleri OK (pyzbar, pyzmq, qrcode)')"

gst-launch-1.0 --version

for gst_elem in x264enc avdec_h264 rtph264pay rtph264depay; do
  if ! gst-inspect-1.0 "${gst_elem}" >/dev/null 2>&1; then
    echo "[HATA] GStreamer eklentisi bulunamadi: ${gst_elem}" >&2
    exit 1
  fi
  echo "GStreamer eklentisi OK: ${gst_elem}"
done

echo "[BILGI] Kamera aygitlari (v4l2-ctl --list-devices):"
v4l2-ctl --list-devices || true

echo ""
echo "=================================================================="
echo "Kurulum basariyla tamamlandi!"
echo "Sanal ortami etkinlestirmek icin: source .venv/bin/activate"
echo "Gorev 2 (SSH/rsync alici modu) icin gerekirse SSH servisini acin:"
echo "  sudo systemctl enable --now ssh"
echo "=================================================================="
