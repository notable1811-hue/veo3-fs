"""
Tập trung TẤT CẢ selector / nhãn nút của giao diện Facebook + Meta Business Suite.

>>> KHI FACEBOOK ĐỔI GIAO DIỆN VÀ TAB 4 HỎNG, HÃY VÁ Ở FILE NÀY. <<<

Cùng khuôn với `flow_selectors.py`: mỗi thao tác có MỘT DANH SÁCH selector dự
phòng, `fb_engine` thử lần lượt từ trên xuống. Đổi UI thì thêm selector mới vào
ĐẦU danh sách, không phải sửa logic engine.

LƯU Ý RIÊNG CỦA FACEBOOK — khác Google Flow ở ba điểm khiến file này "bẩn" hơn:

1. **Class name là chuỗi băm sinh tự động** (`x1i10hfl x1qjc9v5 …`) và đổi liên
   tục. TUYỆT ĐỐI không dùng class làm selector — chỉ dùng `aria-label`, `role`,
   và chữ hiển thị.
2. **Giao diện đa ngôn ngữ.** Tài khoản đặt tiếng Việt hay tiếng Anh cho ra nhãn
   khác nhau, nên mọi nhãn ở đây đều là regex có CẢ HAI thứ tiếng.
3. **Có nhiều biến thể A/B cùng lúc.** Hai tài khoản khác nhau có thể thấy hai
   composer khác nhau. Vì vậy danh sách dự phòng ở đây dài hơn bên Flow.
"""

# --- URL ----------------------------------------------------------------------
FB_HOME = "https://www.facebook.com/"
FB_LOGIN = "https://www.facebook.com/login/"
# Trang liệt kê các Page mà tài khoản quản lý.
FB_PAGES_LIST = "https://www.facebook.com/pages/?category=your_pages"
# Business Suite — nơi DUY NHẤT có mục gắn nút hành động cho bài đăng thường.
BIZ_HOME = "https://business.facebook.com/latest/home"
# QUAN TRỌNG — dùng `asset_id`, KHÔNG phải `page_id`. Đã đo trên phiên thật:
# gửi `?page_id=<id Page>` thì Facebook LẲNG LẶNG bỏ qua và đổi URL thành
# `?asset_id=<asset đang active>` — tức bài sẽ đăng lên Page ĐANG CHỌN chứ không
# phải Page mình muốn. Đây là lỗi âm thầm nguy hiểm nhất của luồng này, nên
# `fb_engine._open_composer` bắt buộc phải ĐỐI CHIẾU tên Page sau khi mở.
BIZ_COMPOSER = "https://business.facebook.com/latest/composer/?asset_id={asset_id}"
BIZ_REELS_COMPOSER = "https://business.facebook.com/latest/reels_composer/?asset_id={asset_id}"
# Dự phòng khi Business Suite không mở được cho Page đó.
FB_REELS_CREATE = "https://www.facebook.com/reels/create"

# --- Nhận biết trạng thái phiên -----------------------------------------------
# URL chứa các đoạn này => CHƯA đăng nhập hoặc phiên bị chặn.
LOGIN_URL_MARKERS = ("/login", "/checkpoint", "login.php", "recover")
# Checkpoint = Facebook chặn phiên, đòi xác minh. KHÁC hẳn "chưa đăng nhập":
# không được thử lại tự động, phải để người dùng xử lý tay trong cửa sổ Chrome.
CHECKPOINT_URL_MARKERS = ("/checkpoint", "confirmemail", "disabled")

# Cookie bắt buộc phải có thì phiên mới dùng được.
REQUIRED_COOKIES = ("c_user", "xs")

# Hàng rào xác minh tài khoản của Business Suite. Đã gặp thật: hộp thoại
# "Verification needed — we need you to verify your account before you can
# proceed". Nó KHÔNG chỉ là hộp thoại: khi còn hàng rào này, bộ chuyển Page bị vô
# hiệu hoá hoàn toàn (đã thử click chuột, click ép, Enter, Space, ArrowDown và
# dispatch pointer event — `aria-expanded` luôn ở `false`). Gỡ hộp thoại khỏi DOM
# cũng không mở được. Phải để người dùng tự xác minh.
VERIFY_GATE_MARKERS = (
    "Verification needed", "Verify account",
    "Xác minh tài khoản", "Cần xác minh",
)

