# MasterEnglish Infra

Cấu hình chạy API, Web và PostgreSQL trên EC2 bằng Docker Compose. Build image
thực hiện trong repo API/Web; EC2 tải image đã xuất bản lên GHCR theo digest.

## Các file production

| File | Tác dụng |
| --- | --- |
| `compose.production.yaml` | Chạy ba service, cấu hình mạng, volume, RAM, logging và health check |
| `.env.prod.example` | Mẫu biến môi trường, chứa hai image đã chọn; mật khẩu để trống |
| `postgres/init/10-create-app-role.sh` | Tạo role database riêng cho API khi khởi tạo PostgreSQL lần đầu |
| `.github/workflows/ci.yml` | Kiểm tra Compose và role ứng dụng bằng PostgreSQL tạm trên GitHub |

Project production có tên cố định `masterenglish-production`. Volume dữ liệu là
`masterenglish-production_postgres_data`; giữ nguyên project và tên volume sau
khi có dữ liệu. Cấu hình `compose.local.yaml` cũ không dùng cho production;
hướng dẫn chạy local hiện ở repo API.

## Mạng và tài nguyên ban đầu

- `postgres`: PostgreSQL 17, RAM tối đa 384 MiB, shared buffers 64 MiB, tối đa
  40 kết nối. Dữ liệu nằm ở volume riêng.
- `api`: RAM tối đa 768 MiB, Java heap tối đa 60% giới hạn container, pool
  database tối đa 5 kết nối. Role `masterenglish_app` không có quyền quản trị
  PostgreSQL, được làm chủ database ứng dụng để chạy Flyway.
- `web`: RAM tối đa 384 MiB, Node heap tối đa 256 MiB; chỉ publish cổng host
  `127.0.0.1:3000`. Rewrite trong image gọi API ở `http://api:8080`.
- PostgreSQL chỉ ở mạng database nội bộ. API nối mạng database và application;
  Web chỉ nối mạng application. Database và API không publish cổng ra host.
- Log mỗi service dùng driver local, xoay vòng 3 file, mỗi file tối đa 10 MiB.

Đây là giới hạn khởi đầu cho EC2 khoảng 2 GiB RAM và 2 GiB swap, không phải bộ
nhớ được cấp sẵn. Sau khi chạy, kiểm tra `docker stats --no-stream`, log và trạng
thái OOM để điều chỉnh theo tải thực tế.

Web hiện chỉ truy cập từ chính EC2 hoặc SSH tunnel. Hai tên miền đã chọn là
`master.trinhdanghuy.id.vn` cho Web và `apimaster.trinhdanghuy.id.vn` cho API.
File `compose.https.yaml` bổ sung Nginx và Cloudflare Origin CA để phục vụ HTTPS.
Backup và workflow Deploy được cấu hình ở các bước tiếp theo.

Ngày 28/10/2026: người dùng đã xác nhận Nginx chạy trên EC2, Cloudflare dùng
Full (strict), và request HTTPS tới `/api/actuator/health` qua cả hai hostname
đều trả `UP`. Đây là xác nhận triển khai base thủ công; workflow Deploy trên
GitHub Actions và cấu hình backup vẫn cần hoàn thiện.

## Biến môi trường và database

File thật `.env.prod` được tạo trên EC2 trong `/srv/masterenglish`, thuộc user
`masterenglish`, quyền `600` và được Git ignore. Cần hai mật khẩu ngẫu nhiên
khác nhau: `POSTGRES_ADMIN_PASSWORD` và `POSTGRES_APP_PASSWORD`.
Compose từ chối chạy nếu thiếu một trong hai mật khẩu.

`APP_SECURITY_ALLOWED_ORIGINS` trong mẫu là `https://master.trinhdanghuy.id.vn`.
Cookie Secure luôn bật. Không bật Spring profile `local`; API nhận datasource
trực tiếp từ environment do Compose truyền vào.

Script init chỉ tạo role ứng dụng và chuyển quyền sở hữu database cho role đó.
Schema do Flyway trong API image quản lý; image hiện tại có V1/V2. Các SQL
proposal trong tài liệu thiết kế không được chạy trong cấu hình này.

Script init chỉ chạy khi thư mục dữ liệu PostgreSQL trống. Đổi mật khẩu trong
`.env.prod` sau này không tự đổi mật khẩu database; cần đổi đồng bộ trong DB và
cấu hình. Nếu khởi tạo lỗi, xem log và xử lý nguyên nhân; không xóa volume thử lại.

## Các lệnh EC2 sau khi chuyển đủ file và điền cấu hình

Giữ cấu trúc thư mục trong `/srv/masterenglish`, gồm cả script `postgres/init/`.
Validate bằng `--quiet` để tránh in cấu hình chứa mật khẩu:

