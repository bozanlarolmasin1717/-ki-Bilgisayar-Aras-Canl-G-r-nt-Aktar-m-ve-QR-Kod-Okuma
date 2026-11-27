"""Görev 1 Gönderici (PC-1 / Hava Aracı):
Ham kameradan (veya --test sentetik kaynağından) kare alır, sıkıştırılmamış ham
kare üzerinde QR kod çözer, GStreamer H.264/RTP/UDP ile videoyu gönderir ve
ZeroMQ PUB/PULL üzerinden telemetri + RTT/2 gecikme ölçümü yapar.
"""

if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import argparse
from collections import OrderedDict, deque
from datetime import datetime
import math
import signal
import sys
import threading
import time
from typing import Any

import cv2
import numpy as np
import qrcode
import zmq

from task1_live_qr import config
from task1_live_qr.qr_detector import QRDetector


class SyntheticQRGenerator:
    """Kamera olmadan üzerinde hareket eden gerçek QR kodlu 720p30 test karesi üretir."""

    PAYLOADS = (
        "IHA-GOREV1-TEST-QR-001",
        "IHA-GOREV1-TEST-QR-002",
    )

    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self._qr_images: list[np.ndarray] = [
            self._render_qr_bgr(payload) for payload in self.PAYLOADS
        ]
        self._base_bg = self._build_background(width, height)
        self._start_mono = time.monotonic()

    @staticmethod
    def _render_qr_bgr(payload: str) -> np.ndarray:
        qr = qrcode.QRCode(
            version=2,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=8,
            border=4,
        )
        qr.add_data(payload)
        qr.make(fit=True)
        pil_img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
        return np.array(pil_img)[:, :, ::-1].copy()

    @staticmethod
    def _build_background(width: int, height: int) -> np.ndarray:
        bg = np.full((height, width, 3), (32, 36, 44), dtype=np.uint8)
        for x in range(0, width, 80):
            cv2.line(bg, (x, 0), (x, height), (46, 52, 64), 1)
        for y in range(0, height, 80):
            cv2.line(bg, (0, y), (width, y), (46, 52, 64), 1)
        cv2.putText(
            bg,
            "IHA SENTETIK TEST KAYNAGI (H.264/UDP + RAW QR)",
            (28, 42),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.75,
            (180, 210, 255),
            2,
            cv2.LINE_AA,
        )
        return bg

    def next_frame(self, frame_id: int) -> np.ndarray:
        """Hareketli gerçek QR kod içeren sentetik BGR kare üretir."""
        frame = self._base_bg.copy()
        elapsed = time.monotonic() - self._start_mono

        qr_idx = int(elapsed // 4.0) % len(self._qr_images)
        qr_img = self._qr_images[qr_idx]
        qh, qw = qr_img.shape[:2]

        margin_x = 60
        margin_y = 85
        usable_w = max(1, self.width - qw - 2 * margin_x)
        usable_h = max(1, self.height - qh - margin_y - 40)

        pos_x = int(margin_x + (0.5 + 0.45 * math.sin(elapsed * 1.4)) * usable_w)
        pos_y = int(margin_y + (0.5 + 0.40 * math.cos(elapsed * 1.1)) * usable_h)

        frame[pos_y : pos_y + qh, pos_x : pos_x + qw] = qr_img

        clock_text = f"FRAME:{frame_id:06d}  TS:{datetime.now().strftime('%H:%M:%S.%f')[:-3]}"
        cv2.putText(
            frame,
            clock_text,
            (self.width - 420, 42),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            (160, 240, 180),
            2,
            cv2.LINE_AA,
        )
        return frame


class SharedTimingState:
    """Gönderim zaman damgalarını ve son hesaplanan RTT/2 ağ gecikmesini tutar."""

    def __init__(self, max_entries: int = 600) -> None:
        self._lock = threading.Lock()
        self._sent_ts: OrderedDict[int, float] = OrderedDict()
        self._max_entries = max_entries
        self._net_latency_ms: float | None = None

    def record_sent(self, frame_id: int, ts_perf: float) -> None:
        with self._lock:
            self._sent_ts[frame_id] = ts_perf
            while len(self._sent_ts) > self._max_entries:
                self._sent_ts.popitem(last=False)

    def handle_ack(self, frame_id: int, now_perf: float) -> float | None:
        with self._lock:
            sent_ts = self._sent_ts.pop(frame_id, None)
            if sent_ts is None:
                return None
            rtt_half_ms = round((now_perf - sent_ts) * 1000.0 / 2.0, 2)
            self._net_latency_ms = max(0.0, rtt_half_ms)
            return self._net_latency_ms

    def get_latency_ms(self) -> float | None:
        with self._lock:
            return self._net_latency_ms


def _ack_listener_loop(
    pull_sock: zmq.Socket,
    timing_state: SharedTimingState,
    stop_event: threading.Event,
) -> None:
    """Alıcıdan gelen frame_id ACK paketlerini dinleyip RTT/2 gecikmesini günceller."""
    poller = zmq.Poller()
    poller.register(pull_sock, zmq.POLLIN)

    while not stop_event.is_set():
        try:
            events = dict(poller.poll(timeout=100))
        except zmq.ZMQError:
            break

        if pull_sock not in events:
            continue

        while not stop_event.is_set():
            try:
                msg = pull_sock.recv_json(flags=zmq.NOBLOCK)
            except zmq.Again:
                break
            except (zmq.ZMQError, ValueError):
                break

            ack_id = msg.get("frame_id") if isinstance(msg, dict) else None
            if isinstance(ack_id, int):
                timing_state.handle_ack(ack_id, time.perf_counter())


def _open_camera(camera_index: int, width: int, height: int, fps: int) -> cv2.VideoCapture:
    """Ubuntu V4L2 10 FPS YUYV kilidini aşmak için MJPG FOURCC ile kamerayı açar."""
    cap = cv2.VideoCapture(camera_index, cv2.CAP_V4L2)
    if not cap.isOpened():
        cap = cv2.VideoCapture(camera_index)
    if not cap.isOpened():
        raise RuntimeError(f"Kamera açılamadı (index={camera_index}). 'v4l2-ctl --list-devices' ile kontrol edin.")

    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, fps)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    actual_fps = cap.get(cv2.CAP_PROP_FPS)
    fourcc_int = int(cap.get(cv2.CAP_PROP_FOURCC))
    fourcc_str = "".join(chr((fourcc_int >> (8 * i)) & 0xFF) for i in range(4))
    print(
        f"[SENDER] Kamera açıldı: /dev/video{camera_index} "
        f"({actual_w}x{actual_h} @ {actual_fps:.1f} FPS, FOURCC={fourcc_str})"
    )
    return cap


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Görev 1 Gönderici (PC-1): GStreamer H.264/UDP + Ham Kare QR + ZeroMQ Telemetri"
    )
    parser.add_argument(
        "--host",
        default=config.RECEIVER_IP,
        help=f"Alıcı IP adresi (varsayılan: {config.RECEIVER_IP}; Ethernet testi: 10.0.0.2)",
    )
    parser.add_argument(
        "--camera",
        type=int,
        default=config.CAMERA_INDEX,
        help=f"Kamera aygıt indeksi (varsayılan: {config.CAMERA_INDEX})",
    )
    parser.add_argument(
        "--bitrate",
        type=int,
        default=config.BITRATE_KBPS,
        help=f"x264enc hedef bitrate kbps (varsayılan: {config.BITRATE_KBPS})",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Kamera olmadan üzerinde hareket eden gerçek QR kodlu sentetik 720p30 yayın üretir",
    )
    parser.add_argument("--video-port", type=int, default=config.VIDEO_PORT, help="RTP/UDP video portu")
    parser.add_argument("--telemetry-port", type=int, default=config.TELEMETRY_PORT, help="ZMQ PUB portu")
    parser.add_argument("--ack-port", type=int, default=config.ACK_PORT, help="ZMQ PULL ACK portu")
    parser.add_argument("--width", type=int, default=config.FRAME_WIDTH, help="Kare genişliği")
    parser.add_argument("--height", type=int, default=config.FRAME_HEIGHT, help="Kare yüksekliği")
    parser.add_argument("--fps", type=int, default=config.TARGET_FPS, help="Hedef FPS")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    stop_event = threading.Event()

    def _handle_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    pipeline = config.build_sender_pipeline(
        host=args.host,
        port=args.video_port,
        bitrate=args.bitrate,
        key_int_max=args.fps,
    )
    print(f"[SENDER] GStreamer pipeline: {pipeline}")

    writer = cv2.VideoWriter(
        pipeline,
        cv2.CAP_GSTREAMER,
        0,
        float(args.fps),
        (args.width, args.height),
        True,
    )
    if not writer.isOpened():
        print(
            "[HATA] GStreamer VideoWriter açılamadı! OpenCV'nin python3-opencv (GStreamer: YES) "
            "olduğunu ve gstreamer1.0 eklentilerinin kurulu olduğunu doğrulayın.",
            file=sys.stderr,
        )
        return 1

    cap: cv2.VideoCapture | None = None
    synth_gen: SyntheticQRGenerator | None = None
    if args.test:
        synth_gen = SyntheticQRGenerator(args.width, args.height)
        print(f"[SENDER] Sentetik --test modu aktif ({args.width}x{args.height} @ {args.fps} FPS).")
    else:
        try:
            cap = _open_camera(args.camera, args.width, args.height, args.fps)
        except RuntimeError as exc:
            print(f"[HATA] {exc}", file=sys.stderr)
            writer.release()
            return 1

    ctx = zmq.Context()
    pub_sock = ctx.socket(zmq.PUB)
    pub_sock.setsockopt(zmq.SNDHWM, 10)
    pub_sock.setsockopt(zmq.LINGER, 0)
    pub_sock.bind(f"tcp://*:{args.telemetry_port}")

    pull_sock = ctx.socket(zmq.PULL)
    pull_sock.setsockopt(zmq.RCVHWM, 100)
    pull_sock.setsockopt(zmq.LINGER, 0)
    pull_sock.bind(f"tcp://*:{args.ack_port}")

    timing_state = SharedTimingState()
    ack_thread = threading.Thread(
        target=_ack_listener_loop,
        args=(pull_sock, timing_state, stop_event),
        name="ack-listener",
        daemon=True,
    )
    ack_thread.start()

    print(
        f"[SENDER] Yayın başladı -> Video UDP {args.host}:{args.video_port} | "
        f"ZMQ PUB *:{args.telemetry_port} | ZMQ ACK PULL *:{args.ack_port}"
    )

    detector = QRDetector()
    fps_window: deque[float] = deque(maxlen=60)
    frame_period = 1.0 / max(1, args.fps)
    next_deadline = time.perf_counter()
    last_log_mono = time.monotonic()
    frame_id = 0

    try:
        while not stop_event.is_set():
            frame_id += 1
            if synth_gen is not None:
                frame = synth_gen.next_frame(frame_id)
            else:
                assert cap is not None
                ret, frame = cap.read()
                if not ret or frame is None:
                    time.sleep(0.005)
                    continue
                if frame.shape[1] != args.width or frame.shape[0] != args.height:
                    frame = cv2.resize(frame, (args.width, args.height))

            qrs, qr_decode_ms = detector.detect(frame)

            now_perf = time.perf_counter()
            timing_state.record_sent(frame_id, now_perf)

            writer.write(frame)

            fps_window.append(now_perf)
            if len(fps_window) >= 2 and fps_window[-1] > fps_window[0]:
                sender_fps = (len(fps_window) - 1) / (fps_window[-1] - fps_window[0])
            else:
                sender_fps = 0.0

            net_latency_ms = timing_state.get_latency_ms()
            telemetry_msg = {
                "frame_id": frame_id,
                "sender_fps": round(sender_fps, 2),
                "qr_decode_ms": qr_decode_ms,
                "net_latency_ms": net_latency_ms,
                "qrs": qrs,
            }
            try:
                pub_sock.send_json(telemetry_msg, flags=zmq.NOBLOCK)
            except zmq.Again:
                pass

            now_mono = time.monotonic()
            if (now_mono - last_log_mono) >= 2.0:
                lat_txt = f"{net_latency_ms:.2f} ms" if net_latency_ms is not None else "N/A"
                qr_txt = ", ".join(item["data"] for item in qrs) if qrs else "-"
                print(
                    f"[SENDER] frame={frame_id} fps={sender_fps:.1f} "
                    f"qr_ms={qr_decode_ms:.2f} rtt/2={lat_txt} qr=[{qr_txt}]"
                )
                last_log_mono = now_mono

            if synth_gen is not None:
                next_deadline += frame_period
                sleep_sec = next_deadline - time.perf_counter()
                if sleep_sec > 0:
                    time.sleep(sleep_sec)
                elif sleep_sec < -2.0 * frame_period:
                    next_deadline = time.perf_counter()
    finally:
        print("\n[SENDER] Kapatılıyor, kaynaklar serbest bırakılıyor...")
        stop_event.set()
        ack_thread.join(timeout=1.0)
        if cap is not None:
            cap.release()
        writer.release()
        pub_sock.close(linger=0)
        pull_sock.close(linger=0)
        ctx.term()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
