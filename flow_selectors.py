"""
Tập trung TẤT CẢ selector / nhãn nút của giao diện web Google Flow vào một chỗ.

>>> KHI GOOGLE ĐỔI GIAO DIỆN VÀ APP HỎNG, HÃY VÁ Ở FILE NÀY. <<<

Cách hoạt động: mỗi thao tác có MỘT DANH SÁCH selector dự phòng. flow_engine sẽ
thử lần lượt từ trên xuống, cái nào thấy phần tử trước thì dùng. Vì vậy khi Google
đổi UI, bạn chỉ cần thêm selector mới vào ĐẦU danh sách tương ứng, không phải sửa
logic ở flow_engine.py.

Cú pháp selector là của Playwright:
- CSS thường:            "textarea#PromptInput"
- Theo vai trò + tên:    "role=button[name=/generate/i]"   (i = không phân biệt hoa thường)
- Theo chữ hiển thị:     "text=/Tạo|Generate/i"
Tham khảo: https://playwright.dev/python/docs/locators

>>> NHÃN PHỤ THUỘC NGÔN NGỮ: LUÔN GHI THÀNH TUPLE NHIỀU BIẾN THỂ. <<<

Giao diện Flow đổi theo NGÔN NGỮ CỦA TÀI KHOẢN GOOGLE, và app KHÔNG ép được:
đã đo ngày 15/08/2026, cả `?hl=en` lẫn đường dẫn `/fx/en/tools/flow` đều bị Google
đá về `/fx/vi/...` với `html lang="vi"`. Nên nhãn phải tự chịu được mọi ngôn ngữ.

Cách làm: mỗi nhãn là một TUPLE các biến thể, engine khớp "cái nào cũng được"
(`flow_engine._label_pat`). Thứ tự ưu tiên:

  1. **LIGATURE của Material Symbols** — accessible name của Flow có tiền tố icon
     ("image Hình ảnh", "crop_free Khung hình") và ligature KHÔNG BAO GIỜ được
     dịch. Đây là biến thể bền nhất, dùng được cho MỌI ngôn ngữ.
  2. chữ tiếng Việt (đã đo trên phiên thật).
  3. chữ tiếng Anh (lưới an toàn).

ĐÃ CÓ NGƯỜI HỎNG VÌ ĐÚNG LỖI NÀY: chia bản cho 4 người, 3 người để tài khoản
tiếng Việt thì chạy tốt, 1 người để tiếng Anh thì chết ngay ở bước đầu với
"Không tìm thấy tab Hình ảnh". ĐỪNG rút gọn các tuple dưới đây về một chuỗi
tiếng Việt.
"""

# URL công cụ Flow. Nếu Google đổi đường dẫn thì sửa ở đây.
# Google ĐÃ DỜI Flow sang tên miền riêng (đo 30/08/2026: labs.google/fx/tools/flow
# tự chuyển sang https://flow.google.com/). Vào thẳng tên miền mới cho đỡ một nhịp
# chuyển hướng, nhưng khi KIỂM TRA đăng nhập thì phải chấp nhận CẢ HAI — máy nào
# còn tab cũ hoặc Google đổi lại thì app vẫn nhận ra là đã đăng nhập.
FLOW_URL = "https://flow.google.com/"
FLOW_HOSTS = ("flow.google.com", "labs.google")
LOGIN_URL = "https://accounts.google.com/"
# Hết phiên thì Flow KHÔNG còn đá sang accounts.google.com mà về TRANG GIỚI THIỆU
# ngay trên tên miền của nó: flow.google.com/about (nút "Create with Google Flow"
# dẫn sang đăng nhập) — đo 17/12/2026. URL vẫn đúng tên miền nên phải loại theo
# ĐƯỜNG DẪN, không thì app báo "đã sẵn sàng" rồi chết ở bước "Dự án mới".
FLOW_LOGGED_OUT_PATHS = ("/about",)

# --- Nhận biết đã đăng nhập hay chưa ------------------------------------------
# Phần tử CHỈ xuất hiện khi ĐÃ đăng nhập vào Flow (ví dụ ô nhập prompt, avatar
# tài khoản). Nếu không thấy bất kỳ cái nào -> coi như chưa đăng nhập.
LOGGED_IN_MARKERS = [
    "textarea",
    "role=textbox",
    "img[alt*='@']",                       # avatar/email tài khoản Google
    "[aria-label*='Account']",
]

