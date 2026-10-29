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

API đăng ký/OTP còn yêu cầu ba khóa độc lập: `JWT_SECRET`, `OTP_HMAC_SECRET`,
`RATE_LIMIT_SECRET`. Các biến đã được khai báo trong `.env.prod.example` và được
Compose truyền vào API; CI chỉ dùng khóa fixture, không dùng cho deploy. Tạo khóa
ngẫu nhiên riêng cho production, giữ trong `.env.prod` trên EC2, không dùng khóa
local. Để gửi OTP thật, điền `MAIL_FROM`, `SMTP_HOST`, `SMTP_PORT`,
`SMTP_USERNAME`, `SMTP_PASSWORD`, chọn TLS theo nhà cung cấp rồi bật
`MAIL_ENABLED=true`. Mặc định production tắt mail; không triển khai hộp thư
Mailpit của môi trường local ra Internet. Chi tiết ở
[hướng dẫn API](../masterenglish-api/docs/REGISTRATION_SETUP.md).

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

## Deploy thủ công từ GitHub Actions

Runner `masterenglish-ec2` được cài thành dịch vụ trên EC2, chạy bằng user
`masterenglish`, nhãn `masterenglish-deploy`, gắn riêng với repo Infra private.
Chỉ người được tin cậy mới được sửa workflow/repo: runner có quyền Docker và đọc
cấu hình production. Không gắn runner này với workflow pull request. Build/test
API và Web tiếp tục dùng runner GitHub, không chạy trên EC2.

`Deploy production` trong `.github/workflows/deploy.yml` chỉ có trigger thủ công,
chạy từ `main` và khi repo private. Chọn **Actions → Deploy production → Run
workflow → main**, điền `api_image` và `web_image` bằng hai dòng **Deploy by digest**
từ workflow xuất bản tương ứng, rồi chạy. Ví dụ đúng định dạng nằm trong
`.env.prod.example`; không dùng tag `latest` hay tag `sha-...` ở ô digest.

Workflow checkout script rồi chạy ngay trên EC2. Nó sử dụng các file production
đã cài tại `/srv/masterenglish`; không tự đồng bộ cấu hình hạ tầng từ checkout.
Nếu sửa Compose/Nginx, cần review, validate và chuyển cấu hình lên EC2 riêng
trước khi dùng workflow cập nhật image. Dịch vụ runner cần quyền Docker và
đăng nhập GHCR dưới user `masterenglish`; PAT đọc package có thời hạn cần được
cập nhật khi hết hạn. Không dùng token của repo Infra để đọc package repo khác.

Script `scripts/deploy.sh` thực hiện:

1. Chỉ nhận digest đúng repo API/Web, kiểm tra các file và khóa deploy bằng
   `flock`. GitHub cũng giới hạn một lượt deploy đồng thời, không hủy lượt đang chạy.
2. Tải image API/Web, yêu cầu còn ít nhất 1 GiB ổ đĩa.
3. Tạo thư mục backup riêng với quyền hạn chế: lưu `.env.prod`, Compose, cấu hình
   Nginx và database dump dạng custom. Xác minh dump đọc được bằng `pg_restore --list`
   trước khi cập nhật. Đây chưa phải kiểm thử khôi phục database đầy đủ.
4. Cập nhật riêng API/Web và chờ health, kiểm tra rồi reload Nginx để làm mới
   địa chỉ container. Không cập nhật container PostgreSQL/Nginx hoặc xóa volume.
   Vì API chưa có Docker healthcheck và Web có thể giữ trạng thái healthy cũ,
   script còn gửi request trực tiếp từ container Web tới API, tối đa 60 lần,
   mỗi request timeout 3 giây và cách nhau 2 giây, yêu cầu status UP trước reload.
5. Kiểm tra health qua localhost và cả hai hostname HTTPS qua Cloudflare.
6. Chỉ sau khi đạt, ghi hai image vào `.env.prod` bằng thao tác thay file nguyên
   tử, giữ các biến khác và quyền `600`; ghi kết quả vào Summary của workflow.

Lần đầu chọn lại chính hai digest đang chạy để xác minh quyền runner, backup và
luồng Deploy. Deploy có thể gây gián đoạn ngắn khi thay container trên một EC2;
đây không phải triển khai không downtime hoặc cân bằng tải.

