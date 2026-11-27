# İki Bilgisayar Arası Canlı GStreamer Görüntü Aktarımı, QR Kod Okuma ve Yüksek Hızlı Ethernet Dosya Transferi

**Çelebi Faz 1 Tamamlama Projesi** — Ubuntu 24.04 LTS üzerinde çalışan **PC-1 (Hava Aracı / Gönderici)** ile **PC-2 (Yer Kontrol İstasyonu / Alıcı)** arasında iki görevden oluşan İHA görüntü işleme ve haberleşme sistemi:

1. **Görev 1 (`task1_live_qr/`):** PC-1 tarafından GStreamer H.264/RTP/UDP üzerinden düşük gecikmeli canlı 720p30 video aktarımı, **PC-2 (Alıcı) tarafında** alınan video kareleri üzerinden `pyzbar` ile QR kod çözümleme, ZeroMQ üzerinden FPS + saat senkronizasyonundan bağımsız `RTT/2` ağ gecikmesi ölçümü, OSD çizimi ve CSV kayıtları.
2. **Görev 2 (`task2_file_transfer/`):** İki Ubuntu bilgisayar arasında doğrudan CAT5e/CAT6 Gigabit Ethernet üzerinden ~1.5 GB görev videosunun aktarımı için `iperf3`, `rsync (SSH AES-128-GCM)`, `SCP`, `Netcat + pv` ve `HTTP` kıyaslama betiği (`benchmark.sh`) ve mühendislik raporu (`report.md`).

---

## Sistem Mimarisi ve Blok Şeması

```text
+-------------------------------------------------------+       H.264 / RTP / UDP (Port 5000)       +-------------------------------------------------------+
|             PC-1: HAVA ARACI / GÖNDERİCİ              | ============================================> |         PC-2: YER KONTROL İSTASYONU / ALICI           |
|                   (10.0.0.1 / 24)                     |                                               |                   (10.0.0.2 / 24)                     |
|                                                       |                                               |                                                       |
|  [V4L2 MJPG Kamera 720p30] veya [--test Sentetik QR]  |                                               |  udpsrc (5000) -> rtph264depay -> avdec_h264          |
|           |                                           |      ZeroMQ PUB -> SUB (Port 5001, JSON)      |           |                                           |
|           |  JSON {frame_id, sender_fps, rtt/2}       | --------------------------------------------> |           v                                           |
|           v                                           |                                               |  [videoconvert -> appsink]                            |
|  appsrc -> videoconvert -> x264enc (zerolatency)      |      ZeroMQ PUSH -> PULL (Port 5002, ACK)     |           +---> [QR Çözümleme (PC-2): pyzbar]         |
|         -> rtph264pay -> udpsink                      | <-------------------------------------------- |           +---> [OSD: Yeşil Poligon + HUD]            |
|                                                       |   (Her 10 karede bir frame_id ACK -> RTT/2)   |           +---> [CSV: qr_records.csv & metrics.csv]   |
+-------------------------------------------------------+                                               +-------------------------------------------------------+

   Görev 2 (Doğrudan Ethernet Dosya Transferi):
   PC-1 (10.0.0.1)  ---[ rsync (AES-128-GCM, Compression=no) / SCP / HTTP / Netcat+pv / iperf3 ]--->  PC-2 (10.0.0.2) + SHA-256 Bütünlük Doğrulaması
```

---

## Mimari Tasarım Kararları ve Gerekçeleri

1. **Video Taşıma Katmanı: GStreamer H.264/RTP/UDP (`x264enc`) vs. ZeroMQ + JPEG**
   - ZeroMQ üzerinden tek tek JPEG kare göndermek 720p30 akışta yüksek bant genişliği tüketir ve TCP head-of-line blocking nedeniyle anlık ağ takılmalarında gecikme biriktirir.
   - GStreamer `x264enc` (`tune=zerolatency speed-preset=ultrafast key-int-max=30 bitrate=2000`) + `rtph264pay config-interval=1 pt=96` + `udpsink` (~2 Mbps sabit hedef bit hızı) gerçek İHA video linklerini temsil eder, alıcıda `appsink max-buffers=1 drop=true sync=false` ile eski kare kuyruğu biriktirmez ve iki bilgisayarda GPU farkı olmadan yazılımsal olarak kararlı çalışır.
