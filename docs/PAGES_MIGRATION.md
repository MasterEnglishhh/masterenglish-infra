# Chuyển EC2 sang chỉ chạy backend

Frontend production hiện chạy tại `https://masterenglish-web.pages.dev`; đăng
nhập đã được người dùng xác nhận. API/PostgreSQL tiếp tục chạy trên EC2.
Các thay đổi trong repo chưa tự áp dụng lên `/srv/masterenglish`.

## 1. Commit và kiểm tra CI

Commit/push hai repo riêng:

```text
masterenglish-infra: refactor(deploy): run API independently from Cloudflare Pages
masterenglish-web: ci(web): verify Pages build and retire Docker publishing
```

Đợi Infra CI và Frontend CI xanh. Frontend được Pages Git integration tự deploy;
workflow Deploy production trong Infra chỉ còn ô `api_image`.

## 2. Sao lưu cấu hình EC2 trước khi tải file mới

Chạy trên terminal EC2 với user `masterenglish`:

```bash
cd /srv/masterenglish
umask 077
migration_backup="/srv/masterenglish/backups/pages-migration-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$migration_backup"
cp .env.prod compose.production.yaml compose.https.yaml "$migration_backup/"
cp nginx/default.conf "$migration_backup/nginx.conf"
printf 'Backup: %s\n' "$migration_backup"
```

Giữ đường dẫn vừa hiện để khôi phục khi cần. Không thay project name hoặc volume
`masterenglish-production_postgres_data`. Bước chuyển frontend không thay schema
hay image API/PostgreSQL và không đụng cấu hình Gmail, R2 hoặc certificate.

## 3. Dùng WinSCP cập nhật đúng ba file

| File trong repo Infra | Vị trí trên EC2 |
| --- | --- |
| `compose.production.yaml` | `/srv/masterenglish/compose.production.yaml` |
| `compose.https.yaml` | `/srv/masterenglish/compose.https.yaml` |
| `nginx/default.conf` | `/srv/masterenglish/nginx/default.conf` |

Không tải đè `.env.prod` bằng file example. `WEB_IMAGE` cũ có thể giữ trong
`.env.prod`; cấu hình mới không dùng nó. Các biến khác giữ nguyên, đặc biệt
API_IMAGE, mật khẩu PostgreSQL, JWT/OTP/rate limit, SMTP và R2.

## 4. Kiểm tra rồi tạo lại riêng Nginx

```bash
cd /srv/masterenglish
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml config --quiet
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml config --services
```

Danh sách phải chỉ gồm `postgres`, `api`, `nginx`. Nếu validate lỗi, sửa cấu hình
trước khi tiếp tục. Sau đó kiểm tra Nginx bằng container tạm dùng đúng file mới:

```bash
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml run --rm --no-deps nginx nginx -t
```

Chỉ khi báo syntax/test successful mới chạy:

```bash
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml up -d --no-deps --force-recreate nginx
```

Lệnh chỉ thay Nginx, có thể gián đoạn API ngắn. Cần tạo lại Nginx để cập nhật
bind mount sau khi WinSCP ghi file mới; chỉ reload có thể vẫn đọc inode cũ.
Docker có thể cảnh báo Web là orphan; container cũ vẫn chạy ở bước này.

## 5. Kiểm tra trước khi dừng Web cũ

```bash
curl --fail --silent --show-error https://apimaster.trinhdanghuy.id.vn/api/actuator/health
curl --fail --silent --show-error https://masterenglish-web.pages.dev/api/actuator/health
curl --silent --show-error --head https://master.trinhdanghuy.id.vn/login
```

Hai health phải trả `status: UP`. Nếu domain frontend vẫn trỏ EC2, lệnh cuối
trả 302 với Location sang `https://masterenglish-web.pages.dev/login`. Redirect
là tạm thời và không cache. Nginx vẫn xử lý `/api/` trên hostname cũ để tránh
làm gãy các URL API có sẵn.

Trên Pages, đăng nhập, tải lại `/learn`, đăng xuất và thử OTP bằng tài khoản
online của bạn. Nếu lỗi, giữ Web cũ để xử lý/khôi phục trước.

Chỉ sau khi các kiểm tra trên thành công, kiểm tra đúng container cần dừng:

```bash
docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' masterenglish-production-web-1
```

Kết quả phải là `masterenglish-production web`. Sau đó:

```bash
docker stop masterenglish-production-web-1
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml ps
```

Giữ container Web ở trạng thái stopped để có thể quay lại. Không chạy `down -v`,
không xóa volume PostgreSQL. Không dùng `compose stop web` với file mới vì service
Web không còn trong Compose. `WEB_IMAGE` trong `.env.prod` có thể bỏ sau khi xong.

## 6. Deploy API từ đây về sau

Actions repo Infra → Deploy production → Run workflow → main → chỉ điền
`api_image` đúng digest API đã qua CI. Script lấy từ checkout; cấu hình Nginx và
Compose vẫn lấy trên EC2. Script từ chối trước khi pull/cập nhật nếu còn service
Web hoặc Nginx đang đọc file mount cũ, yêu cầu hoàn tất bước chuyển này trước.

Workflow sao lưu database/cấu hình, chỉ cập nhật API, đợi JSON health UP qua mạng
Nginx, reload Nginx rồi kiểm tra cả hostname API và proxy Pages. Chỉ khi thành
công mới ghi API_IMAGE vào `.env.prod`. Không tự deploy frontend hay dừng/xóa
container Web; thao tác dừng Web chỉ thực hiện một lần ở bước 5.

## Domain chính

Có thể tiếp tục dùng `masterenglish-web.pages.dev`. Nếu muốn dùng
`master.trinhdanghuy.id.vn`, thêm hostname đó ở Pages → Custom domains rồi làm
theo hướng dẫn DNS của Cloudflare. Giữ `apimaster.trinhdanghuy.id.vn` trỏ EC2.
Origin chính và Pages hiện đều đã nằm trong allowlist ở `.env.prod.example`;
kiểm tra allowlist thật trên EC2 trước khi dùng domain mới. Không tự đổi DNS
chỉ vì đã push code Infra.

## Khôi phục cấu hình trong trường hợp cần thiết

Nếu chưa đổi DNS hostname chính khỏi EC2, khôi phục hai Compose và nginx.conf
từ thư mục backup vào đúng các vị trí ban đầu (nginx.conf → nginx/default.conf).
Không khôi phục `.env.prod` cũ sau một deploy API khác nếu chưa đối chiếu image
và migration database.

Nếu đã bỏ WEB_IMAGE, lấy lại riêng giá trị Web từ backup, giữ API_IMAGE hiện tại
cho tới khi đã đánh giá tương thích. Sau đó chạy:

```bash
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml up -d --no-deps web
docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml up -d --no-deps --force-recreate nginx
```

Nếu đã đổi DNS sang Pages, còn cần khôi phục DNS phù hợp. Quy trình này không
khôi phục database và không xóa dữ liệu.
