# MasterEnglish Infra

EC2 chạy PostgreSQL, Spring Boot API và Nginx. Frontend chạy riêng trên
Cloudflare Pages tại `https://masterenglish-web.pages.dev`, tự deploy từ repo
`masterenglish-web`. API image được build/test ở repo API và xuất bản lên GHCR.

**Nếu EC2 còn chạy container Web, thực hiện [chuyển sang Pages](docs/PAGES_MIGRATION.md)
trước khi chạy workflow Deploy production mới.** Push repo không tự đồng bộ
Compose/Nginx tại `/srv/masterenglish` và không tự dừng container cũ.

## Cấu hình production

| File | Tác dụng |
| --- | --- |
| `compose.production.yaml` | PostgreSQL và API, mạng/volume/RAM/logging |
| `compose.https.yaml` | Nginx HTTPS, phụ thuộc API thay vì Web |
| `nginx/default.conf` | Proxy API, chuyển URL frontend cũ sang Pages |
| `.env.prod.example` | Mẫu cấu hình; không chứa credential thật |
| `scripts/deploy.sh` | Sao lưu và deploy riêng API |
| `scripts/backup.py` | Backup mã hóa ra R2, kiểm tra khôi phục và lịch cron |
| `.env.backup.example` | Mẫu credential bucket backup riêng và khóa mã hóa |
| `.github/workflows/deploy.yml` | Deploy thủ công trên runner EC2, chỉ nhập api_image |

Project name giữ nguyên `masterenglish-production`; volume database là
`masterenglish-production_postgres_data`. Không đổi tên project/volume và không
chạy `down --volumes` trên production.

- PostgreSQL 17: tối đa 384 MiB, shared buffers 64 MiB, 40 connections; API dùng
  role riêng `masterenglish_app`, không có quyền quản trị PostgreSQL.
- API: tối đa 768 MiB, heap 60%, pool 5 connections; không publish cổng ra host.
- Nginx: tối đa 96 MiB; publish 80/443, phụ thuộc API đã khởi động. Không có Web
  container hoặc listener localhost:3000 trong cấu hình mới.
- Database chỉ ở mạng nội bộ; API nối mạng database và application. Log local
  xoay vòng ba file, mỗi file tối đa 10 MiB. Điều chỉnh tài nguyên theo tải thực.

## Environment và dữ liệu

File thật `/srv/masterenglish/.env.prod` thuộc user `masterenglish`, quyền 600,
được Git ignore. Giữ các mật khẩu và khóa production hiện có; không tải đè bằng
example hoặc copy khóa local/CI lên production.

Biến bắt buộc: POSTGRES_ADMIN_PASSWORD, POSTGRES_APP_PASSWORD, API_IMAGE,
JWT_SECRET, OTP_HMAC_SECRET và RATE_LIMIT_SECRET. Không cần WEB_IMAGE; nếu biến
cũ vẫn ở `.env.prod`, Compose mới bỏ qua nó. Workflow chỉ cập nhật API_IMAGE,
giữ các giá trị khác cùng quyền file.

SMTP dùng MAIL_ENABLED, MAIL_FROM, SMTP_HOST, SMTP_PORT, SMTP_USERNAME,
SMTP_PASSWORD và tùy chọn TLS. Gmail/SMTP và R2 vẫn ở backend EC2. Mẫu mặc định
MAIL_ENABLED=false; dùng cấu hình production hiện có để gửi OTP. Cookie Secure
luôn bật, không bật profile `local` trong Docker production.

APP_SECURITY_ALLOWED_ORIGINS cần đúng origin frontend đang sử dụng, phân cách
bằng dấu phẩy, không wildcard. Hiện mẫu có domain chính và Pages:

```env
APP_SECURITY_ALLOWED_ORIGINS=https://master.trinhdanghuy.id.vn,https://masterenglish-web.pages.dev
```

Flyway trong API quản lý schema (bản auth có V1–V5); không chạy SQL proposal.
Init script PostgreSQL chỉ tạo role khi volume lần đầu còn trống. Thay mật khẩu
trong `.env.prod` không tự đổi mật khẩu database; không xóa volume để thử lại.

## HTTPS và frontend

API: Browser/Pages Function → Cloudflare → Origin CA → Nginx → API. Giữ
`apimaster.trinhdanghuy.id.vn` trỏ EC2, Cloudflare Full (strict). Certificate/key
chỉ đặt trên EC2 ở `nginx/certs/origin.pem` và `origin.key`, quyền hạn chế 700/600.
Không đưa certificate private key lên Git hoặc chat.

Nếu `master.trinhdanghuy.id.vn` vẫn trỏ EC2, Nginx chuyển URL frontend sang Pages
bằng 302 không cache, giữ path/query. `/api/` trên hostname cũ vẫn được proxy.
Muốn frontend dùng domain chính, thêm Custom domain trong Pages rồi cấu hình DNS;
không chuyển domain API. Pages Function tiếp tục gọi API qua HTTPS public và giữ
cookie/CSRF trên origin frontend. Không cache các phản hồi auth.