2. **QR Çözümlemenin Alıcıda (PC-2 / Yer Kontrol İstasyonu) Yapılması ve Sıfır Kaymalı OSD**
   - Gönderici (PC-1) yalnızca ham kamera karesini H.264/RTP/UDP ile yayınlar ve hafif FPS/RTT telemetrisi yollar; böylece hava aracı tarafında ek görüntü işleme CPU yükü oluşmaz.
   - `pyzbar` ile QR çözümleme, alıcı (PC-2) tarafında gelen video karesi üzerinde doğrudan çalıştırılır. Bu sayede yeşil QR poligonu ve metin OSD çizimi birebir aynı kareye sıfır kayma ile oturur ve telemetri gecikmesinden bağımsız çalışır.
   - Doğrudan Gigabit Ethernet üzerinde keskin QR kenarları için varsayılan `2000 kbps` (veya ihtiyaca göre `--bitrate 3000`/`4000`) temiz H.264 çözünürlüğü sağlar.
3. **`pyzbar` (`libzbar0`) + Ubuntu V4L2 `MJPG` FOURCC Seçimi**
   - Ubuntu V4L2 sürücüleri birçok USB ve yerleşik dizüstü kamerasında varsayılan `YUYV` formatında 720p çözünürlükte 10 FPS sınırına düşebilir. `sender.py` önce `CAP_PROP_FOURCC = MJPG`, ardından `1280x720 @ 30 FPS` ayarlayarak tam 30 FPS yakalama sağlar.
   - `pyzbar` (`libzbar0`), 720p karelerde ~13–16 ms ortalama çözümleme süresi ile 30 FPS bütçesi (33.3 ms) içinde rahatça çalışır.
4. **Saat Senkronizasyonundan Bağımsız `RTT/2` ve Saha `Glass-to-Glass` Gecikme Ölçümü**
   - İki ayrı Linux bilgisayarın sistem saatleri (`time.time()`) NTP/PTP ile senkron değilse doğrudan zaman damgası farkı almak hatalı/negatif değerler üretir.
   - Bunun yerine gönderici her `frame_id` için yerel monotonik `time.perf_counter()` değerini saklar. Alıcı her `ACK_INTERVAL = 10` karede bir ZeroMQ `PUSH` (`5002`) ile `{"frame_id": ...}` ACK döner; gönderici tek yönlü ağ gecikmesini $\text{RTT}/2 = \frac{(t_{\text{ack}} - t_{\text{sent}}) \times 1000}{2}\text{ ms}$ olarak hesaplar.
   - Kamera-encoder-ağ-decoder-ekran toplam uçtan uca gecikmesi (**Glass-to-Glass**) ise saha testinde PC-1 kamerasının önüne tutulan milisaniye hassasiyetli kronometre ile PC-2 ekranının aynı fotoğrafta yakalanmasıyla ölçülür.
5. **Sistem `python3-opencv` Zorunluluğu (`pip` OpenCV Yasağı)**
   - PyPI üzerindeki `opencv-python` ve `opencv-contrib-python` paketleri GStreamer desteği kapalı derlenmiştir. Bu nedenle OpenCV Ubuntu deposundan `python3-opencv` ile kurulur ve `.venv` sanal ortamı `--system-site-packages` ile oluşturulur.

---

## Proje Klasör Yapısı

```text
.
├── setup_ubuntu.sh                 # Ubuntu 24.04 tek komut kurulum ve GStreamer/OpenCV doğrulama betiği
├── requirements.txt                # Yalnızca pip paketleri (pyzbar, pyzmq, qrcode[pil])
├── .gitignore                      # .venv, log CSV/PNG çıktıları ve büyük test videoları hariç
├── README.md
├── task1_live_qr/
│   ├── __init__.py
│   ├── config.py                   # Merkezi port/IP/çözünürlük ayarları ve GStreamer pipeline yardımcıları
│   ├── qr_detector.py              # pyzbar tabanlı QRDetector sınıfı
│   ├── sender.py                   # PC-1 Gönderici (Kamera MJPG / --test, H.264/UDP, ZMQ PUB/PULL)
│   ├── receiver.py                 # PC-2 Alıcı (GStreamer udpsrc, PC-2 pyzbar QR okuma, ZMQ SUB/PUSH ACK, OSD, CSV)
│   └── logs/
│       └── .gitkeep
└── task2_file_transfer/
    ├── benchmark.sh                # Ethernet hat kontrolü, test videosu, cache temizleme ve aktarım kıyaslama betiği
    └── report.md                   # Görev 2 akademik/mühendislik araştırma ve ölçüm raporu
```

---

## Kurulum Adımları

İki Ubuntu 24.04 bilgisayarda da proje kök dizininde tek komutla ortamı kurun (yönetici hakları gerektiğinde `sudo` şifresi soracaktır):

