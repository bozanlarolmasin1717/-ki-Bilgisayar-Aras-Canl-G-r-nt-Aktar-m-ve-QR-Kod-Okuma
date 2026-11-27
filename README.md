# İki Bilgisayar Arası Canlı Görüntü Aktarımı, QR Okuma ve Ethernet Dosya Transferi

**Çelebi Faz 1 Tamamlama Projesi** — Ubuntu 24.04 üzerinde çalışan **PC-1 (Hava Aracı / Gönderici)** ile **PC-2 (Yer Kontrol İstasyonu / Alıcı)** arasında canlı video + QR okuma ve görev sonrası yüksek hızlı Ethernet dosya transferi sistemi.

## Mimari Özeti

```text
PC-1 (Gönderici)                                            PC-2 (Alıcı / YKİ)
────────────────                                            ──────────────────
V4L2 MJPG Kamera 720p30 ─► GStreamer H.264/RTP/UDP (:5000) ─► GStreamer avdec_h264 ─► pyzbar QR + OSD + CSV
ZeroMQ PUB (:5001)       ──────────────── TCP ─────────────► ZeroMQ SUB (Sender FPS & RTT/2)
ZeroMQ PULL (:5002)      ◄─────────────── TCP ───────────── ZeroMQ PUSH (Her 10 karede ACK → RTT/2)

Görev 2 (Ethernet Dosya Transferi):
PC-1 ──[ optimize rsync (SSH AES-128-GCM, Compression=no) | iperf3 | SCP | Netcat+pv | HTTP ]──► PC-2 + sha256sum
```

## Neden Bu Mimariyi Seçtik?

1. **GStreamer + H.264/RTP/UDP (`x264enc tune=zerolatency speed-preset=ultrafast`):**
   - Sıkıştırılmamış 720p30 video **~664 Mbps** tutarken H.264 (`2000 kbps`) **~330× küçültme** ile **~2 Mbps** bant genişliğinde akar; Wi-Fi / Rocket 5AC / Ethernet hatlarını boğmaz.
   - Saf UDP yerine **RTP (`rtph264pay config-interval=1`)** büyük kareleri 1500 B MTU paketlerine bölüp sıraya dizer ve sonradan bağlanan alıcıda görüntüyü anında açar.
   - Alıcıdaki `appsink max-buffers=1 drop=true sync=false` eski kare kuyruğunu atarak canlı yayında gecikme birikmesini engeller; yazılımsal `x264enc`/`avdec_h264` sayesinde iki bilgisayarda GPU farkı olmadan (x86_64 ↔ ARM64 VM dahil) sorunsuz çalışır.
2. **QR Kod Çözümlemenin Alıcıda (PC-2 / `pyzbar`) Yapılması:**
   - Hava aracı (PC-1) tarafında ekstra görüntü işleme CPU yükü oluşturmaz; tüm `pyzbar` çözümleme işlemi yer istasyonunda (PC-2) yapılır.
   - Yeşil QR poligonu ve metin OSD çizimi, doğrudan çözülen **aynı kare** üzerine **sıfır kayma** ile uygulanır ve `3.0 sn` tekrar filtresiyle `qr_records.csv` + saniyelik `metrics.csv` dosyalarına yazılır.
3. **V4L2 `MJPG` + Sistem `python3-opencv` Zorunluluğu:**
   - Ubuntu kameralarında `YUYV` 720p düşük FPS kilidine düşebildiği için `CAP_PROP_FOURCC = MJPG` ile tam 30 FPS alınır.
   - PyPI `opencv-python` paketi GStreamer desteksiz geldiği için OpenCV sistem deposundan (`python3-opencv`) kurulur ve `.venv` `--system-site-packages` ile oluşturulur.
4. **Ayrı ZeroMQ Kanalı ve Saat Bağımsız `RTT/2` Ölçümü:**
   - İki bilgisayarın sistem saatleri (`time.time()`) birebir senkron olmayacağından göndericinin kendi monotonik `time.perf_counter()` zamanı saklanır; alıcıdan her 10 karede dönen `frame_id` ACK ile saat senkronizasyonundan bağımsız `RTT/2` ağ gecikmesi hesaplanır.
5. **Görev 2 — Optimize `rsync` (`SSH aes128-gcm`, `Compression=no`, `--partial`):**
   - Kablo/bağlantı kopmasında `--partial` ile kaldığı yerden devam eder, AES-NI donanım hızlandırmalı şifreleme ile hat hızına yaklaşır ve zaten sıkıştırılmış MP4 videoyu tekrar sıkıştırıp CPU darboğazı oluşturmaz. Kıyaslama için `iperf3`, `SCP`, `Netcat+pv`, `HTTP` ve `sha256sum` doğrulaması kullanılır ([task2_file_transfer/report.md](task2_file_transfer/report.md)).

---

## Hızlı Kurulum ve Çalıştırma

**1. Ortam Kurulumu (İki bilgisayarda 1 kez):**
```bash
chmod +x setup_ubuntu.sh && ./setup_ubuntu.sh
```

**2. Güvenlik Duvarı Portları (İki bilgisayarda, yerel alt ağ için):**
```bash
sudo ufw allow from 10.0.0.0/24 to any port 5000 proto udp
sudo ufw allow from 10.0.0.0/24 to any port 5001:5002,22,5201,8000,9000 proto tcp
```
*(Ubiquiti Rocket / `192.168.1.0/24` için `10.0.0.0/24` yerine `192.168.1.0/24` yazın.)*

**3. Görev 1 — Canlı Görüntü & QR:**
```bash
# Önce PC-2 (Alıcı + QR Çözümleyici):
.venv/bin/python task1_live_qr/receiver.py --sender-ip <PC1_IP>

# Sonra PC-1 (Gönderici — Kamera veya --test):
.venv/bin/python task1_live_qr/sender.py --host <PC2_IP> --camera 0 --bitrate 2000
```

**4. Görev 2 — Ethernet Dosya Aktarımı Kıyaslama:**
```bash
./task2_file_transfer/benchmark.sh --help
```

---

## Doğrulanan Performans Sonuçları

| Ortam | Sender / Receiver FPS | Net Latency (`RTT/2`) | QR Decode (PC-2) | Çözülen QR |
| :--- | :---: | :---: | :---: | :---: |
| **Localhost (`127.0.0.1`, `--test`)** | **30.00 / 30.01 FPS** | **1.02 ms** (`0.77–1.24 ms`) | **14.53 ms** | 2 benzersiz QR |
| **İki PC Doğrudan Ethernet (`10.0.0.1 ↔ 10.0.0.2`, `--test`)** | **30.0 / 30.0 FPS** | **1.39 ms** | **7.04 ms** | 2 benzersiz QR |
| **İki PC Rocket 5AC (`192.168.1.17 ↔ 192.168.1.18`, Kamera)** | _Test edilecek_ | _Ping: 2.06–3.13 ms (%0 kayıp)_ | _Test edilecek_ | _Test edilecek_ |