## Deploy API từ GitHub Actions

Runner `masterenglish-ec2` chạy dịch vụ bằng user `masterenglish`, nhãn
`masterenglish-deploy`, gắn repo Infra private. Runner có quyền Docker và đọc
production env; chỉ người tin cậy được sửa repo/workflow. Không chạy PR trên
runner production. CI/API build vẫn dùng GitHub-hosted runners.

Chọn **Actions → Deploy production → Run workflow → main**, điền duy nhất
`api_image` bằng dòng Deploy by digest từ Backend CI:

```text
ghcr.io/masterenglishhh/masterenglish-api@sha256:<64 ký tự hex>
```

Runner cần đăng nhập GHCR bằng credential có quyền đọc package API. PAT hết hạn
phải được cập nhật dưới user chạy runner; không in `.env.prod` hoặc toàn bộ
`docker inspect` chứa environment để chẩn đoán.

Script thực hiện:

1. Kiểm tra digest, file, khóa đồng thời bằng flock; validate Compose chỉ còn
   postgres/api/nginx và Nginx đang đọc đúng config mới. Còn Web/config cũ thì
   dừng trước khi pull hay đổi API, yêu cầu hoàn tất migration trước.
2. Pull API, yêu cầu còn ít nhất 1 GiB ổ đĩa.
3. Sao lưu env/Compose/Nginx và pg_dump dạng custom vào backups/ quyền hạn chế;
   kiểm tra dump đọc được bằng pg_restore --list trước khi cập nhật.
4. Chỉ cập nhật API, không thay PostgreSQL/Nginx. Dùng wget trong Nginx để đợi
   JSON health UP (60 lần, timeout 3 giây, cách nhau 2 giây), rồi test/reload Nginx.
5. Kiểm tra health HTTPS của API và API proxy trên Pages; chỉ thành công mới ghi
   API_IMAGE vào env nguyên tử và ghi Summary. Không build/deploy frontend.

Deploy có thể gián đoạn ngắn trên một EC2. Nếu lỗi trước backup/update thì chưa
đổi API. Nếu đã cập nhật, container có thể khác image trong `.env.prod`; kiểm tra
trạng thái trước khi thử lại. Không tự rollback database hoặc image sau lỗi vì
Flyway có thể đã đổi schema. Sau khi đánh giá tương thích, có thể dùng digest
API cũ để deploy lại; không tự khôi phục dump hoặc xóa volume.

Backup trước deploy vẫn lưu trên cùng EC2. Quy trình backup mã hóa ra R2 và khôi
phục thử nằm trong [BACKUP_SETUP.md](docs/BACKUP_SETUP.md): tạo bucket riêng, giữ
bản ngày 7 ngày/bản Chủ nhật 30 ngày bằng R2 lifecycle, chạy backup 02:00 UTC và
khôi phục thử mỗi tháng. Cần cấu hình và bật cron trên EC2; push repo không tự bật.
Credential/khóa giải mã ở `.env.backup` riêng, không dùng lại khóa bucket media.

## Deploy API lên Staging

1. Mở **Backend CI** trong repo API, chọn **Run workflow** với nhánh `dev`. Khi CI đạt, job publish đưa image có tag `staging-<commit-sha>` lên GHCR. Lấy giá trị **Deploy by digest** trong Summary.
2. Mở **Deploy staging** trong repo Infra, chọn **Run workflow → main** và điền `api_image` bằng digest ở bước trên. Workflow dùng runner EC2 hiện có và Docker login GHCR của user chạy runner.

EC2 cần có `/srv/masterenglish-staging/.env.staging`, `compose.yaml` và `compose.staging.yaml`. Lệnh deploy dùng project `masterenglish-staging`, xác minh bản sao lưu PostgreSQL trước khi đổi API và chỉ ghi digest vào `.env.staging` khi cả API nội bộ, Tunnel HTTPS và Pages Preview trả health `UP`.

## Kiểm tra và log

```bash
cd /srv/masterenglish
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml config --quiet
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml ps
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml logs -f --tail 100 api
```

Infra CI validate Compose, test Nginx bằng certificate giả tạm và PostgreSQL
role trên database CI riêng. `python3 -m unittest discover -s tests -v` kiểm tra
ordering deploy, health/retry, backup lỗi, cấu hình cũ, mount cũ và việc chỉ thay
API. Không kết nối EC2. Dọn volume trong CI chỉ áp dụng project CI tạm.
CI còn kiểm tra lỗi backup và chạy `python3 -B tests/backup_integration.py`: dump
PostgreSQL 17 thật, mã hóa/giải mã rclone crypt với kho local rồi khôi phục đầy đủ
trên database tạm; không truy cập R2 production.

Yêu cầu/historic setup: [DEPLOYMENT_REQUIREMENTS.md](DEPLOYMENT_REQUIREMENTS.md).
