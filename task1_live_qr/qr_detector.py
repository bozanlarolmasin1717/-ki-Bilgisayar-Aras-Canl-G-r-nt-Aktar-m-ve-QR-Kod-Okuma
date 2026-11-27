"""Sıkıştırılmamış ham kareler üzerinden pyzbar tabanlı QR kod çözümleme modülü."""

import time
from typing import Any

import cv2
import numpy as np
from pyzbar import pyzbar
from pyzbar.pyzbar import ZBarSymbol


class QRDetector:
    """OpenCV kareleri üzerinde QR kod tespiti yapan ve çözümleme süresini ölçen sınıf."""

    def __init__(self) -> None:
        self._symbols = [ZBarSymbol.QRCODE]

    def detect(self, frame: np.ndarray) -> tuple[list[dict[str, Any]], float]:
        """Verilen BGR veya gri karedeki QR kodları çözer ve (sonuçlar, decode_ms) döndürür."""
        t0 = time.perf_counter()

        if frame.ndim == 3:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        else:
            gray = frame

        decoded = pyzbar.decode(gray, symbols=self._symbols)
        results: list[dict[str, Any]] = []

        for obj in decoded:
            data = obj.data.decode("utf-8", errors="replace")
            x = int(obj.rect.left)
            y = int(obj.rect.top)
            w = int(obj.rect.width)
            h = int(obj.rect.height)
            rect = [x, y, w, h]

            if obj.polygon and len(obj.polygon) >= 3:
                polygon = [[int(pt.x), int(pt.y)] for pt in obj.polygon]
            else:
                polygon = [
                    [x, y],
                    [x + w, y],
                    [x + w, y + h],
                    [x, y + h],
                ]

            results.append(
                {
                    "data": data,
                    "polygon": polygon,
                    "rect": rect,
                }
            )

        decode_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return results, decode_ms