### Khi workflow thất bại

Nếu tải image hoặc sao lưu lỗi, script dừng trước khi cập nhật container. Khi
đã bắt đầu cập nhật, không có tự động khôi phục database/rollback image vì
Flyway có thể đã thay schema. Workflow báo lỗi, giữ backup, và `.env.prod` giữ
cặp image thành công trước đó nếu lỗi xảy ra trước bước ghi nhận cuối.
Container đang chạy có thể khác nội dung `.env.prod` sau một lần cập nhật lỗi;
kiểm tra trạng thái trước khi chạy lại.

Xem `docker compose ... ps` và logs có giới hạn trên EC2 để chẩn đoán, không
in `.env.prod` hoặc `docker inspect` toàn bộ container vì có credential.
Sau khi đánh giá tương thích schema, có thể Run workflow lại với hai digest
cũ trong bản `.env.prod` backup để rollback ứng dụng. Không khôi phục database
hay xóa volume tự động. Khôi phục dữ liệu cần quy trình riêng và kiểm thử trước.

Backup được lưu trên chính EC2 tại `/srv/masterenglish/backups/`, chưa được
mã hóa/chuyển sang storage ngoài máy hoặc đặt lịch/retention. Theo dõi dung lượng,
giữ bản cần thiết và hoàn thiện backup ngoài máy trước khi lưu dữ liệu quan trọng.

Bốn secrets `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_SSH_PRIVATE_KEY`,
`DEPLOY_SSH_KNOWN_HOSTS` thuộc phương án SSH trước đây, không được workflow
self-hosted này sử dụng. Sau khi Deploy thành công sẽ dọn key/secrets không dùng;
không xóa key PuTTY quản trị hiện tại. Phương án này không cần AWS OIDC hoặc
mở thêm SSH cho máy GitHub.

CI Infra chạy `python3 -m unittest discover -s tests -v` để mô phỏng lỗi tải image,
sao lưu, cập nhật và health; xác minh không cập nhật khi backup lỗi, không ghi
nhận thành công giả, giữ mật khẩu/quyền file và không chạy lệnh xóa volume.
Các tests này không kết nối EC2; lần chạy Deploy thật vẫn phải kiểm tra riêng.

## R2 media storage

Bucket `masterenglish-media-production` dùng Standard storage, public access tắt.
Các biến `R2_ENDPOINT`, `R2_REGION`, `R2_BUCKET`, `R2_ACCESS_KEY_ID` và
`R2_SECRET_ACCESS_KEY` được lưu trong `.env.prod` trên EC2. Endpoint là HTTPS S3
origin từ Cloudflare, không thêm path của bucket. Token chỉ có Object Read & Write
cho bucket media này. Không sử dụng bucket media cho database backup.

Compose truyền các biến R2 chỉ cho service API; Web/PostgreSQL/Nginx không nhận
credential R2. `R2_ENABLED` mặc định false để việc bổ sung cấu hình không bật
storage ngoài ý muốn. Thứ tự cập nhật:

1. Build/test, xuất bản image API có `R2Configuration` và `R2SmokeCheck`.
2. Commit/push cấu hình Infra, kiểm tra CI; chuyển `compose.production.yaml`
   mới lên EC2. Giữ nguyên file `.env.prod` thật, không chép mẫu đè lên.
3. Trong `.env.prod`, đặt `R2_ENABLED=true` và điền đủ năm biến kết nối.
4. Chạy Deploy với API digest mới và Web digest đang chạy. Compose sẽ chuyển
   biến vào container mới. Deploy kiểm tra ứng dụng/database, chưa kiểm tra R2.
5. Chạy công cụ `R2SmokeCheck` theo README repo API để xác minh ghi/đọc/xóa file.

R2SmokeCheck không tự chạy trên mỗi lượt Deploy, không chạy khi API startup và
không kết nối DB. Nó chỉ đụng đến object `_checks/<UUID>.txt` riêng của lượt kiểm
tra; nếu xóa lỗi thì vào bucket kiểm tra file thử còn lại. Giữ quyền `.env.prod`
600, không in file hoặc cấu hình Compose đầy đủ vào log. Token hết hạn/thu hồi
cần cập nhật trên EC2 và recreate API qua Deploy.
