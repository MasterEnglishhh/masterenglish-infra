# Yêu cầu triển khai và phạm vi còn lại

## Cập nhật ngày 04/11/2026

Frontend đã deploy lên Cloudflare Pages tại `masterenglish-web.pages.dev`, người
dùng xác nhận đăng nhập thành công sau bản vá IPv6 backend. Repo Infra đã chuẩn
bị bỏ service Web, chuyển deploy sang API-only và kiểm tra health qua Nginx/Pages.
Cần áp dụng [các bước chuyển EC2](docs/PAGES_MIGRATION.md) trước khi dừng Web cũ;
việc sửa repo không xác nhận EC2 đã nhận cấu hình hoặc DNS đã chuyển. Các mục
bên dưới là ghi nhận lịch sử giai đoạn triển khai ban đầu ngày 28/10/2026.

Ghi nhận ngày 28/10/2026 từ hai ảnh yêu cầu và trao đổi của người dùng trong chat.

## Yêu cầu thể hiện trong ảnh

- Backend kiến trúc Modular Monolith, tích hợp Docker Compose.
- Chạy online trên VPS/Amazon EC2, có giao diện và domain dùng Cloudflare.
- Chuyển DNS từ nhà cung cấp sang Cloudflare DNS.
- TLS: Browser → Cloudflare edge bằng chứng chỉ CA của edge; Cloudflare → VPS
  bằng Origin CA Certificate.
- Lưu trữ đối tượng dùng MinIO/S3/R2; ảnh ưu tiên R2. Giá/dung lượng miễn phí cần
  xác minh lại khi cấu hình, không coi con số trong ảnh là cam kết hiện hành.
- Docker registry có thể chọn registry trên VPS, Docker Hub hoặc GHCR.
- Triển khai theo CI/CD.
- Báo cáo kỹ thuật, làm việc nhóm và kiểm thử ứng dụng nhóm khác, góp ý/báo lỗi.

Ghi chú nghiệp vụ trong ảnh: luyện tiếng Anh/TOEIC, ba actor (người học, admin
nội dung/giáo viên, admin hệ thống), cần làm rõ chức năng cấp hai, text/ảnh/audio,
loại bài tập và thiết kế câu hỏi có câu hỏi con. Đây là phần phát triển nghiệp vụ,
không được coi là hoàn tất chỉ vì triển khai base thành công.

## Lựa chọn đã chốt trong chat

- Người dùng yêu cầu Nginx làm reverse proxy. Hai ảnh không ghi tên Nginx;
  lựa chọn này đến từ yêu cầu trực tiếp của người dùng.
- GitHub Actions cho CI/CD, GHCR chứa image, EC2 chạy Docker Compose.
- Web: `master.trinhdanghuy.id.vn`; API: `apimaster.trinhdanghuy.id.vn`.
- User Ubuntu riêng `masterenglish`, thư mục `/srv/masterenglish`.
- Hướng dẫn chậm, từng bước; người dùng tự chạy Git commit/push.
- SQL proposal không chạy khi deploy; Flyway runtime hiện V1/V2.

## Trạng thái và việc tiếp theo

Cập nhật 04/11/2026: frontend đã chuyển sang Cloudflare Pages, custom domain
`master.trinhdanghuy.id.vn` Active và người dùng xác nhận đăng nhập được. EC2 giữ
API/PostgreSQL/Nginx; container Web cũ đã dừng. Các mốc 28/10 bên dưới là lịch sử.
Đã bổ sung mã backup R2 mã hóa và restore-check bằng database tạm. Theo kết quả
người dùng cung cấp ngày 04/11, backup ngoài EC2 và restore-check đã thành công
(14 bảng, 90 dòng), đồng thời đã cài cron 02:00 UTC hằng ngày và restore-check
03:00 UTC ngày 1 hằng tháng. Chưa xác nhận lượt cron tự chạy kế tiếp. Hướng dẫn
cấu hình nằm trong [BACKUP_SETUP.md](docs/BACKUP_SETUP.md). Không cần Redis/Kafka
cho bước này.

- CI API/Web, xuất bản image và pull trên EC2 đã thành công.
- PostgreSQL/API/Web chạy trên EC2; health qua Web trả UP.
- Nginx + Origin CA đã cài trên EC2; `nginx -t` thành công và container đang chạy.
- Nameserver đã chuyển sang Cloudflare. Full (strict) đã được xác nhận trên UI;
  người dùng đã kiểm tra HTTPS qua cả hai tên miền và đều nhận health UP.
- Chứng chỉ Origin CA bao phủ cả hai hostname, hết hạn ngày 24/10/2041;
  private key chỉ đặt trên EC2 trong `nginx/certs/`, không đưa lên Git.
- R2 đã đăng ký; bucket `masterenglish-media-production` dùng Standard, public
  access tắt. Token giới hạn Object Read & Write cho bucket đã được người dùng
  tạo và lưu trong `.env.prod` trên EC2. Client/Compose đã triển khai; người dùng
  đã chạy `R2SmokeCheck` thành công ngày 28/10/2026: ghi, đọc lại đúng bytes và xóa
  file thử `_checks/c5a6e4ae-a010-42b1-808a-31de707801f2.txt` bằng SDK Java trong
  API image. API upload/phân quyền file phục vụ nghiệp vụ chưa triển khai.
- AWS OIDC bị chặn bởi tài khoản chưa bật advanced features; không bật nâng cấp
  tài khoản trong chat. Người dùng chọn Infra private và self-hosted runner.
- Runner `masterenglish-ec2`, nhãn `masterenglish-deploy`, đã đăng ký và hiện Idle;
  được cấu hình làm service dưới user `masterenglish`.
- Workflow Deploy thủ công đã chạy thành công ngày 28/10/2026, run
  `40723208232`: sao lưu database, kiểm tra health nội bộ và hai hostname HTTPS
  đều UP. Lần đầu dùng lại chính hai digest đang chạy để xác minh luồng Deploy.
- Backup của lượt đầu: `/srv/masterenglish/backups/20261028T160954Z-TyndUW`.
  Backup hiện chỉ trên cùng EC2, chưa có backup ngoài máy, retention hoặc kiểm
  thử restore đầy đủ. Rollback ứng dụng chỉ thực hiện sau khi đánh giá tương
  thích migration.
- Deploy API có hỗ trợ R2 đã thành công, ba health check đều UP. API digest:
  `ghcr.io/masterenglishhh/masterenglish-api@sha256:56fc18f06442346c37614f3439b31bcaf5875c7ee1664140654da973b0837372`.
  Web digest giữ như `.env.prod.example`. Backup của lượt này:
  `/srv/masterenglish/backups/20261028T164340Z-Cfwvrp`.
- Đã sửa script chờ API HTTP readiness riêng, do Docker trạng thái running và
  Web healthy cũ không chứng minh API mới đã khởi động. 8 tests Deploy đạt;
  lần chạy R2 ban đầu lỗi do kiểm tra quá sớm, không phải bằng chứng lỗi R2.

Khi đổi nameserver zone `trinhdanghuy.id.vn`, đối chiếu đầy đủ các bản ghi hiện có
để bảo toàn dịch vụ khác, gồm `api`, `skillbridge` và mail nếu có. Việc đổi mode
TLS toàn zone cũng cần đối chiếu các hostname đang phục vụ dự án khác.
