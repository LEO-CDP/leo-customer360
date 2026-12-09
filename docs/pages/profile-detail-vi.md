---
title: Trang Chi tiết Hồ sơ Khách hàng 360 (Customer Profile Detail)
route: "/profiles/:id"
lang: "vi"
---

# Trang Chi tiết Hồ sơ Khách hàng 360 (Customer Profile Detail)

> **English:** [`profile-detail.md`](profile-detail.md)

Thông tin 360° của một khách hàng hợp nhất (`cdp_master_profiles`): định danh, timeline, chân dung AI (`cdp_customer_personas`), nhãn phân khúc & IAB tags, hồ sơ thô nối (`cdp_profile_links`), thuộc tính theo lĩnh vực (`cdp_domain_profiles`) và điểm giá trị/rủi ro. Mở từ tab **Profiles** bằng cách nhấp một dòng.

## Thao tác trên trang
- **Edit profile**: Mở **Edit Personal Information** (họ tên, email, SĐT, ngày sinh, giới tính, lĩnh vực, nguồn thu thập, hạng khách hàng, KYC, mối quan hệ chính, trạng thái `Active`/`Inactive`/`Deleted`, công ty, địa chỉ, giai đoạn vòng đời, cờ đồng ý tiếp thị). Lưu sẽ chạy job Dagster tính lại persona.
- **Đồng ý đã ghi nhận**: Biểu mẫu hỗ trợ cờ email, SMS, push, Zalo, WhatsApp, voice, Meta Ads, Google Ads và TikTok qua API PATCH hồ sơ. Chỉ bật cờ khi có bằng chứng đồng ý. Đồng ý Meta/Google/TikTok riêng theo nhà cung cấp, không suy từ đồng ý email.
- **Add Attribute**: trong thẻ **Domain Attributes** (`PUT /api/v1/master-profiles/{id}/domain-attributes`); khóa JSONB mới tự đăng ký vào `cdp_profile_attributes` để tạo phân khúc.
- **Khoảng thời gian Timeline**: chọn `24 hours`, `7 days`, `30 days` hoặc `Custom`, nhấn **Apply** hoặc **Reset**.
- **Liên kết định danh**: nhấn **View details** trong **Identity Graph Links** xem hồ sơ thô, lý do/điểm khớp (`match_method`, `match_score`).
- **Nội dung đề xuất**: chọn `All`, `News`, `Videos`, `Products` hoặc `Articles` trong **Personalized Items**.

## Bố cục 3 cột
**Cột trái**
- **Identity card**: `master_profile_id`, nguồn thu thập, thời điểm đầu/cuối, lĩnh vực, hạng, nút **Edit profile**.
- **Customer Persona**: chân dung AI hiện tại, điểm khớp tổng (thang 100), 6 điểm thành phần (`Behavior`, `Engagement`, `Financial`, `Loyalty`, `Relationship`, `Risk Factor`), độ tin cậy, **Next Best Action**, **Recent Transitions**.
- **Kênh kích hoạt & chi tiết**: `Identity Details`, `Communication Preferences` (các cờ `email_opt_in`, `sms_opt_in`, `push_opt_in`, `zalo_opt_in`, `whatsapp_opt_in`, `voice_opt_in`, `meta_ads_opt_in`, `google_ads_opt_in`, `tiktok_ads_opt_in` và kết quả sẵn sàng `eligibility_policy`), `Working Details`, `Address Details`, `Other Attributes` và `Identity Matching Data & Evidence` (`external_ids`, `device_ids`, `advertising_ids`, `cookie_ids`).

**Cột giữa**
- **Profile Overview & Data source analytics**: hạng, trạng thái, vòng đời, KYC, thống kê sự kiện theo nguồn.
- **Attributes & Segments**: `segmentation_tags`, `audience_tags` (IAB) và chủ đề quan tâm.
- **Engagement Summary & Cross-Channel Activity**: điểm tương tác, đăng nhập, giao dịch, tổng chi tiêu, hoạt động đa kênh.
- **Domain Attributes, Identity Graph Links & Timeline**: thuộc tính lĩnh vực, hồ sơ thô gộp, timeline đọc từ S3 (`GET /api/v1/master-profiles/{id}/timeline`).

**Cột phải**
- **Scoring & Value**: lead score, Churn risk, CLV dự đoán và lịch sử, độ hoàn thiện hồ sơ, độ tin cậy định danh.
- **Personalized Items**: bài viết, video, sản phẩm đề xuất.

## Câu hỏi thường gặp
- **Sửa giai đoạn vòng đời hoặc hạng khách hàng ở đâu?** Nhấn **Edit profile** ở thẻ định danh trái.
- **Đồng ý tracking trình duyệt có cấp quyền tiếp thị không?** Không. `leoTrackingConsent` chỉ kiểm soát tracking; cờ đồng ý tiếp thị theo kênh/nhà cung cấp riêng. Thiếu literal-true hoặc sai kiểu không là đồng ý.
- **Eligibility nghĩa là gì?** Kiểm tra vận hành theo đồng ý đã ghi nhận và suppression hiện hành, không phải kết luận tuân thủ pháp luật. Bộ gửi kiểm tra lại lúc gửi.
- **Có thể sửa `eligibility_policy` không?** Không. Kết quả dẫn xuất, chỉ đọc. Cập nhật consent xóa snapshot này; chạy lại eligibility workflow của segment.
- **Tại sao hiển thị "No persona computed yet"?** `PersonaResolutionEngine` tính chân dung bất đồng bộ; nghĩa là job chưa chạy cho hồ sơ này.
- **Xem lịch sử và điểm CLV/rủi ro ở đâu?** Thẻ **Timeline** (cột giữa) và **Scoring & Value** (cột phải).