# Phần tử cho thấy đang ở màn hình đăng nhập Google (chưa login).
LOGIN_MARKERS = [
    "input[type='email']",
    "text=/Sign in|Đăng nhập/i",
    "role=button[name=/Sign in|Đăng nhập/i]",
]

# --- Điều hướng dự án ---------------------------------------------------------
# Nút tạo dự án mới (ở trang chủ / thư viện Flow).
NEW_PROJECT_BUTTON = [
    "role=button[name=/Dự án mới|New project/i]",
    "button:has-text('Dự án mới')",
    "button:has-text('New project')",
]

# Giao diện trang chủ MỚI (A/B, đo 18/12/2026 trên User2): không còn nút "Dự án
# mới" ngay trên trang chủ. Nút đó chỉ xuất hiện SAU khi mở tab "Dự án"/"Projects"
# (role=tab, chữ "grid_view Dự án"). Trang chủ cũ của User1 vẫn có nút trực tiếp.
PROJECTS_TAB = [
    "role=tab[name=/Dự án|Projects/i]",
    "[role='tab']:has-text('Dự án')",
    "[role='tab']:has-text('Projects')",
]

# Khi đã vào editor, URL chứa đoạn này.
PROJECT_URL_PATTERN = r"/project/"

# --- Tạo ẢNH (trong editor) ---------------------------------------------------
# Ô nhập prompt trong editor là DIV contenteditable (không phải textarea).
IMAGE_PROMPT_INPUT = [
    "[contenteditable='true']",
    "div[role='textbox']",
]

# Ô <input type=file accept=image/*> (ẩn trong DOM). set_input_files nhắm thẳng
# vào đây, kể cả khi bị ẩn. Nano Banana nhận nhiều ảnh tham chiếu cùng lúc.
# CẢNH BÁO (đo 30/08/2026): bản Flow mới KHÔNG CÒN input này trong DOM — nó mở
# thẳng hộp chọn file của hệ điều hành. Engine phải bắt `expect_file_chooser`;
# danh sách dưới chỉ còn là đường CŨ, giữ cho máy nào chưa lên bản mới.
IMAGE_UPLOAD_INPUT = [
    "input[type='file'][accept*='image']",
    "input[type='file']",
]

# --- Tải file lên ở bản Flow MỚI (không còn input[type=file]) ------------------
# Nút mở trình đơn thêm nội dung: aria-label là chữ, ligature 'add' nằm ở text.
MEDIA_MENU_BUTTON = [
    "button[aria-label*='thêm nội dung nghe nhìn' i]",
    "[role='button'][aria-label*='thêm nội dung nghe nhìn' i]",
    "button[aria-label*='add media' i]",
    "[role='button'][aria-label*='add media' i]",
    "button:has-text('add')",
]
# Mục 'Tải lên' trong trình đơn đó. Bấm nó là hệ điều hành mở hộp chọn file, nên
# LUÔN bọc trong `page.expect_file_chooser()`.
MEDIA_UPLOAD_ITEM = ("Tải lên", "Upload")

# Nút gửi/tạo ảnh: nút mũi tên "arrow_forward" cạnh thanh prompt.
IMAGE_GENERATE_BUTTON = [
    "button:has-text('arrow_forward')",
    "role=button[name=/^Tạo$|Generate|Create/i]",
]

# Kết quả là các <img> mới xuất hiện trong lưới nội dung (không tính ảnh đã upload).
# Engine phân biệt bằng cách so danh sách src trước/sau khi bấm Tạo.
IMAGE_RESULT = [
    "img",
]

# --- Panel cài đặt tạo ảnh (tỉ lệ khung / model / số ảnh) ---------------------
# Mở panel bằng nút icon "tune" ở thanh prompt (KHÔNG phải gear "settings_2" góc phải).
SETTINGS_OPEN_BUTTON = ["button:has-text('tune')"]
# Nút lưu cài đặt. Không có icon riêng nên phải liệt kê theo ngôn ngữ.
SETTINGS_SAVE_BUTTON = ["button:has-text('Lưu')", "button:has-text('Save')"]
# Nút chọn model ẢNH (có emoji chuối). Model VIDEO là 'Omni Flash' -> không nhắm.
IMAGE_MODEL_BUTTON = ["button:has-text('Nano Banana')"]

