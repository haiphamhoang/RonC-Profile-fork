# Triển khai RonC Profile lên VPS (Ubuntu 24.04)

[English](DEPLOY.md) · Tiếng Việt

Chạy RonC Profile ở chế độ server (REST API, web panel, MCP) phía sau nginx có HTTPS. Chọn Docker Compose (khuyến nghị) hoặc cài native bằng systemd. Ở cả hai cách, cổng `8000` chỉ nghe trên `127.0.0.1`; mọi truy cập từ ngoài đi qua nginx và cần API token.

## Cách A — Docker Compose (khuyến nghị)

Cần VPS Linux x86_64 có Docker Engine và Compose plugin. Image dựng trên nền Debian 13 slim, kèm Python, Xvfb và thư viện trình duyệt; tiến trình chạy bằng user không phải root (UID 1000). Bản Camoucat cố định, dữ liệu GeoIP và model fpgen sẽ được tải vào volume `ronc-data` ở lần khởi động đầu tiên, giúp image gọn và build lại nhanh; engine Chrome tải trình duyệt ở lần dùng đầu tiên. Nên chừa vài GB ổ đĩa cho volume dữ liệu.

```bash
apt-get update
apt-get install -y docker.io docker-compose-v2 nginx certbot python3-certbot-nginx
git clone https://github.com/chunganhhao/RonC-Profile.git /opt/ronc-profile
cd /opt/ronc-profile
cp docker-compose.example.yml docker-compose.yml
TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
cat > .env <<EOF
FOXPROFILE_API_TOKEN=$TOKEN
EOF
chmod 600 .env
docker compose build
docker compose up -d
docker compose ps
curl -s http://127.0.0.1:8000/api/v1/info    # "headless":"virtual", "auth_required":true
echo "Token: $TOKEN"   # lưu vào trình quản lý mật khẩu
```

Ví dụ này chỉ mở cổng `8000` trên `127.0.0.1`, giữ profile, log và cache trình duyệt trong volume `ronc-data` gắn vào `/data`, và tăng `/dev/shm` cho trình duyệt. Lệnh `docker compose up -d` trả về ngay còn lần khởi động đầu tiên tải bản Camoucat (~1,3 GB); theo dõi bằng `docker compose logs -f` và chờ `docker compose ps` báo healthy. `FOXPROFILE_HEADLESS` mặc định là `virtual`; có thể đổi trong `environment` của `docker-compose.yml`. Sandbox Chromium của engine Chrome cần user namespace, nên file ví dụ bật `seccomp:unconfined` và `apparmor:unconfined`; bỏ hai dòng đó nếu chỉ dùng profile Camoufox.

Image dựng sẵn được workflow `Docker image` phát hành lên GHCR: `:latest` và `:main` khi push lên `main`, `:X.Y.Z` / `:X.Y` khi gắn tag `vX.Y.Z`. Muốn triển khai mà không build trên VPS, đặt `image: ghcr.io/chunganhhao/ronc-profile:latest` trong `docker-compose.yml`, bỏ khối `build:`, rồi chạy `docker compose pull && docker compose up -d`. Nếu package còn để private, hãy chạy `docker login ghcr.io` trước hoặc chuyển nó sang public trong mục Packages của repository.

Xem log bằng `docker compose logs -f`. Volume `ronc-data` vẫn còn sau khi build lại và sau `docker compose down`; còn `docker compose down -v` sẽ xóa profile và cache trình duyệt, còn khởi động lại thì dùng lại bản trình duyệt đã cache. Nếu muốn dùng thư mục trên host thay cho volume, đổi dòng volume thành `./data:/data` và chạy trước `mkdir -p data && chown -R 1000:1000 data`.

### Khóa profile trình duyệt sau khi khởi động lại

Khi container bị kill hoặc rollout, Chromium có thể để lại `SingletonLock -> <tên-host-cũ>-<pid>` (cùng `SingletonCookie` và `SingletonSocket`) trong `/data/camoufox_data/<profile>`. Sau khi khởi động lại container nhận hostname mới, nên Chromium báo `Profile in use` / `on another computer` và không mở được profile (exit code 21). Firefox cũng có thể để lại symlink `lock` cũ.

Entrypoint Docker giờ tự khắc phục trước khi API chạy:

1. Giữ `flock` độc quyền trên `$FOXPROFILE_DATA_DIR/.ronc-profile-owner.lock` suốt vòng đời container.
2. Khi đã là chủ sở hữu duy nhất, entrypoint chỉ xóa các **symlink** runtime `SingletonLock`, `SingletonCookie`, `SingletonSocket` (Chromium/Fury) và `lock` (Firefox/Camoufox) ở thư mục gốc của từng profile. Nó không đi theo liên kết, không sửa dữ liệu profile, không xóa tệp thường trùng tên khóa, `.parentlock`, hay các thư mục import/xóa/đổi tên đang dở. Sau đó ứng dụng khởi động và mở profile như bình thường; không cần chạy tay `rm` sau mỗi lần pod restart.

**Chỉ chạy một container cho mỗi thư mục dữ liệu profile.** Không scale nhiều replica hoặc gắn `ronc-data` vào một container khác đang chạy. Container thứ hai dùng cùng thư mục sẽ bị từ chối với thông báo `profile data root ... is held by another running container` cho đến khi container đầu thoát. Trên Kubernetes dùng `strategy.type: Recreate` (hoặc PVC `ReadWriteOncePod`) và một replica; khi rolling update, pod mới có thể bị từ chối và thử lại cho đến khi pod cũ nhả khóa. Kernel tự nhả khóa ngay cả khi container bị force-kill. Bước dọn dẹp lúc khởi động này chỉ xóa khóa cũ, không tự mở lại các profile đã đóng trước khi restart.

Kiểm tra log khởi động sau `docker compose up -d`:

```bash
docker compose logs | grep -E '\[entrypoint\]|\[profile-locks\]'
```

## Cách B — Cài native (systemd)

### 1. Gói hệ thống và user riêng

```bash
apt-get update
apt-get install -y git python3-venv xvfb libgtk-3-0t64 libx11-xcb1 libasound2t64 \
  libdbus-glib-1-2 nginx certbot python3-certbot-nginx
useradd --system --create-home --home-dir /opt/ronc-profile --shell /usr/sbin/nologin roncprofile
```

Ubuntu 22.04: dùng `libgtk-3-0` và `libasound2` (không có hậu tố `t64`).

### 2. Code, thư viện, trình duyệt

```bash
runuser -u roncprofile -- bash -c '
cd /opt/ronc-profile
git clone https://github.com/chunganhhao/RonC-Profile.git app
cd app
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m camoucat fetch
'
```

### 3. Cấu hình

```bash
TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
cat > /opt/ronc-profile/app/.env <<EOF
FOXPROFILE_API_TOKEN=$TOKEN
FOXPROFILE_HEADLESS=virtual
FOXPROFILE_API_HOST=127.0.0.1
FOXPROFILE_API_PORT=8000
EOF
chown roncprofile:roncprofile /opt/ronc-profile/app/.env && chmod 600 /opt/ronc-profile/app/.env
chmod 750 /opt/ronc-profile
echo "Token: $TOKEN"   # lưu vào trình quản lý mật khẩu
```

### 4. Service

```bash
cp deploy/ronc-profile.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now ronc-profile
curl -s http://127.0.0.1:8000/api/v1/info    # "headless":"virtual", "auth_required":true
```

## nginx + HTTPS

Xem [deploy/nginx-ronc-profile.conf](../deploy/nginx-ronc-profile.conf). Nếu máy đã có nginx phục vụ site khác, chỉ thêm file site mới, chạy `nginx -t` trước khi reload, và không bật firewall khi chưa kiểm tra các dịch vụ đang chạy.

Kiểm tra:

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://<domain>/                  # 200
curl -s -o /dev/null -w "%{http_code}\n" https://<domain>/api/v1/profiles   # 401
curl -s -m 5 http://<ip>:8000/ || echo "8000 đóng với Internet (đúng)"
```

## Cập nhật

Docker Compose:

```bash
cd /opt/ronc-profile
git pull
docker compose build
docker compose up -d
```

Cài native:

```bash
runuser -u roncprofile -- git -C /opt/ronc-profile/app pull
systemctl restart ronc-profile
```

Chạy `git` bằng root trên thư mục của user `roncprofile` sẽ bị từ chối ("dubious ownership"), nên với bản cài native luôn dùng `runuser`.

## Lưu ý về IP của VPS

IP của VPS thuộc dải datacenter. Cloudflare và nhiều trang khác nhận ra điều này, nên dù vân tay sạch và múi giờ khớp IP, Turnstile thường vẫn hiện checkbox thay vì tự qua. Profile chạy trên VPS nên dùng proxy residential hoặc 4G; nút **Kiểm tra IP** trong hộp thoại profile sẽ cảnh báo khi IP bị gắn nhãn datacenter/hosting.