# --- Danh sách Page -----------------------------------------------------------
# Trang "Trang của bạn" dựng bằng JS, không có selector ổn định. Engine dùng
# `page.evaluate` gom link + tên (xem `_scrape_pages` trong fb_engine.py); các
# selector dưới đây chỉ để CHỜ trang dựng xong trước khi gom.
PAGES_READY_MARKERS = [
    "role=main",
    "[role='main']",
]
# NGUỒN CHÍNH để lấy ĐỦ Page: Business Settings → Pages.
#
# Vì sao không dùng bộ chuyển Page ở góc trên trái Business Suite: nó KHÔNG mở
# được (đã thử click chuột, click ép, Enter, Space, ArrowDown, dispatch pointer
# event, và cả gỡ hộp thoại "Verification needed" khỏi DOM — `aria-expanded` luôn
# `false`). Trang Settings này thì đọc thẳng từ DOM, không cần mở popup gì.
BIZ_SETTINGS_PAGES = ("https://business.facebook.com/latest/settings/pages/"
                      "?business_id={business_id}")

# Mỗi dòng Page có một span mang `data-surface` kết thúc bằng
# `...:table_cell_name_<ASSET_ID>`, và innerText của nó chính là TÊN Page.
# Đây là chỗ DUY NHẤT lấy được asset_id mà không phải bấm vào từng Page.
BIZ_ASSET_ID_ATTR = "[data-surface*='table_cell_name_']"
BIZ_ASSET_ID_RE = r"table_cell_name_(\d+)"

# --- Composer bài Feed (Business Suite) ---------------------------------------
# ĐÃ ĐO TRÊN DOM THẬT (không phải phỏng đoán) — xem scratchpad/fb_composer_ui.py.
#
# Ô nhập nội dung có `role=combobox` (KHÔNG phải textbox — Facebook dùng combobox
# vì ô này có gợi ý hashtag/@mention). Phân biệt với combobox "Post to" bằng
# aria-label "Write into the dialogue box...".
COMPOSER_TEXT_INPUT = [
    "[role='combobox'][aria-label*='Write into' i]",
    "[role='combobox'][aria-label*='dialogue box' i]",
    "[contenteditable='true']",
]

# Combobox "Post to" — chọn nơi đăng (Facebook Page / Instagram) của asset hiện
# tại. LƯU Ý: đây KHÔNG phải bộ chuyển Page; nó chỉ liệt kê Page đang active và
# tài khoản Instagram liên kết (đã kiểm: mở ra đúng 2 mục).
COMPOSER_POST_TO = ["[role='combobox']:not([aria-label*='Write into' i])"]

# Input file ẩn. Business Suite dùng chung một input cho ảnh lẫn video.
COMPOSER_FILE_INPUT = [
    "input[type='file'][accept*='video']",
    "input[type='file'][accept*='image']",
    "input[type='file']",
]

# Nút mở khay chọn ảnh/video. Đo được nhãn thật: "Add photo/video".
COMPOSER_ADD_MEDIA = [
    "role=button[name=/Add photo\\/video|Thêm ảnh\\/video|Ảnh\\/video|Photo\\/video/i]",
    "div[role='button']:has-text('Add photo/video')",
    "[aria-label*='Photo/video']",
]

# Dấu hiệu media đã tải lên xong (thumbnail hiện ra / thanh tiến trình biến mất).
COMPOSER_MEDIA_READY = [
    "video",
    "img[src*='scontent']",
    "[aria-label*='Xóa' i]",
    "[aria-label*='Remove' i]",
]

# Nút Đăng. Nhãn thật đo được: "Publish".
COMPOSER_PUBLISH = [
    "role=button[name=/^Publish$|^Đăng$|^Post$|Đăng ngay|Publish now/i]",
    "div[role='button']:has-text('Publish')",
    "div[role='button']:has-text('Đăng')",
]

# Bật lịch đăng (switch). Chưa dùng, giữ sẵn cho tính năng hẹn giờ.
COMPOSER_SCHEDULE_SWITCH = ["[role='switch'][aria-label*='Set date and time' i]"]
# Đăng kèm lên Tin. Chưa dùng.
COMPOSER_STORY_SWITCH = ["[role='switch'][aria-label*='Share to Facebook Story' i]"]

