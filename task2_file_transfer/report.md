# Görev 2: İki Ubuntu Bilgisayar Arası Doğrudan Ethernet Video Aktarımı — Teknik Araştırma ve Kıyaslama Raporu

## 1. Amaç ve Test Topolojisi

Bu çalışmanın amacı, İHA görev sonrası **Hava Aracı / Saha Bilgisayarı (PC-1)** üzerinde biriken yüksek boyutlu görev videosunun (~1.5 GB MP4/veri dosyası) **Yer Kontrol İstasyonu (PC-2)** üzerine doğrudan Ethernet bağlantısı üzerinden **en yüksek güvenilir hızda, kopma dayanıklı ve bütünlük doğrulamalı** biçimde aktarılmasını sağlayacak yöntemi belirlemek, ölçmek ve doğrulamaktır.

### Fiziksel ve Mantıksal Ağ Topolojisi

```text
+-----------------------------------+         CAT5e / CAT6 (Auto-MDIX)         +-----------------------------------+
|  PC-1: Hava Aracı / Gönderici     | ======================================== |  PC-2: Yer Kontrol İstasyonu      |
|  OS: Ubuntu 24.04 LTS             |     1 Gbps Full-Duplex Ethernet          |  OS: Ubuntu 24.04 LTS             |
|  Statik IP: 10.0.0.1/24           |     Doğrudan Noktadan Noktaya (P2P)      |  Statik IP: 10.0.0.2/24           |
|  Görev: Test Dosyası Üretimi &    |     Switch / Router / DHCP Yok           |  Görev: Sunucu / Alıcı &          |
|         İstemci Aktarım Ölçümü    |                                          |         SHA-256 Bütünlük Kontrolü |
+-----------------------------------+                                          +-----------------------------------+
```

