"""Görev 1 Alıcı (PC-2 / Yer Kontrol İstasyonu):
GStreamer RTP/UDP H.264 akışını çözer, ZeroMQ SUB üzerinden telemetri alır,
belirli aralıklarla ACK dönerek RTT/2 ölçümünü tamamlar, OSD çizer ve
CSV metrik/QR kayıtlarını oluşturur.
"""

if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import argparse
from collections import deque
import csv
from datetime import datetime
from pathlib import Path
import signal
import sys
import threading
import time
from typing import Any

import cv2
import numpy as np
import zmq

from task1_live_qr import config


class TelemetryState:
    """Alıcı tarafında en güncel telemetri paketini iş parçacığı güvenli saklar."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest: dict[str, Any] = {}
        self._updated_mono: float = 0.0

    def update(self, msg: dict[str, Any]) -> None:
        with self._lock:
            self._latest = msg
            self._updated_mono = time.monotonic()

    def snapshot(self) -> tuple[dict[str, Any], float]:
        with self._lock:
            return dict(self._latest), self._updated_mono


def _telemetry_worker(
    sub_sock: zmq.Socket,
    push_sock: zmq.Socket,
    state: TelemetryState,
    stop_event: threading.Event,
    ack_interval: int,
) -> None:
    """ZeroMQ SUB ile en güncel telemetriyi alır ve her ACK_INTERVAL karede ACK döner."""
    poller = zmq.Poller()
    poller.register(sub_sock, zmq.POLLIN)
    last_acked_fid = 0

    while not stop_event.is_set():
        try:
            events = dict(poller.poll(timeout=50))
        except zmq.ZMQError:
            break

        if sub_sock not in events:
            continue

        try:
            msg = sub_sock.recv_json(flags=zmq.NOBLOCK)
        except zmq.Again:
            continue
        except (zmq.ZMQError, ValueError):
            continue

        if not isinstance(msg, dict):
            continue

        state.update(msg)
        fid = msg.get("frame_id")
        if isinstance(fid, int):
            if fid < last_acked_fid:
                last_acked_fid = 0
            if fid == 1 or (fid - last_acked_fid) >= ack_interval:
                try:
                    push_sock.send_json({"frame_id": fid}, flags=zmq.NOBLOCK)
                    last_acked_fid = fid
                except zmq.Again:
                    pass
                except zmq.ZMQError:
                    break


def _open_csv_writer(path: Path, header: list[str]) -> tuple[Any, Any]:
    """CSV dosyasını append modunda açar; dosya boşsa başlık satırını yazar."""
    needs_header = (not path.exists()) or path.stat().st_size == 0
    handle = path.open("a", newline="", encoding="utf-8")
    writer = csv.writer(handle)
    if needs_header:
        writer.writerow(header)
        handle.flush()
    return handle, writer


def draw_osd(
    frame: np.ndarray,
    telemetry: dict[str, Any],
    receiver_fps: float,
    unique_qr_count: int,
    stale: bool,
) -> np.ndarray:
    """Alınan kare üzerine QR poligonlarını ve yarı saydam telemetri HUD kutusunu çizer."""
    out = frame.copy()

    if not stale:
        for qr_item in telemetry.get("qrs", []) or []:
            poly_pts = qr_item.get("polygon")
            qr_text = str(qr_item.get("data", ""))
            if poly_pts and len(poly_pts) >= 3:
                pts = np.array(poly_pts, dtype=np.int32).reshape((-1, 1, 2))
                cv2.polylines(out, [pts], isClosed=True, color=(0, 255, 0), thickness=2)
                anchor_x = int(min(p[0] for p in poly_pts))
                anchor_y = int(min(p[1] for p in poly_pts))
            else:
                rect = qr_item.get("rect", [20, 40, 100, 100])
                anchor_x, anchor_y = int(rect[0]), int(rect[1])

            if qr_text:
                (tw, th), _ = cv2.getTextSize(qr_text, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
                text_x = max(8, anchor_x)
                text_y = max(th + 12, anchor_y - 8)
                cv2.rectangle(
                    out,
                    (text_x - 4, text_y - th - 6),
                    (text_x + tw + 6, text_y + 6),
                    (0, 0, 0),
                    -1,
                )
                cv2.putText(
                    out,
                    qr_text,
                    (text_x, text_y),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.6,
                    (0, 255, 0),
                    2,
                    cv2.LINE_AA,
                )

    sender_fps = telemetry.get("sender_fps")
    net_lat = telemetry.get("net_latency_ms")
    qr_ms = telemetry.get("qr_decode_ms")

    sender_fps_str = f"{float(sender_fps):.1f}" if isinstance(sender_fps, (int, float)) else "N/A"
    lat_str = f"{float(net_lat):.2f} ms" if isinstance(net_lat, (int, float)) else "N/A"
    qr_ms_str = f"{float(qr_ms):.2f} ms" if isinstance(qr_ms, (int, float)) else "N/A"

    lines = [
        f"Sender FPS       : {sender_fps_str}",
        f"Receiver FPS     : {receiver_fps:.1f}",
        f"Net Latency RTT/2: {lat_str}",
        f"QR Decode        : {qr_ms_str}",
        f"Total Unique QR  : {unique_qr_count}",
    ]

    overlay = out.copy()
    cv2.rectangle(overlay, (12, 12), (375, 165), (0, 0, 0), -1)
    cv2.addWeighted(overlay, 0.6, out, 0.4, 0, out)

    y = 38
    for line in lines:
        cv2.putText(
            out,
            line,
            (24, y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.58,
            (235, 245, 255),
            1,
            cv2.LINE_AA,
        )
        y += 27

    return out


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Görev 1 Alıcı (PC-2 / YKİ): GStreamer H.264/UDP + OSD + ZeroMQ ACK + CSV Log"
    )
    parser.add_argument(
        "--sender-ip",
        default=config.SENDER_IP,
        help=f"Gönderici IP adresi (varsayılan: {config.SENDER_IP}; Ethernet testi: 10.0.0.1)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Pencere açmadan yalnızca konsol ve CSV kayıtları ile çalıştırır",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Belirtilen saniye sonunda alıcıyı otomatik olarak kapatır",
    )
    parser.add_argument("--video-port", type=int, default=config.VIDEO_PORT, help="RTP/UDP video portu")
    parser.add_argument("--telemetry-port", type=int, default=config.TELEMETRY_PORT, help="ZMQ SUB portu")
    parser.add_argument("--ack-port", type=int, default=config.ACK_PORT, help="ZMQ PUSH ACK portu")
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=config.LOGS_DIR,
        help=f"CSV/Snapshot kayıt klasörü (varsayılan: {config.LOGS_DIR})",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    stop_event = threading.Event()

    def _handle_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    pipeline = config.build_receiver_pipeline(port=args.video_port)
    print(f"[RECEIVER] GStreamer pipeline: {pipeline}")

    cap = cv2.VideoCapture(pipeline, cv2.CAP_GSTREAMER)
    if not cap.isOpened():
        print(
            "[HATA] GStreamer VideoCapture açılamadı! OpenCV'nin python3-opencv (GStreamer: YES) "
            "olduğunu ve gstreamer1.0 eklentilerinin kurulu olduğunu doğrulayın.",
            file=sys.stderr,
        )
        return 1

    args.log_dir.mkdir(parents=True, exist_ok=True)
    qr_csv_path = args.log_dir / "qr_records.csv"
    metrics_csv_path = args.log_dir / "metrics.csv"

    qr_handle, qr_writer = _open_csv_writer(
        qr_csv_path,
        ["timestamp_iso", "frame_id", "qr_data", "qr_decode_ms", "net_latency_ms"],
    )
    metrics_handle, metrics_writer = _open_csv_writer(
        metrics_csv_path,
        ["timestamp_iso", "sender_fps", "receiver_fps", "net_latency_ms", "qr_decode_ms"],
    )

    ctx = zmq.Context()
    sub_sock = ctx.socket(zmq.SUB)
    sub_sock.setsockopt(zmq.CONFLATE, 1)
    sub_sock.setsockopt(zmq.LINGER, 0)
    sub_sock.setsockopt(zmq.SUBSCRIBE, b"")
    sub_sock.connect(f"tcp://{args.sender_ip}:{args.telemetry_port}")

    push_sock = ctx.socket(zmq.PUSH)
    push_sock.setsockopt(zmq.SNDHWM, 20)
    push_sock.setsockopt(zmq.LINGER, 0)
    push_sock.connect(f"tcp://{args.sender_ip}:{args.ack_port}")

    telemetry_state = TelemetryState()
    tel_thread = threading.Thread(
        target=_telemetry_worker,
        args=(sub_sock, push_sock, telemetry_state, stop_event, config.ACK_INTERVAL),
        name="telemetry-sub",
        daemon=True,
    )
    tel_thread.start()

    print(
        f"[RECEIVER] Dinlemede -> UDP :{args.video_port} | ZMQ SUB {args.sender_ip}:{args.telemetry_port} | "
        f"ZMQ ACK PUSH {args.sender_ip}:{args.ack_port} | headless={args.headless}"
    )

    fps_window: deque[float] = deque(maxlen=60)
    last_qr_logged_at: dict[str, float] = {}
    unique_qrs: set[str] = set()
    start_mono = time.monotonic()
    last_metric_log = start_mono
    last_console_log = start_mono
    frame_count = 0

    try:
        while not stop_event.is_set():
            now_mono = time.monotonic()
            if args.duration is not None and (now_mono - start_mono) >= args.duration:
                break

            ret, frame = cap.read()
            if not ret or frame is None:
                time.sleep(0.01)
                continue

            frame_count += 1
            now_perf = time.perf_counter()
            now_mono = time.monotonic()
            fps_window.append(now_perf)
            if len(fps_window) >= 2 and fps_window[-1] > fps_window[0]:
                receiver_fps = (len(fps_window) - 1) / (fps_window[-1] - fps_window[0])
            else:
                receiver_fps = 0.0

            telemetry, updated_mono = telemetry_state.snapshot()
            stale = (updated_mono == 0.0) or ((now_mono - updated_mono) > 1.0)
            now_iso = datetime.now().isoformat(timespec="milliseconds")

            if not stale:
                qrs = telemetry.get("qrs", []) or []
                frame_id_val = telemetry.get("frame_id", "")
                qr_decode_val = telemetry.get("qr_decode_ms", "")
                net_lat_val = telemetry.get("net_latency_ms")
                net_lat_csv = "" if net_lat_val is None else net_lat_val

                wrote_qr = False
                for qr_item in qrs:
                    qr_data = str(qr_item.get("data", "")).strip()
                    if not qr_data:
                        continue
                    unique_qrs.add(qr_data)
                    prev_ts = last_qr_logged_at.get(qr_data)
                    if prev_ts is None or (now_mono - prev_ts) >= config.QR_COOLDOWN_SEC:
                        qr_writer.writerow(
                            [now_iso, frame_id_val, qr_data, qr_decode_val, net_lat_csv]
                        )
                        last_qr_logged_at[qr_data] = now_mono
                        wrote_qr = True
                        print(f"[RECEIVER][QR] frame={frame_id_val} data={qr_data!r}")
                if wrote_qr:
                    qr_handle.flush()

            if (now_mono - last_metric_log) >= 1.0:
                sender_fps_val = telemetry.get("sender_fps", "") if not stale else ""
                net_lat_val = telemetry.get("net_latency_ms") if not stale else None
                qr_decode_val = telemetry.get("qr_decode_ms", "") if not stale else ""
                net_lat_csv = "" if net_lat_val is None else net_lat_val
                metrics_writer.writerow(
                    [now_iso, sender_fps_val, round(receiver_fps, 2), net_lat_csv, qr_decode_val]
                )
                metrics_handle.flush()
                last_metric_log = now_mono

            if (now_mono - last_console_log) >= 2.0:
                sfps = telemetry.get("sender_fps") if not stale else None
                lat = telemetry.get("net_latency_ms") if not stale else None
                qms = telemetry.get("qr_decode_ms") if not stale else None
                print(
                    f"[RECEIVER] rx_frames={frame_count} rx_fps={receiver_fps:.1f} "
                    f"tx_fps={sfps if sfps is not None else 'N/A'} "
                    f"rtt/2={f'{lat:.2f}ms' if isinstance(lat, (int, float)) else 'N/A'} "
                    f"qr_ms={qms if qms is not None else 'N/A'} unique_qr={len(unique_qrs)}"
                )
                last_console_log = now_mono

            if not args.headless:
                display = draw_osd(frame, telemetry, receiver_fps, len(unique_qrs), stale)
                cv2.imshow("IKI PC Canli Goruntu & QR (YKI)", display)
                key = cv2.waitKey(1) & 0xFF
                if key == ord("q"):
                    break
                if key == ord("s"):
                    snap_name = f"snapshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
                    snap_path = args.log_dir / snap_name
                    cv2.imwrite(str(snap_path), display)
                    print(f"[RECEIVER] Ekran görüntüsü kaydedildi: {snap_path}")

            if args.duration is not None and (time.monotonic() - start_mono) >= args.duration:
                break
    finally:
        print("\n[RECEIVER] Kapatılıyor, log dosyaları ve kaynaklar kapatılıyor...")
        stop_event.set()
        tel_thread.join(timeout=1.0)
        cap.release()
        if not args.headless:
            cv2.destroyAllWindows()
        qr_handle.flush()
        qr_handle.close()
        metrics_handle.flush()
        metrics_handle.close()
        sub_sock.close(linger=0)
        push_sock.close(linger=0)
        ctx.term()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
