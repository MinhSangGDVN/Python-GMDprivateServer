# FRONTEND ENGINEERING & UI SYSTEM SPEC (ANTI-AI-SLOP)

## 1. Triết lý Thiết kế (Design Tenets)
- **High Information Density & Clarity:** Ưu tiên dữ liệu, nội dung và thao tác thực tế thay vì các khối trang trí rỗng tuếng.
- **Intentional Restraint:** Thiết kế đẹp đến từ typography chuẩn mực, hierarchy sắc nét, spacing có nhịp điệu và micro-interaction tinh tế — không dựa dẫm vào hiệu ứng bắt mắt giả tạo.
- **Craft over Templates:** Giao diện mang tính editorial/crafted (tương tự Linear, Vercel, Raycast, Stripe Dashboard), không dùng khuôn mẫu landing page 2021 lặp lại.

---

## 2. Danh sách CẤM TUYỆT ĐỐI (Blacklist / Anti-Slop)

1. **KHÔNG Card-in-Card:**
   - Cấm bọc thẻ (card/panel) bên trong một thẻ khác có viền hoặc shadow tương tự.
      - Thay thế bằng: Flat list, border-divider dạng hairline (`border-b border-subtle`), hoặc cấu trúc table/grid trực tiếp.
      2. **KHÔNG Gradient Lạm Dụng:**
         - Cấm gradient nền tím-xanh (`from-indigo-500 to-purple-600`), text gradient bừa bãi, gradient border phát sáng.
            - Chỉ cho phép solid colors, tinted backgrounds siêu nhẹ (1–3% opacity), hoặc mesh gradient mờ có chủ đích riêng cho key hero visual (nếu thật sự cần thiết).
            3. **KHÔNG "Icon Trong Hình Tròn Pastel Mờ":**
               - Cấm cụm icon đặt giữa hình tròn nền `bg-blue-500/10 text-blue-500` đặt cạnh tiêu đề feature.
                  - Thay thế: Đặt icon cùng màu text chính/phụ, dùng typography sizing để tạo hierarchy, hoặc dùng trực tiếp label/badge.
                  4. **KHÔNG Glow / Blurred Blobs:**
                     - Cấm đặt các đốm sáng blur (`backdrop-blur` kết hợp `bg-purple-500/20 blur-3xl`) trôi nổi vô nghĩa phía sau component.
                     5. **KHÔNG Bo Góc Quá Đà (Over-rounded Corners):**
                        - Tránh áp `rounded-3xl` hoặc `rounded-2xl` cho các container/bảng chứa dữ liệu công việc.
                           - Quy chuẩn: `rounded-md` (6px) đến `rounded-lg` (8px) cho controls/cards; `rounded-full` chỉ dành cho tag/pill/avatar.
                           6. **KHÔNG Drop Shadow Bừa Bãi:**
                              - Cấm dùng shadow lớn dạng mờ tối đục ngầu (`shadow-2xl`, `shadow-indigo-500/50`).
                                 - Quy chuẩn: Dùng border hairline 1px kết hợp subtle ring/ambient shadow nhẹ (`box-shadow: 0 1px 2px 0 rgb(0 0 0 / 0.05)`).

                                 ---

                                 ## 3. Hệ Thống Design Tokens & Quy Chuẩn UI

                                 ### A. Typography
                                 - **Font Stack:** Ưu tiên font neutral sans kỹ thuật số (Inter, Geist Sans, SF Pro) hoặc Mono (Geist Mono, JetBrains Mono) cho số liệu/code.
                                 - **Hierarchy:**
                                   - Tiêu đề: Đậm vừa phải (`font-medium` hoặc `font-semibold`), tracking chặt (`tracking-tight`). Tránh dùng `font-black` cồng kềnh.
                                     - Body: `text-sm` (14px) hoặc `text-base` (16px), line-height thoáng (`leading-relaxed` hoặc `leading-6`).
                                       - Metadata / Secondary: `text-xs` (12px), màu trung tính, tabular figures (`font-mono` hoặc `tabular-nums`) cho giá trị định lượng/tiền tệ/ngày tháng.

                                       ### B. Spacing & Layout
                                       - **Hệ thống 4px/8px:** Spacing tuân thủ nghiêm ngặt bội số 4px.
                                       - **Density:** 
                                         - Giao diện Dashboard/Tools: Tăng mật độ thông tin (padding `p-3` hoặc `p-4` thay vì padding thừa thãi `p-8` cho card dữ liệu nhỏ).
                                           - Tách bạch khối bằng đường viền mảnh (1px border với màu alpha tinh chỉnh, ví dụ `border-neutral-200 dark:border-neutral-800`), không lạm dụng background đổi màu liên tục.

                                           ### C. Color Palette
                                           - **Monochrome-first:** 90% giao diện được dựng từ thang xám trung tính (Neutral, Zinc, hoặc Slate).
                                           - **Single Accent Color:** Chỉ chọn duy nhất 1 accent color cho Primary Actions và Active States (ví dụ: Royal Blue `#2563EB` hoặc Clean Emerald `#059669`).
                                           - **Semantic Colors:** Warning/Danger/Success chỉ dùng khi hiển thị trạng thái thực (Validation, Alert, Badge trạng thái), không dùng để tô màu trang trí layout.

                                           ---

                                           ## 4. Quy Chuẩn Code Frontend (React / Tailwind / CSS)

                                           ### A. Cấu Trúc Component
                                           - **Component Tối Giản Trách Nhiệm:** Tách biệt layout container và content component.
                                           - **Hạn chế Wrapping Divs Vô Nghĩa:** Sử dụng CSS Grid hoặc Flex gap trực tiếp thay vì bọc thẻ `div` lồng nhau chỉ để căn lề.
                                           - **Accessible & Semantic HTML:**
                                             - Luôn dùng đúng thẻ semantic (`<main>`, `<nav>`, `<aside>`, `<header>`, `<table>`, `<button>`).
                                               - Tuyệt đối không dùng `<div onClick=...>` thay cho `<button>` hoặc `<a>`.

                                               ### B. Tailwind CSS Clean Code Rules
                                               - **No Arbitrary Clutter:** Tránh spam class tùy biến vô tội vạ (`p-[13px]`, `w-[342px]`). Tuân thủ design token có sẵn.
                                               - **CVA / Slot Pattern:** Quản lý variant giao diện qua `class-variance-authority` (cva) hoặc `tailwind-merge` + `clsx`.
                                               - **States rõ ràng:** Mọi tương tác phải có đủ 4 trạng thái: `hover`, `active`, `focus-visible` (focus ring chuẩn), `disabled` (giảm opacity và `pointer-events-none`).

                                               ---

                                               ## 5. Mẫu So Sánh Trực Tiếp (Anti-Pattern vs Pro-Pattern)

                                               ### Thống Kê / Metric Display
                                               ❌ **AI Slop Code:**
                                               ```tsx
                                               // XẤU: Gradient nền, icon đặt trong vòng tròn màu pastel, card-in-card
                                               <div className="bg-gradient-to-br from-indigo-500/10 to-purple-500/10 p-6 rounded-3xl shadow-xl border border-indigo-500/20">
                                                 <div className="flex items-center gap-4">
                                                     <div className="w-12 h-12 rounded-full bg-indigo-500/20 flex items-center justify-center text-indigo-400">
                                                           <TrendingUpIcon className="w-6 h-6"/>
                                                               </div>
                                                                   <div>
                                                                         <p className="text-gray-400 text-sm">Monthly Revenue</p>
                                                                               <h3 className="text-3xl font-extrabold text-transparent bg-clip-text bg-gradient-to-r from-blue-400 to-indigo-500">
                                                                                       $124,500
                                                                                             </h3>
                                                                                                 </div>
                                                                                                   </div>
                                                                                                   </div>

                                                                                                   ✅ Pro Clean Code:
                                                                                                   // ĐẸP: Hairline border, neutral tone, tabular typography, hierarchy chuẩn xác
                                                                                                   <div className="rounded-lg border border-neutral-200 bg-white p-4 dark:border-neutral-800 dark:bg-neutral-900">
                                                                                                     <div className="flex items-center justify-between text-neutral-500 dark:text-neutral-400">
                                                                                                         <span className="text-xs font-medium uppercase tracking-wider">Revenue (MTD)</span>
                                                                                                             <TrendingUpIcon className="h-4 w-4"/>
                                                                                                               </div>
                                                                                                                 <div className="mt-3 flex items-baseline gap-2">
                                                                                                                     <span className="font-mono text-2xl font-semibold tracking-tight text-neutral-950 dark:text-neutral-50">
                                                                                                                           $124,500.00
                                                                                                                               </span>
                                                                                                                                   <span className="font-mono text-xs font-medium text-emerald-600 dark:text-emerald-400">
                                                                                                                                         +12.4%
                                                                                                                                             </span>
                                                                                                                                               </div>
                                                                                                                                               </div>

                                                                                                                                               Danh Sách Dữ Liệu (Lists / Feeds)
                                                                                                                                               ❌ AI Slop: Lồng mỗi dòng dữ liệu vào một card con có rounded-xl shadow-md border nằm trong card to mẹ.
                                                                                                                                               ✅ Pro Standard: Dùng border-b 1px (divide-y divide-neutral-100 dark:divide-neutral-800) flat list, hover chuyển màu nền cực nhẹ (hover:bg-neutral-50 dark:hover:bg-neutral-800/50).
                                                                                                                                               6. Checklist Kiểm Duyệt Code Trước Khi Commit
                                                                                                                                                * [ ] Không có gradient nền hoặc text gradient tím/xanh dạng AI template.
                                                                                                                                                 * [ ] Không có cấu trúc card bọc trong card.
                                                                                                                                                  * [ ] Không có icon nằm trong hình tròn màu pastel mờ trừ avatar người dùng.
                                                                                                                                                   * [ ] Số liệu định lượng/thời gian đã bật tabular-nums hoặc font mono.
                                                                                                                                                    * [ ] Khoảng cách lề và padding dùng theo nhịp 4px/8px, không ngẫu hứng.
                                                                                                                                                     * [ ] Viền và shadow sắc cạnh, tinh giản, không tạo cảm giác đục hay mờ nhòe.