- **İşletim Sistemi:** Ubuntu 24.04 LTS ↔ Ubuntu 24.04 LTS
- **Bağlantı Ortamı:** Doğrudan CAT5e / CAT6 Ethernet kablosu (modern Gigabit NIC'ler Auto-MDIX desteklediği için çapraz kablo gerekmez).
- **IP Yapılandırması:** Ortamda DHCP sunucusu bulunmadığından iki uç nokta `10.0.0.1/24` ve `10.0.0.2/24` statik IPv4 adresleri ile yapılandırılmıştır.

---

## 2. Teorik ve Pratik Hız Hesabı (1 Gbps Ethernet Sınırı)

1 Gigabit Ethernet bağlantısının fiziksel katman teorik hızı:

$$\text{Teorik Fiziksel Hız} = 1000\text{ Mbps} = 125\text{ MB/s}\text{ (ondalık)} \approx 119.21\text{ MiB/s}\text{ (ikili)}$$

Ancak uygulama katmanında (dosya aktarımı sırasında) bu teorik sınıra ulaşılamaz; çünkü her Ethernet çerçevesi protokol başlıkları ve çerçeve arası boşluk (IFG) yükü taşır:

| Katman / Bileşen | Bayt (1500 B MTU için) | Açıklama |
| :--- | :---: | :--- |
| Preamble + SFD + IFG | 20 B | Fiziksel katman senkronizasyon ve çerçeve arası boşluk |
| Ethernet II Başlığı + FCS | 18 B | Kaynak/Hedef MAC (12 B) + EtherType (2 B) + CRC32 (4 B) |
| IPv4 Başlığı | 20 B | Standart opsiyonsuz IPv4 başlığı |
| TCP Başlığı + Zaman Damgası | 32 B | 20 B temel TCP + 12 B TCP Timestamps/NOP opsiyonu |
| **TCP Uygulama Verisi (MSS)** | **1448 B** | Taşınan gerçek dosya yükü |

Bu hesapla tek bir çerçevedeki net uygulama verisi oranı:

$$\eta_{\text{TCP/IPv4}} = \frac{1448}{1448 + 32 + 20 + 18 + 20} = \frac{1448}{1538} \approx \%94.15$$

- **Pratik TCP Uygulama Tavanı:** $1000\text{ Mbps} \times \%94.15 \approx \mathbf{941\text{ Mbps}} \approx \mathbf{117.6\text{ MB/s}}$ (gerçek sistemlerde TCP ACK gecikmesi ve çekirdek kesme yükleriyle birlikte tipik olarak **112–118 MB/s**).
- **`iperf3` Referans Rolü:** Disk okuma/yazma ve şifreleme yükü olmaksızın ağın ulaşabileceği saf TCP üst sınırını belirler. Dosya aktarım yöntemlerinin verimliliği `iperf3` tavanına kıyasla değerlendirilir.

---

## 3. Alternatif Aktarım Yöntemleri Karşılaştırma Tablosu

| Yöntem | Taşıma / Protokol | Şifreleme & CPU Yükü | Kopma Dayanıklılığı (Resume) | Bütünlük Kontrolü | Beklenen LAN Hızı (1 Gbps) | Kurulum Kolaylığı | İHA / Saha Uygunluğu |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`rsync` (SSH `aes128-gcm`, `Compression=no`)** | TCP / SSH | AES-128-GCM (AES-NI ile çok düşük CPU) | **Mükemmel** (`--partial` ile kaldığı yerden devam) | **Var** (blok + uçtan uca doğrulama) | **100–115 MB/s** | Yüksek (OpenSSH yeterli) | **En İyi (Önerilen)** |
| **`rsync` (Daemon modu)** | TCP / 873 | Yok (düz metin) | **Mükemmel** (`--partial`) | **Var** | 110–117 MB/s | Orta (`rsyncd.conf` ayarı gerekir) | Orta (güvenilir kapalı ağda iyi) |
| **`SCP` (`OpenSSH SFTP/SCP`)** | TCP / SSH | AES-GCM / ChaCha20 (orta-düşük CPU) | **Yok** (koparsa baştan başlar) | SSH MAC düzeyinde | 95–112 MB/s | Çok Yüksek | Orta (tek seferlik küçük dosyalar) |
| **`HTTP` (`python3 -m http.server` + `curl`/`wget`)** | TCP / HTTP 1.1 | Yok (düz metin) | Kısmi (`curl -C -` / `wget -c` ile) | TCP checksum | 105–116 MB/s | Çok Yüksek (sıfır SSH ayarı) | Orta (tek yönlü hızlı çekme) |
| **`Netcat / socat + pv`** | Ham TCP | Yok (sıfır overhead) | **Yok** | Yok (harici `sha256sum` şart) | **112–118 MB/s** | Yüksek | Düşük (sadece referans üst sınır) |
| **`SMB / Samba`** | TCP / 445 | Opsiyonel SMB3 şifreleme | Orta (istemciye bağlı) | Protokol içi | 90–110 MB/s | Düşük (sunucu/kullanıcı yapılandırması) | Düşük (ek servis yükü) |
| **`FTP / SFTP`** | TCP / 21 veya 22 | FTP: Yok / SFTP: SSH | Orta (`reget` destekli) | Sınırlı | FTP: 105–115 / SFTP: 85–108 MB/s | Orta | Düşük-Orta |

---

## 4. Yöntem Seçim Gerekçesi

### Ana Yöntem: `rsync` (Optimize SSH Parametreleri ile)

```bash
rsync -av --partial --info=progress2 -e "ssh -T -c aes128-gcm@openssh.com -o Compression=no" <dosya> <kullanici>@10.0.0.2:~/
```

1. **Kopma Dayanıklılığı (`--partial`):** Saha ortamında Ethernet kablosu gevşemesi, güç dalgalanması veya aktarım kesintisinde `scp` ve ham `nc` tüm dosyayı baştan başlatırken; `rsync --partial` yarım kalan dosyayı korur ve kaldığı bloktan devam eder.
2. **Donanım Hızlandırmalı Hızlı Şifreleme (`-c aes128-gcm@openssh.com`):** Modern x86_64 işlemcilerde AES-NI komut seti sayesinde `aes128-gcm`, tek çekirdekte dahi 1 Gbps hattı rahatlıkla doyurur. `-T` bayrağı gereksiz PTY tahsisini kapatır.
3. **Gereksiz Sıkıştırmanın Kapatılması (`-o Compression=no` ve `rsync -z` kullanılmaması):** H.264/MP4 video dosyaları zaten yüksek oranda sıkıştırılmış veridir. SSH veya `rsync -z` üzerinde tekrar zlib sıkıştırması açmak bant genişliği kazancı sağlamaz; aksine CPU'yu %100'e çıkararak aktarım hızını 20–40 MB/s bandına düşürür.
4. **Veri Bütünlüğü:** Aktarım sırasında blok bazlı sağlama (rolling + MD5/XXH) yapar; ek olarak aktarım sonrasında iki uçta `sha256sum` ile bit düzeyinde doğrulama yapılır.

### Kıyaslama Grubu: `iperf3`, `SCP` ve `Netcat + pv`

- **`iperf3`:** Disk G/Ç ve dosya sistemi etkisinden arındırılmış ham ağ tavanını gösterir.
- **`Netcat + pv`:** Şifreleme ve SSH protokol yükü olmadan disk-ağ-disk maksimum referans hızını ölçer.
- **`SCP`:** Standart varsayılan şifreli aktarım ile optimize edilmiş `rsync` arasındaki farkı ortaya koyar.

---

## 5. Karşılaşılabilecek Sorunlar ve Mühendislik Çözümleri

| Olası Sorun | Belirti | Kök Neden | Çözüm |
| :--- | :--- | :--- | :--- |
| **DHCP Yokluğu / IP Alamama** | `ping: Network is unreachable` | Doğrudan kabloda router/DHCP sunucusu yok | `nmcli` ile PC-1'e `10.0.0.1/24`, PC-2'ye `10.0.0.2/24` statik IP atanır |
| **UFW Güvenlik Duvarı Engeli** | Bağlantı zaman aşımı (`Connection timed out`) | Ubuntu `ufw` gelen SSH/iperf/nc/http portlarını engelliyor | `sudo ufw allow from 10.0.0.0/24 to any port 22,5201,8000,9000 proto tcp` |
| **100 Mbps Kablo / Port Kilidi** | Hız ~11.2 MB/s (~94 Mbps) tavanında takılıyor | Arızalı/4 telli CAT5 kablo veya enerji tasarrufu müzakere hatası | `./benchmark.sh --check-link <iface>` ile `1000Mb/s Full` doğrulanır; kablo değiştirilir |
| **Linux Page Cache Yanıltıcılığı** | İlk okumada gerçek dışı yüksek hız (~500+ MB/s okuma veya tutarsız sonuç) | Test dosyası yeni oluşturulduğu için RAM önbelleğinde duruyor | Her test öncesi iki bilgisayarda `./benchmark.sh --drop-caches` çalıştırılır |
| **SSH Servisi Kapalı / İlk Host Key** | `ssh: connect to host 10.0.0.2 port 22: Connection refused` | `openssh-server` servisi başlatılmamış | PC-2'de `sudo systemctl enable --now ssh` çalıştırılır ve ilk bağlantıda `yes` onaylanır |

---

## 6. Uygulama ve Ölçüm Sonuçları (İki Bilgisayar Saha Testi)

> **Not:** Testlere başlamadan önce iki bilgisayarda da `./benchmark.sh --check-link <iface>` ve her aktarım denemesi öncesinde `./benchmark.sh --drop-caches` uygulanmalıdır.

### 6.1. Donanım ve Hat Doğrulama Tablosu

| Uç Nokta | Bilgisayar / CPU | Ethernet Arayüzü | `ethtool` Speed / Duplex / Link | `iperf3` Ham Ağ Hızı (Mbps / MB/s) |
| :--- | :--- | :--- | :--- | :--- |
| **PC-1 (Gönderici)** | _Doldurulacak_ | _örn. `eno1`_ | _1000Mb/s Full / yes_ | _Ölçüm sonrası yazılacak_ |
| **PC-2 (Alıcı)** | _Doldurulacak_ | _örn. `eno1`_ | _1000Mb/s Full / yes_ | _Ölçüm sonrası yazılacak_ |

### 6.2. Dosya Aktarım Performans Karşılaştırma Tablosu

| Yöntem | Dosya Boyutu (MB) | Aktarım Süresi (sn) | Ortalama Hız (MB/s) | `iperf3` Tavanına Oranı (%) | SHA-256 Eşleşmesi |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`iperf3 -t 10` (Referans Ağ Tavanı)** | — | 10.00 | _Ölçülecek_ | %100.0 (Baz) | — |
| **`rsync` (SSH `aes128-gcm`, `Compression=no`)** | 1500 | _Ölçülecek_ | _Ölçülecek_ | _Ölçülecek_ | _Evet / Hayır_ |
| **`SCP` (Varsayılan)** | 1500 | _Ölçülecek_ | _Ölçülecek_ | _Ölçülecek_ | _Evet / Hayır_ |
| **`Netcat + pv` (Ham TCP)** | 1500 | _Ölçülecek_ | _Ölçülecek_ | _Ölçülecek_ | _Evet / Hayır_ |
| **`HTTP` (`python3 -m http.server` + `curl`)** | 1500 | _Ölçülecek_ | _Ölçülecek_ | _Ölçülecek_ | _Evet / Hayır_ |

### 6.3. SHA-256 Veri Bütünlüğü Doğrulaması

| Dosya | PC-1 Kaynak `sha256sum` | PC-2 Hedef `sha256sum` | Sonuç |
| :--- | :--- | :--- | :---: |
| `test_video_1500MB.mp4` (`rsync`) | _Ölçüm sonrası eklenecek_ | _Ölçüm sonrası eklenecek_ | _Eşleşti / Eşleşmedi_ |
| `test_video_1500MB.mp4` (`SCP`) | _Ölçüm sonrası eklenecek_ | _Ölçüm sonrası eklenecek_ | _Eşleşti / Eşleşmedi_ |
| `received_video.mp4` (`Netcat`) | _Ölçüm sonrası eklenecek_ | _Ölçüm sonrası eklenecek_ | _Eşleşti / Eşleşmedi_ |

### 6.4. Değerlendirme ve Sonuç

- Ölçüm sonuçları tabloya eklendikten sonra hangi yöntemin `iperf3` tavanının yüzde kaçına ulaştığı, disk I/O / AES-GCM CPU kullanımı ve saha kullanımı için nihai karar burada özetlenecektir.