```bash
chmod +x setup_ubuntu.sh
./setup_ubuntu.sh
```

Kurulum sonrası doğrulama komutları:

```bash
.venv/bin/python -c "import cv2; print([l for l in cv2.getBuildInformation().splitlines() if 'GStreamer' in l])"
gst-launch-1.0 --version
v4l2-ctl --list-devices
```

> **Kritik Not:** `cv2.getBuildInformation()` çıktısında `GStreamer: YES` görünmelidir. Asla `pip install opencv-python` çalıştırmayın.

---

## Çalıştırma Adımları

### A) Tek Bilgisayarda (`127.0.0.1`) Hızlı Doğrulama

**1. Saf GStreamer Eklenti Testi (3 saniye / 90 kare):**

```bash
gst-launch-1.0 videotestsrc num-buffers=90 ! video/x-raw,width=1280,height=720,framerate=30/1 ! \
  videoconvert ! x264enc tune=zerolatency speed-preset=ultrafast bitrate=2000 key-int-max=30 ! \
  rtph264pay config-interval=1 pt=96 ! udpsink host=127.0.0.1 port=5000 sync=false
```

**2. Görev 1 Sentetik QR Testi (İki ayrı terminalde, önce alıcıyı başlatın):**

- Terminal 1 (Alıcı — GUI penceresi ile; `s` ekran görüntüsü kaydeder, `q` çıkar):
  ```bash
  .venv/bin/python task1_live_qr/receiver.py
  ```
  *(Ekran açmadan 8 saniyelik otomatik test için: `--headless --duration 8`)*
- Terminal 2 (Gönderici — kamerasız hareketli QR testi):
  ```bash
  .venv/bin/python task1_live_qr/sender.py --test
  ```
  *(Gerçek kamera testi için `--test` yerine `--camera 0` kullanın.)*

---

### B) İki Ubuntu 24.04 Bilgisayar Arası Doğrudan Ethernet Bağlantısı

#### 1. Ethernet Arayüzünü Bulma ve Statik IP Atama (`nmcli`)

İki bilgisayarı CAT5e/CAT6 kablo ile doğrudan bağladıktan sonra her iki bilgisayarda Ethernet arayüz adını kontrol edin (genellikle `eno1`, `enpXs0` vb.):

```bash
ip -brief link
```

Aşağıdaki `nmcli` komutu Ubuntu **Ayarlar → Ağ → Kablolu** altına `iha-direct` profilini **otomatik olarak kendisi ekler**; ayrıca arayüzden yeni profil eklemenize gerek yoktur. *(İsterseniz terminal yerine Ubuntu Ayarlar → Ağ → Kablolu → `+` menüsünden IPv4 yöntemini "Elle (Manual)" seçip Ağ Geçidini (Gateway) boş bırakarak aynı profili elle de oluşturabilirsiniz.)*

- **PC-1 (Hava Aracı / Gönderici — `10.0.0.1/24`):**
  ```bash
  IFACE=eno1
  sudo nmcli device set "$IFACE" managed yes
  sudo nmcli connection add type ethernet ifname "$IFACE" con-name iha-direct ipv4.method manual ipv4.addresses 10.0.0.1/24 autoconnect no || true
  sudo nmcli connection up iha-direct
  ```
- **PC-2 (Yer Kontrol İstasyonu / Alıcı — `10.0.0.2/24`):**
  ```bash
  IFACE=eno1
  sudo nmcli device set "$IFACE" managed yes
  sudo nmcli connection add type ethernet ifname "$IFACE" con-name iha-direct ipv4.method manual ipv4.addresses 10.0.0.2/24 autoconnect no || true
  sudo nmcli connection up iha-direct
  ```

Bağlantı ve Gigabit hat doğrulaması:

```bash
ping -c 4 10.0.0.2          # PC-1 üzerinden
./task2_file_transfer/benchmark.sh --check-link eno1
```

#### 2. Güvenlik Duvarı (`ufw`) ve SSH İzinleri

Ubuntu `ufw` aktifse (`sudo ufw status`), her iki bilgisayarda yalnızca `10.0.0.0/24` doğrudan Ethernet alt ağı için gerekli portlara izin verin:

```bash
sudo ufw allow from 10.0.0.0/24 to any port 5000 proto udp   # GStreamer H.264/RTP
sudo ufw allow from 10.0.0.0/24 to any port 5001:5002 proto tcp  # ZeroMQ PUB & ACK
sudo ufw allow from 10.0.0.0/24 to any port 22,5201,8000,9000 proto tcp  # Görev 2: SSH/rsync/scp, iperf3, HTTP, Netcat
```