# Tỉ lệ khung -> ligature icon trong tab (button[role='tab']). Phần ẢNH nằm TRƯỚC
# phần VIDEO trong DOM nên dùng .first để lấy đúng tab của ảnh.
ASPECT_ICON = {
    "16:9": "crop_16_9",
    "4:3": "crop_landscape",
    "1:1": "crop_square",
    "3:4": "crop_portrait",
    "9:16": "crop_9_16",
}
# Các model ảnh khả dụng (khớp menuitem, có tiền tố emoji 🍌).
# ĐO 09/11/2026: "Nano Banana 2" KHÔNG CÒN, Flow thay bằng "Nano Banana 2.1".
# ĐO 12/12/2026 (probe_models.py): menu còn 2 Lite / 2.1 / 3 — "Nano Banana Pro"
# đã bị gỡ, "Nano Banana 3" mới thêm (CHƯA tạo thử bằng credit).
# Model ĐẦU danh sách là mặc định của app (Nano Banana 3 — người dùng chọn 12/12/2026).
IMAGE_MODELS = ["Nano Banana 3", "Nano Banana 2.1", "Nano Banana 2 Lite"]

# Nút dropdown chọn model NẰM TRONG popover. UI mới (30/08/2026) gắn aria-label
# "Chọn nhóm mô hình", mà aria-label đè lên chữ nên cách cũ (khớp tên chứa
# 'Nano Banana ... arrow_drop_down') không còn trúng. Phải phân biệt với CHIP dưới
# thanh compose: chip KHÔNG có 'arrow_drop_down' trong chữ.
# ĐÃ ĐO 10/09/2026 (tài khoản tiếng Anh): aria-label là "Select model family".
# Biến thể 'model group' cũ chỉ là phỏng đoán và KHÔNG khớp — giữ lại làm lưới.
MODEL_DROPDOWN = [
    "button[aria-label*='Chọn nhóm mô hình' i]",
    "[role='button'][aria-label*='Chọn nhóm mô hình' i]",
    "button[aria-label*='model family' i]",
    "[role='button'][aria-label*='model family' i]",
    "button[aria-label*='model group' i]",
    "button:has-text('arrow_drop_down')",
]

# --- Tạo VIDEO (chế độ KHUNG HÌNH = image-to-video, đã kiểm chứng) -------------
# Luồng thật rất khác tạo ảnh — xem generate_video() trong flow_engine.py.
#
# (0) Sau khi vào editor: đóng panel Tác nhân RỒI phải TẮT chế độ Tác nhân. Chế độ
#     Tác nhân đang bật khi trên thanh compose còn nút "Hướng dẫn cho tác nhân";
#     bấm viên (pill) "Tác nhân" để tắt thì mới hiện chip cài đặt + ô Bắt đầu/Kết thúc.
# ĐO ĐƯỢC: viên "Tác nhân" KHÔNG có icon trong accessible name (khác các tab bên
# dưới), nên ở đây chỉ còn cách liệt kê chữ theo ngôn ngữ. Bản tiếng Anh là PHỎNG
# ĐOÁN, chưa đo trên tài khoản tiếng Anh — thêm biến thể mới vào tuple khi có dịp.
AGENT_ON_MARKER = ("Hướng dẫn cho tác nhân",     # ĐÃ ĐO (tài khoản tiếng Việt)
                   # Dưới đây là LƯỚI AN TOÀN, chưa đo trên tài khoản tiếng Anh.
                   "Agent instructions", "Instructions for agent",
                   "Instruct agent", "Instructions for the agent")
AGENT_PILL_NAME = ("Tác nhân",                   # ĐÃ ĐO — viên bật/tắt chế độ Tác nhân
                   "Agent", "Agent mode")        # lưới an toàn, chưa đo

# (1) Chip cài đặt generation trên thanh compose (bấm để mở popover chọn media).
#     Ở chế độ ảnh chip là "🍌 Nano Banana 2 crop_16_9 x2"; chế độ video là
#     "Video · 6s crop_9_16 x1". Nhận diện qua icon crop_ hoặc tên model.
GEN_CHIP_NAME = r"crop_\d|Nano Banana.*x\d|Omni Flash.*x\d|Veo.*x\d|Video\s*·"
# BẢN MỚI (đo 30/08/2026): Flow gắn `aria-label="Điều kiện kích hoạt cài đặt"` cho
# chip. `aria-label` ĐÈ LÊN chữ hiển thị khi trình duyệt tính "tên" của nút, nên
# `get_by_role(name=GEN_CHIP_NAME)` không còn khớp. Phải tìm thêm theo CHỮ trong
# nút (`:has-text`) — chữ vẫn là "🍌 Nano Banana Pro crop_9_16 x2".
GEN_CHIP_TEXT = [
    "button[aria-label*='Điều kiện kích hoạt cài đặt' i]",
    "[role='button'][aria-label*='Điều kiện kích hoạt cài đặt' i]",
    # ĐÃ ĐO 10/09/2026 (tiếng Anh): aria-label là "Settings trigger".
    "button[aria-label*='Settings trigger' i]",
    "[role='button'][aria-label*='Settings trigger' i]",
    "button[aria-label*='generation settings' i]",
    "button:has-text('Nano Banana')",
    "button:has-text('Omni')",
    "button:has-text('Veo')",
    # Chế độ video chip KHÔNG có tên model: "Video · 720p · 8 giây crop_16_9 x2".
    "button:has-text('Video ·')",
]