# Dấu hiệu đăng thành công.
#
# Reels KHÁC bài Feed: nó không đăng ngay mà hiện hộp thoại "Reel processing —
# Once your reel finishes processing, it will be published and you will be
# notified" kèm nút "Done". Chuỗi đó KHÔNG khớp mẫu của bài Feed ("has been
# published"), nên phải liệt kê riêng — thiếu nó thì engine chờ hết 3 phút rồi
# báo thất bại trong khi Reel đã lên.
PUBLISH_SUCCESS_MARKERS = [
    "text=/Bài viết của bạn đã được đăng|đã được đăng|Your post is published|has been published|Đã đăng/i",
    "text=/Reel processing|finishes processing|it will be published|đang xử lý/i",
]
# Nút đóng hộp thoại xác nhận của Reels. PHẢI bấm: để nguyên thì lượt đăng Page
# tiếp theo mở ra với một modal chắn ngang.
PUBLISH_DONE_BUTTON = [
    "role=button[name=/^Done$/i]",
    "role=button[name=/^Xong$/i]",
]

# --- Nút hành động "Gửi tin nhắn" ---------------------------------------------
# Có ở CẢ bài Feed lẫn Reels (đã đo: Reels vẫn bật được nút này sau khi upload
# video), nên `fb_engine` gọi `_attach_cta` ở cả hai luồng.
# ĐÃ ĐO TRÊN DOM THẬT: không có hộp thoại "Thêm nút hành động" như phỏng đoán
# ban đầu. Composer có sẵn một HÀNG NÚT trong mục "Post details", mỗi CTA là một
# nút riêng nhận diện bằng aria-label:
#     "Get messages"          -> Gửi tin nhắn (Messenger)  ← cái ta cần
#     "Get WhatsApp messages" -> nhắn qua WhatsApp
#     "Get calls"             -> gọi điện
#     "More features"         -> mở thêm lựa chọn khác
# Bấm là bật/tắt ngay, KHÔNG có bước xác nhận.
CTA_SEND_MESSAGE = [
    "[role='button'][aria-label='Get messages']",
    "[aria-label*='Get messages' i]",
    "[aria-label*='Nhận tin nhắn' i]",
    "[aria-label*='Gửi tin nhắn' i]",
]
# Nút KHÔNG dùng `aria-pressed` và diện mạo của nó là class băm, nên CHIP
# "Get messages ✕" mọc dưới hàng nút là BẰNG CHỨNG DUY NHẤT đáng tin cho việc CTA
# đã gắn. (Bản cũ so diện mạo nút trước/sau khi bấm — sai, vì chỉ RÊ CHUỘT qua
# nút là nền đã đổi màu; xem chú thích ở `fb_engine._cta_chip_on`.)
# ĐÃ ĐO TRÊN DOM THẬT: chip là một div chứa `<span>Get messages</span>` + nút xoá
# mang `aria-label="Click to remove this feature from your post."` — nhãn nút KHÔNG
# hề có chữ "messages", nên đừng dò chip bằng cách khớp "Remove...messages".
# Phải soi CẢ HAI (chữ của chip + nút xoá) vì nhãn nút xoá dùng chung cho mọi tính
# năng (WhatsApp, gọi điện): khớp mỗi nhãn đó là nhận nhầm sang tính năng khác.
CTA_ACTIVE_CHIP = [
    "div:has(> span:text-is('Get messages')):has([aria-label*='remove this feature' i])",
    # Bản tiếng Việt: chưa đo được nhãn thật, đây là phỏng đoán. Không khớp thì
    # engine tự quay về cách xác nhận chính (so diện mạo nút) nên vẫn an toàn.
    "div:has(> span:text-is('Nhận tin nhắn')):has([aria-label*='gỡ' i])",
    "div:has(> span:text-is('Nhận tin nhắn')):has([aria-label*='xoá' i])",
    "div:has(> span:text-is('Gửi tin nhắn')):has([aria-label*='xoá' i])",
]
# CỐ Ý không thêm selector chữ trần kiểu `text=/^Get messages$/i` vào đây: nó
# khớp nhầm rất dễ (chữ đó còn là TIÊU ĐỀ MỤC `role="heading"`), mà chip khớp
# nhầm khiến engine tưởng CTA đã bật rồi BỎ QUA cú bấm — bài lên thiếu nút trong
# im lặng, đúng thứ luồng này phải chặn.

