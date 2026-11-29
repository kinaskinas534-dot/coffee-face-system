# Hướng dẫn chạy Coffee Face nhiều chi nhánh qua ZeroTier

Máy chủ trung tâm chạy RabbitMQ, InsightFace và giữ database `coffee_shop.db`. Mỗi máy chi nhánh chạy giao diện camera, gửi ảnh tới máy chủ và dùng một `BRANCH_ID` riêng. Máy chủ lưu hồ sơ khách, vector khuôn mặt, đơn hàng và mã chi nhánh.

## 1. Kết nối các máy bằng ZeroTier

1. Cài ZeroTier trên máy chủ và các máy chi nhánh.
2. Cho tất cả máy tham gia cùng một Network ID; duyệt (Authorize) từng máy trong trang quản lý ZeroTier.
3. Trên máy chủ, mở CMD và chạy `ipconfig`. Ghi lại IPv4 của adapter ZeroTier. Máy chi nhánh có thể dùng mạng Internet/Wi-Fi khác nhau, nhưng phải truy cập được IP ZeroTier của máy chủ.

## 2. Cấu hình RabbitMQ

Tạo file `.env` từ `.env.example` ở thư mục gốc mỗi máy. Không gửi `.env` lên GitHub công khai.

Trên máy chủ, đặt:

```env
RABBITMQ_HOST=localhost
RABBITMQ_PORT=5672
RABBITMQ_USER=branch_client
RABBITMQ_PASSWORD=<mat-khau-rieng-cua-nhom>
```

Trên từng máy chi nhánh, dùng cùng username/password nhưng đặt host thành IP ZeroTier của máy chủ và mã chi nhánh riêng:

```env
RABBITMQ_HOST=<IP-ZeroTier-cua-may-chu>
RABBITMQ_PORT=5672
RABBITMQ_USER=branch_client
RABBITMQ_PASSWORD=<mat-khau-rieng-cua-nhom>
BRANCH_ID=CHI_NHANH_B
```

Ví dụ: máy A dùng `CHI_NHANH_A`, máy B dùng `CHI_NHANH_B`, máy C dùng `CHI_NHANH_C`. Mã chi nhánh không tự chuyển sang máy khác khi một máy tắt.

## 3. Mở kết nối RabbitMQ trên Windows máy chủ

Mở PowerShell bằng quyền Administrator. Thay subnet ví dụ bên dưới bằng subnet ZeroTier thật của nhóm:

```powershell
$ztSubnet = Read-Host "Nhập subnet ZeroTier, ví dụ 10.147.17.0/24"
New-NetFirewallRule -DisplayName "Coffee RabbitMQ ZeroTier" -Direction Inbound -Protocol TCP -LocalPort 5672 -RemoteAddress $ztSubnet -Action Allow -Profile Any
```

Chỉ cần tạo firewall rule một lần. Máy chi nhánh chỉ cần truy cập cổng TCP `5672`. RabbitMQ Management UI được bind vào localhost của server, nên không truy cập được từ Internet/ZeroTier.

## 4. Cài và chạy máy chủ

Mở CMD tại thư mục dự án. Nếu đây là lần đầu, tạo `.env` và điền các giá trị như mục 2:

```bat
cd /d D:\coffee-face-system
copy .env.example .env
```

Cài thư viện một lần, sau đó khởi động Docker/RabbitMQ và server:

```bat
python -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
docker compose up -d
docker compose ps
```

Nếu `dataset` đã có ảnh khách hoặc bạn vừa thêm/thay ảnh, enrollment trước khi mở server:

```bat
python server\enroll_customers.py
```

Sau đó khởi động server và giữ terminal này mở:

```bat
python server\main.py
```

Chỉ chạy một tiến trình `server\main.py` trên máy trung tâm. Server giữ kết quả nhận diện tạm trong bộ nhớ; nếu chạy nhiều tiến trình, request đặt đơn có thể được chuyển tới tiến trình khác và không tìm thấy phiên nhận diện. Server trung tâm phải hoạt động thì các chi nhánh mới nhận diện và lưu đơn được.

Để xem trạng thái RabbitMQ trên chính máy server, mở trình duyệt tới `http://localhost:15672` và đăng nhập bằng `RABBITMQ_USER`/`RABBITMQ_PASSWORD` trong `.env`. Dashboard cho xem queues, connections và tốc độ message. Sau khi sửa cổng trong Compose, chạy lại `docker compose up -d` để cập nhật container; volume dữ liệu RabbitMQ vẫn được giữ.

Server dùng InsightFace `buffalo_l`; lần đầu có thể cần thời gian tải model. Ảnh trong dataset được chuyển thành vector và gắn vào hồ sơ theo tên thư mục; ảnh gốc không được lưu trong database.

## 5. Cài và chạy từng máy chi nhánh

Chia sẻ mã nguồn dự án cho các thành viên, nhưng không chia sẻ `.env`, `.venv` hoặc `coffee_shop.db`. Trên từng máy, mở CMD tại thư mục dự án:

```bat
cd /d D:\coffee-face-system
python -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
```

Tạo `.env` riêng theo mục 2, đặt IP ZeroTier của máy chủ và `BRANCH_ID` duy nhất. Sau đó chạy giao diện:

```bat
python client\branch_ui.py
```

## 6. Quy trình nhận diện và tạo đơn