# (2) Các lựa chọn trong popover.
#
# >>> LIGATURE KHÔNG CỨU ĐƯỢC Ở ĐÂY — ĐỪNG TIN VÀO NÓ. <<<
# innerText của các nút này đúng là "image Image" / "videocam Video", NHƯNG span
# icon mang `aria-hidden`, nên TÊN ACCESSIBLE (thứ `get_by_role(name=…)` khớp)
# chỉ còn phần CHỮ. Đo bằng aria snapshot 10/09/2026 trên tài khoản tiếng Anh:
#   radio "Image" | radio "Video" | radio "Frames" | radio "Ingredients"
#   radio "16:9" "4:3" "1:1" "3:4" "9:16" | radio "360p" "720p"
#   radio "4s" "6s" "8s" "10s" | radio "x1"…"x4"
# Vì vậy nhãn CHỮ theo từng ngôn ngữ mới là thứ engine sống nhờ. Ca thật
# 10/09/2026: tuple ghi "image"/"Images" mà giao diện tên "Image" -> khớp phân
# biệt hoa thường trượt sạch, User2 chết ngay bước đầu ở CẢ tạo ảnh lẫn tạo video.
# Nay `flow_engine._label_re()` khớp KHÔNG phân biệt hoa thường; vẫn nên ghi
# đúng chữ thật để thông báo lỗi đọc được.
POPOVER_VIDEO_TAB = ("Video", "videocam")
POPOVER_IMAGE_TAB = ("Hình ảnh", "Image", "Images")       # ĐÃ ĐO cả VI lẫn EN
# image-to-video: có ô Bắt đầu/Kết thúc
POPOVER_FRAMES_TAB = ("Khung hình", "Frames")             # ĐÃ ĐO cả VI lẫn EN
# (không dùng ở luồng này)
POPOVER_INGREDIENTS_TAB = ("Thành phần", "Ingredients")   # ĐÃ ĐO cả VI lẫn EN

# (3) Model video: nút dropdown (tên hiện tại của model) rồi chọn menuitem.
#     menuitem có tiền tố "volume_up " nên khớp theo chữ, ANCHOR cuối để
#     "Veo 3.1 - Lite" không dính "... - Quality".
VIDEO_MODEL_DROPDOWN_NAME = r"Omni.*Flash|Veo 3\.1"
# Google ĐỔI TÊN model (đo 30/08/2026): "Omni Flash" -> "Omni 1.1 Flash".
# ĐO 09/11/2026: thêm "Omni 1.2 Flash"; Omni 1.1 Flash / Veo 3.1 - Fast / Veo 3.1 -
# Quality hiện dòng phụ "Sẽ ngừng hoạt động vào ngày 5 thg 12" NGAY TRONG menuitem,
# nên tên accessible không còn kết thúc bằng tên model (xem `_pick_model`).
# ĐO 12/12/2026 (probe_models.py): ba model đó ĐÃ BỊ GỠ, menu chỉ còn hai model.
VIDEO_MODELS = ["Omni 1.2 Flash", "Veo 3.1 - Lite"]
# Model cho chọn thời lượng (các model Veo dùng thời lượng cố định):
#   - Omni 1.2 Flash: THANH KÉO 3–15 giây (đo 09/11/2026), xem `VIDEO_DURATION_RANGE`.
#   (Omni 1.1 Flash có hàng tab 4/6/8/10s — model đã bị gỡ 12/2026; code tab giữ lại
#    phòng Flow đưa model có hàng tab trở lại.)
VIDEO_MODELS_WITH_DURATION = ("Omni 1.2 Flash",)
# ĐO 09/11/2026: thanh kéo là <input type=range aria-label="Độ dài"> min=0 max=12
# step=1; value = số giây - 3 (value 7 <-> nhãn "10 giây"). Khoảng giây theo model:
VIDEO_DURATION_RANGE = {"Omni 1.2 Flash": (3, 15)}
VIDEO_DURATION_SLIDER = ("Độ dài", "Duration")      # aria-label; bản EN là phỏng đoán