# Nút CTA vẽ trong KHUNG XEM TRƯỚC (cột phải), ngay dưới tên Page — bước 4 của
# thao tác tay. Đây là tín hiệu SÁT NHẤT với bài đăng thật: chip chỉ nói "đã bấm
# vào tính năng", còn nút này là thứ Facebook vẽ ra để hứa sẽ hiện dưới bài.
# Không sợ khớp nhầm hàng nút của composer: hàng đó nhận diện bằng aria-label
# "Get messages" và KHÔNG có chữ hiển thị "Send message".
CTA_PREVIEW_BUTTON = [
    "div[role='button']:has-text('Send message')",
    "div[role='button']:has-text('Gửi tin nhắn')",
    "div[role='button']:has-text('ส่งข้อความ')",
    "text=/^(Send message|Gửi tin nhắn|ส่งข้อความ)$/i",
]

# --- Đăng thẳng trên facebook.com (đường DỰ PHÒNG) ----------------------------
# ĐÃ ĐI HẾT LUỒNG THẬT VÀ DUMP DOM (scratchpad/www_probe1..4). Luồng tay:
#   ① avatar góc phải -> "Switch to <Tên Page>"
#   ② ô soạn bài trên trang chủ -> nút "Photo/video" (mở LUÔN hộp chọn file)
#   ③ gõ caption vào ô role=textbox trong hộp thoại
#   ④ nút "..." = aria-label "More post options" -> menu "Add to your post"
#      -> mục "Get messages" -> hộp thoại mọc ra nút aria-label "Send message"
#   ⑤ "Next" (một hoặc nhiều bước) -> "Post"
#
# BẪY ĐÃ ĐO, ĐỪNG QUÊN:
# 1. Có HAI [role=dialog] LỒNG NHAU. Cái mang `aria-label="Create post"` chỉ chứa
#    phần tiêu đề; ô nhập, hàng nút, nút Next đều nằm ở dialog NGOÀI (không có
#    aria-label). Vì vậy mọi selector dưới đây neo vào dialog ngoài bằng
#    `:has([aria-label='Create post'])` — xem `WWW_DLG`.
# 2. Chữ "Send message" CÓ MẶT ĐẦY TRONG BẢNG TIN (mỗi bài của Page đều có một
#    nút như thế). Selector chip BẮT BUỘC phải nằm trong `WWW_DLG`, không được
#    dò toàn trang, nếu không engine tưởng CTA đã bật trong khi chưa bật gì.
# 3. Bước trước KHÔNG bị gỡ khỏi DOM khi sang bước sau — nó bị đẩy ra ngoài màn
#    hình (toạ độ x ÂM). Nên có nhiều nút "Next" cùng lúc; phải chọn nút NẰM
#    TRỌN TRONG KHUNG NHÌN (`fb_engine._click_in_view`).
WWW_DLG = "[role='dialog']:has([aria-label='Create post'])"
WWW_DLG_VI = "[role='dialog']:has([aria-label='Tạo bài viết'])"

