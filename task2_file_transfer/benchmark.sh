#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  cat <<'EOF'
Kullanım:
  ./benchmark.sh --check-link <iface>
  ./benchmark.sh --create-test-video [size_mb] [output_file]
  ./benchmark.sh --drop-caches
  ./benchmark.sh --server <iperf|http|nc> [output_or_dir]
  ./benchmark.sh --client <iperf|rsync|scp|http|nc> <target_ip> [file] [remote_user] [remote_path]
  ./benchmark.sh --hash <file>

Açıklamalar:
  --check-link <iface>
      ethtool ile Ethernet arayüzünün Speed/Duplex (1000Mb/s Full) ve Link durumunu doğrular.

  --create-test-video [size_mb] [output_file]
      Varsayılan 1500 MB boyutunda test video/dosyası üretir ve SHA-256 özetini basar.
      Varsayılan çıktı yolu: task2_file_transfer/test_video_<size_mb>MB.mp4

  --drop-caches
      Linux Page Cache önbelleğini temizler (sync && echo 3 | sudo tee /proc/sys/vm/drop_caches).

  --server <iperf|http|nc> [output_or_dir]
      Alıcı bilgisayarda (PC-2) ilgili sunucuyu başlatır:
        iperf : iperf3 -s (TCP 5201)
        http  : python3 -m http.server 8000 (TCP 8000, opsiyonel klasör)
        nc    : nc -l 9000 | pv > received_video.mp4 (TCP 9000, opsiyonel çıktı dosyası)

  --client <iperf|rsync|scp|http|nc> <target_ip> [file] [remote_user] [remote_path]
      Gönderici bilgisayarda (PC-1) seçilen yöntemi süre ve hız (MB/s, Mbps) ölçümüyle çalıştırır:
        iperf : iperf3 -c <target_ip> -t 10
        rsync : rsync -av --partial --info=progress2 -e "ssh -T -c aes128-gcm@openssh.com -o Compression=no"
        scp   : scp <file> <user>@<ip>:<path>
        http  : http://<target_ip>:8000/<basename(file)> üzerinden indirir (curl/wget)
        nc    : pv <file> | nc -N <target_ip> 9000

  --hash <file>
      Dosyanın sha256sum bütünlük özetini yazdırır.
EOF
}

require_cmd() {
  local cmd="$1"
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "[HATA] Gerekli komut bulunamadı: '$cmd'. Önce ./setup_ubuntu.sh çalıştırın." >&2
    exit 1
  fi
}

print_transfer_stats() {
  local method="$1"
  local file_path="$2"
  local start_ts="$3"
  local end_ts="$4"

  local size_bytes
  size_bytes="$(stat -c%s "$file_path")"

  LC_NUMERIC=C awk -v method="$method" -v bytes="$size_bytes" -v t0="$start_ts" -v t1="$end_ts" '
    BEGIN {
      elapsed = t1 - t0;
      if (elapsed <= 0.0001) elapsed = 0.0001;
      mb_dec = bytes / 1000000.0;
      mib_bin = bytes / (1024.0 * 1024.0);
      rate_mb_s = mb_dec / elapsed;
      rate_mib_s = mib_bin / elapsed;
      rate_mbps = (bytes * 8.0) / (elapsed * 1000000.0);
      eff_1g = (rate_mbps / 1000.0) * 100.0;
      printf "\n=== AKTARIM ÖZETİ (%s) ===\n", method;
      printf "Dosya Boyutu     : %.2f MB (%.2f MiB, %d byte)\n", mb_dec, mib_bin, bytes;
      printf "Geçen Süre       : %.3f sn\n", elapsed;
      printf "Ortalama Hız     : %.2f MB/s (%.2f MiB/s) | %.2f Mbps\n", rate_mb_s, rate_mib_s, rate_mbps;
      printf "1 Gbps Hat Verimi: %.2f%%\n", eff_1g;
    }'
}