# (4) Tỉ lệ khung video: CHỈ có 9:16 và 16:9 (khác tạo ảnh có 5 tỉ lệ). role=tab.
VIDEO_ASPECTS = ["9:16", "16:9"]
# (5) Thời lượng: role=tab '4s'/'6s'/'8s'/'10s'. LƯU Ý chỉ hiện với model
#     'Omni Flash'; các model Veo dùng thời lượng cố định (không có hàng này).
VIDEO_DURATIONS = ["4s", "6s", "8s", "10s"]

# (6) Ô khung hình trên thanh compose: bấm vào chữ để mở picker chọn/ tải ảnh.
#     Đây là CHỮ HIỂN THỊ (không phải accessible name có icon) nên chỉ liệt kê
#     được theo ngôn ngữ; bản tiếng Anh là phỏng đoán, chưa đo.
#     Biến thể đầu tiên là bản ĐÃ ĐO; phần còn lại là lưới an toàn cho tài khoản
#     tiếng Anh (chưa đo — bổ sung khi có dịp chạy trên tài khoản như vậy).
# ĐÃ ĐO 10/09/2026 (tiếng Anh): hai ô là BUTTON có accessible name "Start" /
# "End" và KHÔNG có chữ hiển thị — nên `get_by_text` trượt, phải dò thêm theo
# vai trò nút (xem `_set_frame`). Bản tiếng Việt thì ngược lại: là chữ hiển thị.
FRAME_START_SLOT = ("Bắt đầu", "Start", "First frame", "Start frame", "Frame 1")
FRAME_END_SLOT = ("Kết thúc", "End", "Last frame", "End frame", "Final frame")
# Trong picker: input file ẩn dùng chung IMAGE_UPLOAD_INPUT. Sau khi upload, bấm
# vào DÒNG ảnh (theo tên file) là tự gán vào slot; nút này chỉ là fallback.
FRAME_ADD_BUTTON = ("Thêm vào câu lệnh", "Add to prompt")

# (7) Nút tạo video: cùng nút mũi tên arrow_forward như tạo ảnh.
VIDEO_GENERATE_BUTTON = IMAGE_GENERATE_BUTTON

# (8) Ô nhập prompt mô tả chuyển động: dùng chung ô contenteditable.
VIDEO_PROMPT_INPUT = IMAGE_PROMPT_INPUT

# Menu ⋮ của ô ảnh -> mục mở flyout chất lượng (1K/2K/4K) rồi mới tải về.
# Các mục chất lượng là "1K"/"2K"/"4K" nên không dính ngôn ngữ; riêng mục này thì
# có. Ligature 'download' đặt đầu tuple theo đúng quy ước, nhưng CHƯA ĐO được
# (dự án thử nghiệm không có ảnh sẵn) — giữ cả hai chữ làm lưới an toàn.
IMAGE_DOWNLOAD_MENUITEM = ("download", "Tải xuống", "Download")

# (9) Kết quả: thẻ <video>. src là URL redirect
#     (…/media.getMediaUrlRedirect?name=…) tải được thẳng bằng page.request.get
#     (dùng cookie phiên) -> trả về video/mp4. Không cần menu ⋮.
VIDEO_RESULT = ["video"]

# --- Kết quả VIDEO ở bản Flow MỚI (đo 30/08/2026) -----------------------------
# KHÔNG còn thẻ <video> nào trong trang dự án. Video xong hiện thành một Ô (div)
# chứa ligature 'play_circle', thumbnail vẽ bằng nền chứ không phải <img>. Vì vậy
# `_current_video_srcs()` luôn trả rỗng và app chờ tới hết giờ dù video đã xong.
VIDEO_TILE_MARK = "play_circle"
# Menu ⋮ của ô video -> 'Tải xuống' -> menu con độ phân giải:
#   '270p Ảnh GIF động' | '720p Kích thước gốc' | '1080p Đã tăng độ phân giải' | '4K ...'
# Mặc định lấy bản GỐC: đúng thứ Flow vừa tạo, không nhờ Flow phóng to (chậm + có
# thể lỗi). Người dùng chọn 1080p ở Tab 2 thì mới dùng mục thứ hai.
VIDEO_DOWNLOAD_QUALITY = ("Kích thước gốc", "Original size", "720p")
# Chỉ khớp "1080p": chữ "Đã tăng độ phân giải" còn nằm cả ở mục 4K.
VIDEO_DOWNLOAD_1080 = ("1080p",)