WWW_AVATAR_BUTTON = [
    "[role='button'][aria-label='Your profile']",
    "[role='button'][aria-label*='Trang cá nhân của bạn' i]",
    "[role='button'][aria-label*='Tài khoản của bạn' i]",
]
# Mỗi hồ sơ khác trong menu là MỘT nút `aria-label="Switch to <Tên>"` — nhãn khớp
# CHÍNH XÁC nên không sợ nhận nhầm Page có tên là tiền tố của Page khác.
# `{name}` được `fb_engine` chèn vào; tên có dấu nháy đơn (Mo's Pub) vẫn an toàn
# vì thuộc tính bọc bằng nháy KÉP.
WWW_SWITCH_ROW_TPL = [
    '[role=\'button\'][aria-label="Switch to {name}"]',
    '[role=\'button\'][aria-label="Chuyển sang {name}"]',
]
# Hàng hồ sơ TRONG HỘP THOẠI "Your profiles & Pages" — KHÁC hẳn menu avatar.
# ĐO 07/09/2026 trên phiên thật: hàng ở đây là `div[role=button]` mang `aria-label`
# đúng bằng TÊN hồ sơ, có thể kèm hậu tố `, 68 notifications` hoặc
# `, currently selected`. KHÔNG hề có chữ "Switch to" — chữ đó CHỈ có ở menu
# avatar. Vì vậy `WWW_SWITCH_ROW_TPL` khớp 0 phần tử trong hộp thoại: engine gõ
# tên vào ô tìm, Page hiện ra rành rành mà không bấm được cái nào (lỗi người dùng
# báo 07/09/2026 — "search ra page nhưng không nhấp vào page").
# Khớp CHÍNH XÁC hoặc theo tiền tố "<tên>, " để Page có tên là tiền tố của Page
# khác không bị chọn nhầm.
WWW_DIALOG_ROW_TPL = [
    "[role='dialog'] [role='button'][aria-label=\"{name}\"]",
    "[role='dialog'] [role='button'][aria-label^=\"{name}, \"]",
]
WWW_SEE_ALL_PROFILES = [
    "[role='button'][aria-label='See all profiles']",
    "[role='button'][aria-label*='tất cả trang cá nhân' i]",
]
# Hộp thoại "Your profiles & Pages" CHỈ liệt kê ~10 hồ sơ đầu — tài khoản quản lý
# hàng chục Page thì cái thứ 11 trở đi không đời nào bấm tới bằng cách cuộn. Ô tìm
# ngay đầu hộp thoại mới là đường tới chúng.
WWW_PROFILE_SEARCH = [
    "[role='dialog'] input[placeholder='Search profiles and Pages']",
    "[role='dialog'] input[aria-label='Search profiles and Pages']",
    "[role='dialog'] input[placeholder*='Tìm kiếm trang cá nhân' i]",
    "[role='dialog'] input[aria-label*='Tìm kiếm trang cá nhân' i]",
    "[role='dialog'] input[type='search']",
    "[role='dialog'] input[placeholder*='Search' i]",
]
# Nút bung thêm ở ĐÁY hộp thoại — khác `WWW_SEE_ALL_PROFILES` (nút đó nằm trong
# menu avatar và là thứ MỞ hộp thoại này).
WWW_SEE_MORE_PROFILES = [
    "[role='dialog'] [role='button']:has-text('See more profiles')",
    "[role='dialog'] [role='button']:has-text('Xem thêm trang cá nhân')",
]
# Ô soạn bài trên trang chủ — chữ trong nút có KÈM TÊN hồ sơ đang thao tác
# ("What's on your mind, Giraffe Menswear?"), nên `fb_engine` đọc luôn nút này để
# biết mình đang là ai. Đừng đổi sang selector không có chữ.
WWW_HOME_COMPOSER_ENTRY = [
    "[role='button']:has-text(\"What's on your mind\")",
    "[role='button']:has-text('Bạn đang nghĩ gì')",
]
WWW_HOME_PHOTO_VIDEO = [
    "[role='button'][aria-label='Photo/video']",
    "[role='button'][aria-label='Ảnh/video']",
]

WWW_DIALOG = [WWW_DLG, WWW_DLG_VI]
# Chủ bài viết: link `aria-label="<Tên Page>'s Timeline"`. Dùng để ĐỐI CHIẾU Page
# trước khi gõ chữ — cùng nguyên tắc với `_open_composer` của Business Suite.
WWW_DIALOG_OWNER = [f"{WWW_DLG} [role='link'][aria-label]",
                    f"{WWW_DLG_VI} [role='link'][aria-label]"]
WWW_DIALOG_TEXT_INPUT = [f"{WWW_DLG} [role='textbox']",
                         f"{WWW_DLG_VI} [role='textbox']",
                         f"{WWW_DLG} [contenteditable='true']"]