cmd_check_link() {
  local iface="${1:-}"
  if [[ -z "$iface" ]]; then
    echo "[HATA] Kullanım: $0 --check-link <iface>" >&2
    exit 1
  fi
  require_cmd ethtool

  if [[ ! -d "/sys/class/net/${iface}" ]]; then
    echo "[HATA] Ağ arayüzü bulunamadı: ${iface}" >&2
    ip -brief link || true
    exit 1
  fi

  local ethtool_out
  ethtool_out="$(ethtool "$iface" 2>/dev/null || true)"
  if [[ -z "$ethtool_out" ]]; then
    echo "[HATA] ethtool çıktısı alınamadı: ${iface}" >&2
    exit 1
  fi

  local speed duplex link_detected
  speed="$(grep -E '^[[:space:]]*Speed:' <<<"$ethtool_out" | awk -F': ' '{print $2}' | xargs)"
  duplex="$(grep -E '^[[:space:]]*Duplex:' <<<"$ethtool_out" | awk -F': ' '{print $2}' | xargs)"
  link_detected="$(grep -E '^[[:space:]]*Link detected:' <<<"$ethtool_out" | awk -F': ' '{print $2}' | xargs)"

  echo "=== ETHERNET HAT DOĞRULAMA (${iface}) ==="
  echo "Speed         : ${speed:-Bilinmiyor}"
  echo "Duplex        : ${duplex:-Bilinmiyor}"
  echo "Link detected : ${link_detected:-Bilinmiyor}"

  if [[ "$speed" == "1000Mb/s" && "$duplex" == "Full" && "$link_detected" == "yes" ]]; then
    echo "[OK] Gigabit Ethernet (1000Mb/s Full Duplex) bağlantısı doğrulandı."
  else
    echo "[UYARI] Hat 1000Mb/s Full Duplex değil veya kablo bağlı değil!" >&2
    echo "        CAT5e/CAT6 kabloyu ve iki bilgisayardaki portu kontrol edin." >&2
    return 1
  fi
}

cmd_create_test_video() {
  local size_mb="${1:-1500}"
  local out_file="${2:-${SCRIPT_DIR}/test_video_${size_mb}MB.mp4}"

  if ! [[ "$size_mb" =~ ^[0-9]+$ ]] || [[ "$size_mb" -le 0 ]]; then
    echo "[HATA] Geçersiz boyut (MB): ${size_mb}" >&2
    exit 1
  fi

  mkdir -p "$(dirname "$out_file")"

  if command -v ffmpeg >/dev/null 2>&1; then
    local duration_sec=60
    if [[ "$size_mb" -lt 20 ]]; then
      duration_sec=5
    fi
    local target_kbps=$(( (size_mb * 8192) / duration_sec ))
    echo "[BILGI] ffmpeg bulundu; ${size_mb} MB hedefli H.264 MP4 test videosu üretiliyor: ${out_file}"
    ffmpeg -y -f lavfi -i "testsrc2=size=1280x720:rate=30" \
      -t "$duration_sec" -c:v libx264 -preset ultrafast \
      -b:v "${target_kbps}k" -minrate "${target_kbps}k" -maxrate "${target_kbps}k" \
      -bufsize "$((target_kbps * 2))k" -pix_fmt yuv420p "$out_file"
  else
    echo "[UYARI] 'ffmpeg' sistemde kurulu değil. Test amaçlı sıkıştırılamaz rastgele veri ile"
    echo "        'dd if=/dev/urandom' kullanarak ${size_mb} MB test dosyası oluşturuluyor..."
    dd if=/dev/urandom of="$out_file" bs=1M count="$size_mb" status=progress
    sync
  fi

  ls -lh "$out_file"
  sha256sum "$out_file"
}

cmd_drop_caches() {
  echo "[BILGI] Disk tamponları eşitleniyor ve Linux Page Cache temizleniyor..."
  sync
  echo 3 | sudo tee /proc/sys/vm/drop_caches >/dev/null
  echo "[OK] Page Cache temizlendi (echo 3 > /proc/sys/vm/drop_caches)."
}

cmd_server() {
  local mode="${1:-}"
  local extra="${2:-}"

  case "$mode" in
    iperf)
      require_cmd iperf3
      echo "[SERVER] iperf3 sunucusu TCP/5201 üzerinde başlatılıyor..."
      exec iperf3 -s
      ;;
    http)
      require_cmd python3
      local serve_dir="${extra:-$SCRIPT_DIR}"
      echo "[SERVER] HTTP dosya sunucusu TCP/8000 üzerinde başlatılıyor (Dizin: ${serve_dir})..."
      cd "$serve_dir"
      exec python3 -m http.server 8000
      ;;
    nc)
      require_cmd nc
      require_cmd pv
      local out_file="${extra:-${SCRIPT_DIR}/received_video.mp4}"
      echo "[SERVER] Netcat alıcısı TCP/9000 üzerinde dinliyor -> ${out_file}"
      nc -l 9000 | pv > "$out_file"
      echo "[OK] Dosya alındı: ${out_file}"
      sha256sum "$out_file"
      ;;
    *)
      echo "[HATA] Geçersiz --server modu: '${mode}'. Beklenen: iperf | http | nc" >&2
      exit 1
      ;;
  esac
}

