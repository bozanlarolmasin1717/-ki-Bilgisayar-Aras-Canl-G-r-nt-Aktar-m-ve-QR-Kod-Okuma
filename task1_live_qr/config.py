"""Görev 1 için merkezi ağ, video, GStreamer pipeline ve kayıt ayarları."""

from pathlib import Path

RECEIVER_IP = "127.0.0.1"
SENDER_IP = "127.0.0.1"
VIDEO_PORT = 5000
TELEMETRY_PORT = 5001
ACK_PORT = 5002
CAMERA_INDEX = 0
FRAME_WIDTH = 1280
FRAME_HEIGHT = 720
TARGET_FPS = 30
BITRATE_KBPS = 2000
QR_COOLDOWN_SEC = 3.0
ACK_INTERVAL = 10

LOGS_DIR = Path(__file__).resolve().parent / "logs"


def build_sender_pipeline(
    host: str = RECEIVER_IP,
    port: int = VIDEO_PORT,
    bitrate: int = BITRATE_KBPS,
    key_int_max: int = TARGET_FPS,
) -> str:
    """Gönderici (PC-1) için GStreamer appsrc -> x264enc -> RTP/UDP pipeline string'ini üretir."""
    return (
        f"appsrc ! videoconvert ! "
        f"x264enc tune=zerolatency speed-preset=ultrafast bitrate={bitrate} key-int-max={key_int_max} ! "
        f"rtph264pay config-interval=1 pt=96 ! "
        f"udpsink host={host} port={port} sync=false"
    )


def build_receiver_pipeline(port: int = VIDEO_PORT) -> str:
    """Alıcı (PC-2) için GStreamer udpsrc -> rtph264depay -> avdec_h264 -> appsink pipeline string'ini üretir."""
    return (
        f'udpsrc port={port} caps="application/x-rtp,media=video,clock-rate=90000,'
        f'encoding-name=H264,payload=96" ! '
        f"rtph264depay ! avdec_h264 ! videoconvert ! "
        f"appsink max-buffers=1 drop=true sync=false"
    )