# Media đã vào hộp thoại chưa. PHẢI dò TRONG hộp thoại: bảng tin phía sau đầy
# thẻ <video> và ảnh scontent, dò toàn trang là lúc nào cũng thấy "xong".
WWW_DIALOG_MEDIA_READY = [
    f"{WWW_DLG} [role='button'][aria-label='Remove post attachment']",
    f"{WWW_DLG} video",
    f"{WWW_DLG_VI} [role='button'][aria-label*='Gỡ' i]",
]
WWW_DIALOG_MORE = [
    f"{WWW_DLG} [role='button'][aria-label='More post options']",
    f"{WWW_DLG_VI} [role='button'][aria-label*='Tùy chọn khác' i]",
]
# Mục trong menu "Add to your post": role=button, KHÔNG có aria-label, phân biệt
# bằng TÊN ACCESSIBLE CHÍNH XÁC. Menu còn có "Get WhatsApp messages" và
# "Get calls" — khớp lỏng là bật nhầm tính năng khác.
#
# ĐÃ ĐO: `[role='button']:text-is('Get messages')` khớp ĐÚNG 0 phần tử (mục này
# là div role=button bọc icon + span, `:text-is` không nhận). Còn dạng
# `role=button[name="…"]` khớp đúng 1. Đừng đổi lại sang `:text-is`.
WWW_MENU_GET_MESSAGES = [
    'role=button[name="Get messages"]',
    'role=button[name="Nhận tin nhắn"]',
]
# Bằng chứng CTA đã gắn: nút "Send message" mọc thêm TRONG hộp thoại.
# LƯU Ý: nút này hay nằm DƯỚI vùng cuộn của hộp thoại nên `is_visible()` trả về
# False dù đã gắn — engine kiểm bằng `count()`, không dùng `first_visible`.
WWW_CTA_CHIP = [
    f"{WWW_DLG} [role='button'][aria-label='Send message']",
    f"{WWW_DLG_VI} [role='button'][aria-label='Gửi tin nhắn']",
]
WWW_NEXT = [
    "[role='dialog'] [role='button'][aria-label='Next']",
    "[role='dialog'] [role='button'][aria-label='Tiếp']",
]
WWW_PUBLISH = [
    "[role='dialog'] [role='button'][aria-label='Post']",
    "[role='dialog'] [role='button'][aria-label='Đăng']",
    "[role='dialog'] [role='button'][aria-label='Share']",
]
# Bước cuối có mục "Boost this post to get more messages" với công tắc BẬT SẴN.
# Engine tắt nó đi trước khi đăng: app không được tự ý mở luồng quảng cáo mất
# tiền. Nhận diện hàng bằng chữ, rồi lấy công tắc nằm cùng hàng (xem
# `fb_engine._turn_off_boost`).
WWW_BOOST_ROW_TEXT = r"^(Boost this post|Quảng cáo bài viết|Tăng lượt)"

# --- Composer Reels -----------------------------------------------------------
# ĐÃ ĐI HẾT LUỒNG THẬT. Ba bước: Create -> Edit -> Share.
#
# BẪY ĐÃ DÍNH: dùng `:has-text('Next')` là SAI — Playwright khớp cả phần tử CHA
# chứa chữ đó, nên bấm trúng thẻ bọc chứ không phải nút. Thêm nữa, mũi tên ">"
# của bộ chọn thumbnail cũng có accessible name "Next". Vì vậy mọi nút ở đây
# khớp bằng TÊN ACCESSIBLE CHÍNH XÁC (`role=button[name=/^…$/]`), và khi còn
# nhiều kết quả thì engine chọn nút NẰM THẤP NHẤT màn hình (`_click_lowest`).
REELS_FILE_INPUT = [
    "input[type='file'][accept*='video']",
    "input[type='file']",
]
REELS_ADD_VIDEO = [
    "role=button[name=/^Add Video$/i]",
    "role=button[name=/^Thêm video$/i]",
]
# Ô mô tả Reels dùng chung kiểu với composer thường (role=combobox).
REELS_TEXT_INPUT = COMPOSER_TEXT_INPUT
REELS_NEXT = ["role=button[name=/^Next$/i]", "role=button[name=/^Tiếp$/i]"]
REELS_PUBLISH = ["role=button[name=/^Share$/i]", "role=button[name=/^Chia sẻ$/i]"]

# Dấu hiệu đã tới bước cuối (Share): có mục chọn lịch đăng.
REELS_SHARE_STEP_MARKERS = [
    "text=/Scheduling options|Share now|Tùy chọn lên lịch|Chia sẻ ngay/i",
]
# Dấu hiệu video đã xử lý xong, sẵn sàng đăng.
REELS_READY_MARKERS = [
    "text=/safe to publish|No copyright issues|an toàn để đăng/i",
]

# --- Hộp thoại rác hay chen ngang --------------------------------------------
# Facebook rất hay bật popup "Lưu bản nháp?", "Thông báo", "Tiếp tục bằng..."
# giữa luồng. Engine đóng chúng trước mỗi bước quan trọng.
DISMISS_BUTTONS = [
    "role=button[name=/^Không phải bây giờ$|^Not now$|^Bỏ qua$|^Skip$|^Để sau$|^Later$/i]",
    "role=button[name=/^Đóng$|^Close$/i]",
    "[aria-label='Đóng']",
    "[aria-label='Close']",
]
