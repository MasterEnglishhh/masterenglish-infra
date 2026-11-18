# Backup PostgreSQL được mã hóa lên R2

Frontend chạy trên Pages; quy trình này chạy bằng user `masterenglish` trên EC2,
không cần sudo. Chưa tự bật trên production khi push repo. Dữ liệu thật chỉ được
backup sau khi bạn tạo bucket, cấu hình EC2 và chạy kiểm tra bên dưới.

## 1. Tạo kho riêng trên Cloudflare

Trong **R2 Object Storage**, tạo bucket:

- Tên: `masterenglish-backups-production`.
- Storage class: **Standard**; giữ public access/r2.dev tắt.
- Không cần custom domain hoặc CORS.
- Tạo R2 API token **Object Read & Write**, chỉ áp dụng cho bucket backup này.
  Không dùng lại token/bucket `masterenglish-media-production`.
- Ghi lại **S3 API endpoint**, Access Key ID và Secret Access Key ở nơi riêng tư.
  Không dán credential vào chat, Git hoặc GitHub workflow.

Ở **Settings → Object lifecycle rules** của bucket, tạo hai quy tắc:

| Prefix | Hành động |
| --- | --- |
| `production/daily/` | Delete objects sau 7 ngày |
| `production/weekly/` | Delete objects sau 30 ngày |