PC-2 üzerinde `rsync` / `SCP` alımı için SSH servisinin çalıştığından emin olun:

```bash
sudo systemctl enable --now ssh
```

#### 3. Görev 1 — İki Bilgisayarda Canlı Yayın Başlatma

- **Önce PC-2 (Alıcı — `10.0.0.2`):**
  ```bash
  .venv/bin/python task1_live_qr/receiver.py --sender-ip 10.0.0.1
  ```
- **Sonra PC-1 (Gönderici — `10.0.0.1`):**
  - Sentetik test için:
    ```bash
    .venv/bin/python task1_live_qr/sender.py --host 10.0.0.2 --test
    ```
  - Gerçek kamera için:
    ```bash
    .venv/bin/python task1_live_qr/sender.py --host 10.0.0.2 --camera 0 --bitrate 2000
    ```

#### 4. Görev 2 — İki Bilgisayarda Ethernet Dosya Aktarım Kıyaslaması

Ayrıntılı mühendislik analizi ve kıyaslama şablonu için [task2_file_transfer/report.md](task2_file_transfer/report.md) dosyasına bakın.

```bash
# 1) PC-1'de 1500 MB test videosu oluşturma ve SHA-256 alma
./task2_file_transfer/benchmark.sh --create-test-video 1500

# 2) iperf3 ile ham Gigabit ağ tavanını ölçme
# PC-2:
./task2_file_transfer/benchmark.sh --server iperf
# PC-1:
./task2_file_transfer/benchmark.sh --client iperf 10.0.0.2

# 3) Her dosya aktarımı öncesi iki bilgisayarda RAM Page Cache temizleme
./task2_file_transfer/benchmark.sh --drop-caches

# 4) Optimize rsync (SSH AES-128-GCM, Compression=no)
./task2_file_transfer/benchmark.sh --client rsync 10.0.0.2 task2_file_transfer/test_video_1500MB.mp4 <pc2_kullanici> ~/

# 5) SCP kıyası
./task2_file_transfer/benchmark.sh --client scp 10.0.0.2 task2_file_transfer/test_video_1500MB.mp4 <pc2_kullanici> ~/

# 6) Ham TCP Netcat + pv kıyası
# PC-2:
./task2_file_transfer/benchmark.sh --server nc received_video.mp4
# PC-1:
./task2_file_transfer/benchmark.sh --client nc 10.0.0.2 task2_file_transfer/test_video_1500MB.mp4

# 7) HTTP kıyası (dosyanın bulunduğu PC'de --server http, diğerinde --client http)
# PC-1 (test_video_1500MB.mp4 klasöründe):
./task2_file_transfer/benchmark.sh --server http task2_file_transfer
# PC-2:
./task2_file_transfer/benchmark.sh --client http 10.0.0.1 test_video_1500MB.mp4
```

---

## Performans Ölçüm Sonuçları (Görev 1)

| Test Ortamı & Mod | Çözünürlük & Bitrate | Ortalama Sender FPS | Ortalama Receiver FPS | Net Latency (`RTT/2`) | Ortalama QR Çözümleme | Çözülen Benzersiz QR | Durum |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Localhost (`127.0.0.1`, `--test`, 8 sn headless, QR PC-2'de)** | 1280x720 @ 30 FPS (`2000 kbps`) | **30.00 FPS** | **30.01 FPS** | **1.02 ms** (`0.77–1.24 ms`) | **14.53 ms** (`metrics.csv`) / **14.20 ms** (`qr_records.csv`) | **2** (`QR-001`, `QR-002` — 5 log satırı) | **Doğrulandı** |
| **İki PC Doğrudan Ethernet (`10.0.0.1 ↔ 10.0.0.2`, `--test`)** | 1280x720 @ 30 FPS (`2000 kbps`) | _Ölçülecek_ | _Ölçülecek_ | _Ölçülecek_ | _Ölçülecek_ | _Ölçülecek_ | _Bekliyor_ |
| **İki PC Doğrudan Ethernet (`10.0.0.1 ↔ 10.0.0.2`, Kamera MJPG)** | 1280x720 @ 30 FPS (`2000 kbps`) | _Ölçülecek_ | _Ölçülecek_ | _Ölçülecek_ | _Ölçülecek_ | _Ölçülecek_ | _Bekliyor_ |

> **Not:** İki bilgisayar arasında fiziksel kamera ile yapılacak gerçek testlerde `Glass-to-Glass` (kronometre) toplam gecikmesi ayrıca fotoğraflanıp rapora eklenecektir.