1. Chọn món, số lượng và ghi chú trong giỏ hàng. Các món này chỉ là bản nháp cho tới khi khách được kiểm tra.
2. Để dùng webcam, bấm **Nhận diện webcam**. Để dùng ảnh tĩnh, bấm **Chọn ảnh** rồi **Kiểm tra ảnh tải lên**. Hai chế độ gửi ảnh riêng biệt.
3. Lượt đầu chỉ kiểm tra ảnh với hồ sơ trong database; server chưa tạo hồ sơ và chưa lưu đơn.
4. Sau khi nhận diện, chọn món và ghi chú (có thể chọn trước khi nhận diện). Nếu là khách quen, kiểm tra tên/ID rồi bấm **Xác nhận khách quen & Lưu đơn**.
5. Nếu là khách mới hoặc hệ thống chưa chắc, nhập tên rồi bấm **Tạo hồ sơ khách mới & Lưu đơn**. Server dùng kết quả nhận diện đầu tiên để tạo hồ sơ và lưu món; không cần quét webcam hoặc chạy nhận diện lần hai.
6. Nếu không phát hiện được khuôn mặt, chưa có hồ sơ hay đơn hàng nào được tạo. Chụp lại hoặc chọn ảnh khác.

Ảnh tải lên chỉ gửi những ảnh đã chọn, tối đa 8 ảnh mỗi lượt. Webcam gửi một burst tối đa 5 khung hình. Sau lượt nhận diện, server giữ vector khuôn mặt cùng kết quả tạm thời trong 5 phút; token chỉ dùng được cho đúng chi nhánh và một lần lưu đơn. Nếu server khởi động lại hoặc phiên hết hạn, cần nhận diện lại. Ảnh gốc không được ghi thành file.

## 7. Cách hệ thống so khớp và lưu dữ liệu

- Server tạo vector bằng InsightFace `buffalo_l` và so sánh với các vector cùng model trong database trung tâm.
- Tự nhận khách quen khi điểm cosine đạt ít nhất `0.50` và cao hơn ứng viên đứng thứ hai tối thiểu `0.08`. Điểm từ `0.35` trở lên nhưng không đủ điều kiện sẽ được báo là ứng viên chưa xác nhận. Dưới `0.35` hoặc không có hồ sơ phù hợp thì yêu cầu nhân viên nhập tên khách mới.
- Các ngưỡng trên là cấu hình ban đầu, không bảo đảm chính xác cho mọi góc chụp/ánh sáng. Cần enrollment nhiều ảnh rõ mặt cho mỗi khách và hiệu chỉnh bằng ảnh thử đã biết danh tính.
- Request **nhận diện** chỉ tra cứu và ghi nhận lượt quét; không tạo hồ sơ, không lưu đơn. Request **đặt đơn** gửi riêng sau khi nhân viên xác nhận khách quen hoặc nhập tên khách mới, kèm token của kết quả nhận diện đầu tiên; không gửi ảnh và không chạy AI lần nữa. Token gắn với chi nhánh, chỉ dùng một lần và hết hạn sau 5 phút. Nếu không phát hiện khuôn mặt, không có token để đặt đơn.
- Kết quả giao diện hiển thị món vừa gọi và một món yêu thích đứng đầu. Database vẫn giữ đầy đủ lịch sử đơn và số lượng để tính món yêu thích.
- Hồ sơ mới có tên do nhân viên nhập. Ảnh không khớp hoặc nằm trong vùng chưa chắc sẽ không tự tạo hồ sơ ở lượt kiểm tra đầu tiên.
- Server không tự gộp hồ sơ khi khởi động. Nếu database có hồ sơ trùng cũ, cần kiểm tra thủ công trước khi gộp để tránh chuyển nhầm lịch sử đơn.

## 8. Kiểm tra kết nối và xử lý lỗi

Trên máy chi nhánh, kiểm tra cổng RabbitMQ của server bằng PowerShell:

```powershell
Test-NetConnection <IP-ZeroTier-may-chu> -Port 5672
```

`TcpTestSucceeded : True` nghĩa là máy chi nhánh kết nối được tới cổng RabbitMQ.

Nếu gặp `ACCESS_REFUSED`, kiểm tra username/password ở `.env` của máy client có trùng tài khoản RabbitMQ trên server không. RabbitMQ chỉ áp dụng `RABBITMQ_DEFAULT_USER/PASS` khi khởi tạo volume lần đầu; đổi `.env` sau đó không tự đổi mật khẩu đã lưu trong volume. Trên server có thể kiểm tra và cập nhật user:

```bat
docker compose exec rabbitmq rabbitmqctl list_users
docker compose exec rabbitmq rabbitmqctl change_password branch_client "MAT_KHAU_MOI"
docker compose exec rabbitmq rabbitmqctl set_permissions -p / branch_client ".*" ".*" ".*"
```

Nếu `list_users` chưa có `branch_client`, dùng lệnh `add_user` thay cho `change_password`:

```bat
docker compose exec rabbitmq rabbitmqctl add_user branch_client "MAT_KHAU_MOI"
```

Sau khi đổi mật khẩu, cập nhật cùng giá trị trong `.env` của server và tất cả client, rồi khởi động lại các tiến trình Python.

Nếu server đặt trên cùng máy với chi nhánh A và máy đó tắt, RabbitMQ, AI và database trung tâm cũng dừng; các chi nhánh khác không tự thay thế server. Muốn chạy liên tục, giữ máy chủ bật hoặc dùng một máy riêng làm server.