```bash
cd /srv/masterenglish
docker compose --env-file .env.prod -f compose.production.yaml config --quiet
docker compose --env-file .env.prod -f compose.production.yaml up --detach --wait --wait-timeout 240
docker compose --env-file .env.prod -f compose.production.yaml ps
curl --fail --silent --show-error http://127.0.0.1:3000/api/actuator/health
```

Health check của Web kiểm tra trang chủ và API health qua rewrite. Web healthy
yêu cầu API trả `UP`, bao gồm kết nối database. `up --wait` báo lỗi nếu service
không sẵn sàng trong thời gian chờ.

## Kiểm tra trên GitHub

`Infra CI` chạy khi push main, có pull request hoặc chạy thủ công. Workflow dùng
mật khẩu giả chỉ dành cho CI, validate Compose, khởi động riêng PostgreSQL và
đăng nhập qua TCP bằng role ứng dụng. CI kiểm tra role không có quyền quản trị,
đồng thời tạo bảng để xác minh quyền DDL cho Flyway; bảng kiểm tra được rollback.

Database CI dùng project riêng `masterenglish-infra-ci` trên runner GitHub.
Dọn volume chỉ áp dụng cho project tạm này, không kết nối EC2. CI Infra chưa
kiểm tra toàn bộ API/Web; lần chạy trên EC2 sẽ xác minh kết nối ba service.

## HTTPS theo yêu cầu triển khai

Luồng: Browser → HTTPS bằng chứng chỉ edge → Cloudflare → HTTPS bằng
Cloudflare Origin CA → Nginx trên EC2 → Web/API trong mạng Docker.
Yêu cầu tổng thể và các bước còn lại ghi ở [DEPLOYMENT_REQUIREMENTS.md](DEPLOYMENT_REQUIREMENTS.md).

`nginx/default.conf` chuyển `master.trinhdanghuy.id.vn` tới Web và
`apimaster.trinhdanghuy.id.vn` tới API. `compose.https.yaml` bổ sung Nginx vào
project hiện tại; volume PostgreSQL và `.env.prod` giữ nguyên. Cấu hình Origin CA
cần Cloudflare proxy bật cho hai DNS record và SSL/TLS mode Full (strict).
Chuyển nameserver áp dụng cho toàn bộ zone `trinhdanghuy.id.vn`; kiểm tra đầy đủ
các bản ghi hiện có, gồm dự án khác và mail nếu có, trước khi chuyển.

Chứng chỉ thật và private key chỉ đặt trên EC2 tại:

- `/srv/masterenglish/nginx/certs/origin.pem`
- `/srv/masterenglish/nginx/certs/origin.key`

Chứng chỉ cần bao phủ cả hai tên miền. Thư mục certs và private key cần quyền
hạn chế (700/600). Private key không đưa lên Git hoặc gửi vào chat. Thư mục
`nginx/certs/` được Git ignore, trừ `.gitkeep`.

Origin CA được Cloudflare tin cậy; trình duyệt thông thường không tin cậy khi
truy cập trực tiếp origin bỏ qua Cloudflare. Xác nhận HTTPS cuối cùng qua tên
miền có proxy Cloudflare, không tắt kiểm tra chứng chỉ bằng `curl -k`.

Thứ tự triển khai: xác nhận Cloudflare zone Active và DNS; tạo Origin CA; chuyển
cấu hình/certificate lên EC2; kiểm tra Security Group, firewall và cổng; validate
Nginx rồi mới khởi động. Hướng dẫn cụ thể được thực hiện từng bước, sau khi đã
kiểm tra prerequisite trên. Với zone đang phục vụ dự án khác, kiểm tra ảnh hưởng
trước khi đổi SSL/TLS mode toàn zone; ưu tiên cấu hình theo hostname nếu cần.

Các lệnh sau chỉ chạy khi đã có đủ cấu hình và chứng chỉ trên EC2:

```bash
cd /srv/masterenglish
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml config --quiet
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml run --rm --no-deps nginx nginx -t
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml up --detach --wait --wait-timeout 240
curl --fail --silent --show-error https://master.trinhdanghuy.id.vn/api/actuator/health
curl --fail --silent --show-error https://apimaster.trinhdanghuy.id.vn/api/actuator/health
```

Từ lúc bổ sung Nginx, dùng cả hai `-f` khi quản lý project. Sau khi cập nhật
upstream API/Web, reload Nginx để làm mới địa chỉ container đã phân giải:

```bash
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml exec nginx nginx -s reload
```

CI kiểm tra Nginx bằng chứng chỉ tự ký tạm, chỉ dành cho kiểm tra cú pháp. Chứng
chỉ này không dùng trên EC2 và không thay thế Cloudflare Origin CA. Việc giới
hạn truy cập origin từ Cloudflare và cấu hình IP client đáng tin cậy sẽ được
kiểm tra khi thiết lập Cloudflare; cấu hình hiện chưa coi header IP client là
danh tính dùng cho kiểm soát truy cập hoặc rate limiting.