Chọn đúng prefix; không áp dụng xóa toàn bucket. R2 xử lý lifecycle bất đồng bộ;
không coi thời hạn trên là thời điểm xóa chính xác đến phút. Script không có lệnh
xóa backup trên R2. Quyền token Read & Write vẫn cho phép xóa object, nên đây chưa
phải kho chống xóa/WORM. [Hướng dẫn lifecycle của Cloudflare](https://developers.cloudflare.com/r2/buckets/object-lifecycles/).

## 2. Cài script trên EC2

Qua WinSCP, chép `scripts/backup.py` vào
`/srv/masterenglish/scripts/backup.py`. Không tải đè `.env.prod`.
Script dùng Python **3.11+**, Docker và Compose đang có trên EC2.

```bash
cd /srv/masterenglish
python3 --version
docker pull rclone/rclone@sha256:2687085f718d3c628f7fdfb77c52a1d344332aed543110bb88088f2c70d43eb5
docker pull postgres:17
python3 scripts/backup.py configure
```

Nhập endpoint HTTPS, tên bucket và hai credential khi được hỏi. Credential được
ẩn khi nhập. Script sinh riêng mật khẩu/salt mã hóa ngẫu nhiên và tạo
`/srv/masterenglish/.env.backup` quyền 600. Chạy bằng user `masterenglish`, cũng là
user sở hữu `.env.prod` và chạy deploy. Không cần chmod executable vì gọi Python.

**Lưu một bản `.env.backup` ngoài EC2 trong password manager/kho bí mật trước khi
tiếp tục.** Đây là khóa mở backup; mất file này có thể khiến các bản backup không
thể giải mã. `BACKUP_CRYPT_PASSWORD` và `BACKUP_CRYPT_SALT` được rclone obscure,
vẫn khôi phục ngược được; không coi file env đã được mã hóa. Không tạo lại khóa
mỗi lần deploy. Giữ khóa cũ nếu đổi token R2 hoặc chuyển nơi lưu trữ.

Sáu biến nằm trong `.env.backup.example` chỉ dành cho backup. Không cần thêm vào
`.env.prod`, Compose, frontend hay Cloudflare Pages. Không đưa env thật lên Git.
[Rclone crypt](https://rclone.org/crypt/) mã hóa nội dung trước khi gửi ra khỏi EC2;
[obscure](https://rclone.org/commands/rclone_obscure/) chỉ che mật khẩu trong cấu hình.

## 3. Chạy backup và khôi phục thử lần đầu

```bash
cd /srv/masterenglish
python3 scripts/backup.py run
python3 scripts/backup.py list
python3 scripts/backup.py restore-check
python3 scripts/backup.py status
```

Kết quả thành công có event `backup_verified`, `restore_check_verified`, và hai
mục `ok: true` khi xem status. Mỗi lệnh phải trả exit code 0. Trong R2 sẽ có object
`production/daily/<UTC>-<mã-ngẫu-nhiên>.tar.bin`; Chủ nhật có thêm bản cùng nội dung
ở `production/weekly/`. Ngày giờ/prefix không mã hóa để lifecycle hoạt động.

Mỗi lần chạy:

1. Giữ chung `.deploy.lock` với deploy; có deploy/backup/restore khác thì dừng và
   báo lỗi trước khi truy cập database. Có thể thử lại sau khi lượt kia kết thúc.
2. Sao lưu cấu hình rồi tạo snapshot `pg_dump --format=custom` trên PostgreSQL 17.
   Database vẫn phục vụ ứng dụng; dump có snapshot nhất quán.
3. Đóng gói dump, manifest/checksum, `.env.prod`, hai file Compose,
   `nginx/default.conf`, `postgres/init/10-create-app-role.sh`.
4. Mã hóa với rclone crypt, upload R2, tải lại/giải mã và so SHA-256 toàn archive.
   Chỉ ghi nhận thành công khi tất cả bản ngày/tuần đều khớp.

`restore-check` tự chọn bản ngày mới nhất, kiểm tra checksum của dump/cấu hình,
khôi phục đầy đủ vào container PostgreSQL 17 tạm, đối chiếu danh sách bảng và
Flyway, rồi đọc số dòng của từng bảng. Có thể chọn bản cụ thể:

```bash
python3 scripts/backup.py restore-check --key daily/<tên-chính-xác-từ-lệnh-list>.tar
```

Container thử có tên ngẫu nhiên `masterenglish-restore-check-*`, không nối mạng,
không mở cổng, không gắn volume production; tối đa 256 MiB RAM/0.5 CPU. Script chỉ
xóa container/volume tạm đã xác minh nhãn sở hữu. Không ghi đè database đang chạy.
Không so số dòng với database sống vì người dùng có thể tiếp tục cập nhật dữ liệu
trong lúc backup; số dòng báo cáo thuộc snapshot đã khôi phục.

## 4. Bật lịch sau khi bước 3 thành công

Kiểm tra host dùng UTC rồi cài lịch cho chính user `masterenglish`:

```bash
timedatectl show --property=Timezone --value
python3 scripts/backup.py install-cron
crontab -l
```

- Backup mỗi ngày **02:00 UTC = 09:00 Việt Nam**.
- Khôi phục thử ngày 1 mỗi tháng **03:00 UTC = 10:00 Việt Nam**.
- Bản tuần được tạo vào Chủ nhật UTC; giữ theo lifecycle R2 đã cài ở bước 1.

Script từ chối cài cron khi host không ở UTC hoặc chưa có backup và restore-check
thành công gần đây. Nếu thiếu cron/dịch vụ cron, nhờ tài khoản quản trị EC2 kiểm tra;
không cần cấp sudo rộng cho user ứng dụng. Cài lại chỉ thay block backup của script,
giữ các job khác. Không tự chỉnh múi giờ máy chủ.

## Theo dõi và xử lý lỗi

```bash
cd /srv/masterenglish
tail -n 40 backups/offsite/cron.log
python3 scripts/backup.py status
df -h /srv/masterenglish
```

`status` trả exit 1 nếu backup quá 26 giờ, restore quá 35 ngày, chưa có kết quả,
hoặc lượt thử mới nhất thất bại. Thành công cũ không che lỗi mới. Có log và trạng
thái để giám sát; **chưa tự gửi cảnh báo email**. Kiểm tra cron log sau lịch đầu
tiên, rồi đưa `status` vào giám sát ngoài máy khi triển khai phần cảnh báo.

Thông báo lỗi không in env, dữ liệu SQL hoặc stderr từ công cụ để tránh lộ dữ liệu.
Nếu transfer lỗi, kiểm tra endpoint/token/bucket và kết nối Docker → Internet;
nếu database lỗi, kiểm tra trạng thái PostgreSQL/log container riêng. Đừng gửi env
hoặc toàn bộ `docker inspect` lên chat. Backup lỗi không thay dữ liệu production.

Thư mục tạm dưới `backups/offsite/` quyền 700 chứa dữ liệu chưa mã hóa trong lúc
chạy; được dọn khi kết thúc bình thường hoặc lỗi được xử lý. Nếu máy mất điện hoặc
tiến trình bị SIGKILL, có thể còn `.work-*`/`.restore-*`; chỉ dọn sau khi chắc chắn
không còn job chạy và kiểm tra đúng đường dẫn. Cần dung lượng cho dump, archive và
bản tải lại cùng lúc; ngưỡng tối thiểu 1 GiB chỉ phù hợp database nhỏ hiện tại.
Cron log và các backup local trước deploy chưa tự xoay vòng/xóa; theo dõi ổ đĩa.

Tạm tắt lịch: mở `crontab -e`, chỉ bỏ block giữa
`# BEGIN masterenglish-offsite-backup` và `# END masterenglish-offsite-backup`.
Không dùng `crontab -r` vì có thể xóa job khác.

## Phạm vi và khi cần khôi phục thật

- RPO mục tiêu khoảng 24 giờ khi lịch chạy thành công; chưa có PITR/WAL streaming.
- Backup này gồm database/cấu hình, **không gồm** object ảnh/audio trong bucket
  media, Origin CA private key hoặc `.env.backup`. Media cần chính sách lưu riêng;
  certificate có thể cấp lại; khóa giải mã phải giữ ngoài EC2.
- Test fixture trong CI dùng PostgreSQL thật và rclone crypt thật với kho local;
  không dùng credential R2/EC2 và không chứng minh R2 production đã được bật.
- `restore-check` là diễn tập, không phải lệnh khôi phục production.

Nếu mất EC2: chuẩn bị máy mới với PostgreSQL 17 và source infra, lấy `.env.backup`
từ kho bí mật, xác nhận đọc được R2, rồi chạy `restore-check --key ...` trước.
Chọn thời điểm snapshot phù hợp và image API tương ứng migration. Sau đó quản trị
viên mới giải mã archive vào thư mục riêng quyền hạn chế, xác minh manifest,
khôi phục cấu hình và database vào **volume mới**; tạo role `masterenglish_app`
và kiểm tra ownership/quyền bảng, sequence trước khi cho API kết nối.
Không dùng `--no-owner` rồi mặc định rằng API có quyền truy cập các bảng.
Kiểm tra health, đăng nhập, dữ liệu và file media trên môi trường mới trước khi
chuyển traffic. Giữ nguyên máy/volume cũ để đối chiếu; không tự xóa volume hay
ghi đè database production khi đang diễn tập.