cmd_client() {
  local mode="${1:-}"
  local target_ip="${2:-}"
  local file_path="${3:-}"
  local remote_user="${4:-$USER}"
  local remote_path="${5:-~/}"

  if [[ -z "$mode" || -z "$target_ip" ]]; then
    echo "[HATA] Kullanım: $0 --client <iperf|rsync|scp|http|nc> <target_ip> [file] [remote_user] [remote_path]" >&2
    exit 1
  fi

  local start_ts end_ts

  case "$mode" in
    iperf)
      require_cmd iperf3
      echo "[CLIENT] iperf3 TCP hat tavanı testi başlatılıyor -> ${target_ip}:5201"
      time iperf3 -c "$target_ip" -t 10
      ;;
    rsync)
      require_cmd rsync
      require_cmd ssh
      if [[ -z "$file_path" || ! -f "$file_path" ]]; then
        echo "[HATA] Geçerli bir dosya belirtin: '${file_path}'" >&2
        exit 1
      fi
      echo "[CLIENT] Optimize rsync (SSH aes128-gcm, Compression=no) başlatılıyor -> ${remote_user}@${target_ip}:${remote_path}"
      start_ts="$(date +%s.%N)"
      time rsync -av --partial --info=progress2 -e "ssh -T -c aes128-gcm@openssh.com -o Compression=no" \
        "$file_path" "${remote_user}@${target_ip}:${remote_path}"
      end_ts="$(date +%s.%N)"
      print_transfer_stats "rsync (SSH AES-128-GCM)" "$file_path" "$start_ts" "$end_ts"
      ;;
    scp)
      require_cmd scp
      if [[ -z "$file_path" || ! -f "$file_path" ]]; then
        echo "[HATA] Geçerli bir dosya belirtin: '${file_path}'" >&2
        exit 1
      fi
      echo "[CLIENT] SCP aktarımı başlatılıyor -> ${remote_user}@${target_ip}:${remote_path}"
      start_ts="$(date +%s.%N)"
      time scp "$file_path" "${remote_user}@${target_ip}:${remote_path}"
      end_ts="$(date +%s.%N)"
      print_transfer_stats "SCP" "$file_path" "$start_ts" "$end_ts"
      ;;
    http)
      if [[ -z "$file_path" ]]; then
        echo "[HATA] HTTP indirmesi için sunucudaki dosya adını/yolunu belirtin." >&2
        exit 1
      fi
      local base_name out_dl url
      base_name="$(basename "$file_path")"
      out_dl="${SCRIPT_DIR}/received_${base_name}"
      url="http://${target_ip}:8000/${base_name}"
      echo "[CLIENT] HTTP indirme başlatılıyor: ${url} -> ${out_dl}"
      start_ts="$(date +%s.%N)"
      if command -v curl >/dev/null 2>&1; then
        time curl -f -# -o "$out_dl" "$url"
      elif command -v wget >/dev/null 2>&1; then
        time wget -O "$out_dl" "$url"
      else
        echo "[HATA] 'curl' veya 'wget' bulunamadı." >&2
        exit 1
      fi
      end_ts="$(date +%s.%N)"
      print_transfer_stats "HTTP" "$out_dl" "$start_ts" "$end_ts"
      sha256sum "$out_dl"
      ;;
    nc)
      require_cmd nc
      require_cmd pv
      if [[ -z "$file_path" || ! -f "$file_path" ]]; then
        echo "[HATA] Geçerli bir dosya belirtin: '${file_path}'" >&2
        exit 1
      fi
      echo "[CLIENT] Ham TCP Netcat + pv aktarımı başlatılıyor -> ${target_ip}:9000"
      start_ts="$(date +%s.%N)"
      time bash -c 'pv "$1" | nc -N "$2" 9000' _ "$file_path" "$target_ip"
      end_ts="$(date +%s.%N)"
      print_transfer_stats "Netcat + pv" "$file_path" "$start_ts" "$end_ts"
      ;;
    *)
      echo "[HATA] Geçersiz --client modu: '${mode}'. Beklenen: iperf | rsync | scp | http | nc" >&2
      exit 1
      ;;
  esac
}

cmd_hash() {
  local file_path="${1:-}"
  if [[ -z "$file_path" || ! -f "$file_path" ]]; then
    echo "[HATA] Geçerli bir dosya belirtin: '${file_path}'" >&2
    exit 1
  fi
  sha256sum "$file_path"
}

main() {
  if [[ $# -lt 1 ]]; then
    usage
    exit 1
  fi

  case "$1" in
    -h|--help)
      usage
      ;;
    --check-link)
      shift
      cmd_check_link "$@"
      ;;
    --create-test-video)
      shift
      cmd_create_test_video "$@"
      ;;
    --drop-caches)
      shift
      cmd_drop_caches "$@"
      ;;
    --server)
      shift
      cmd_server "$@"
      ;;
    --client)
      shift
      cmd_client "$@"
      ;;
    --hash)
      shift
      cmd_hash "$@"
      ;;
    *)
      echo "[HATA] Bilinmeyen seçenek: '$1'" >&2
      usage
      exit 1
      ;;
  esac
}

main "$@"
