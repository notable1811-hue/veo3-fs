"""Cấu hình đọc từ .env, truy cập session_state và thư viện file trong outputs/.

Mọi khoá session_state dùng chung được đặt tên ở đây để khỏi gõ nhầm chuỗi rải
rác khắp các tab.
"""

import os
import threading
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

import flow_selectors as FS
from flow_engine import FlowEngine

# .env nằm CẠNH app.py (đường dẫn tuyệt đối để `streamlit run` từ thư mục nào
# cũng đọc được cấu hình).
ROOT = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=ROOT / ".env")

OUTPUTS = ROOT / "outputs"
UPLOADS = OUTPUTS / "_uploads"
ASSETS = ROOT / "assets"


def _read_version() -> str:
    """Số phiên bản hiện trên sidebar.

    Bản portable có file `VERSION` ở gốc (do `build/build_portable.ps1` sinh),
    dòng đầu dạng "VEO3 FS 1.1.0". Chạy từ mã nguồn thì không có file đó.
    """
    try:
        first = (ROOT / "VERSION").read_text(encoding="utf-8").splitlines()[0]
        return first.split()[-1]
    except (OSError, IndexError):
        return "dev"


VERSION = _read_version()

# Danh sách user đọc động từ .env (VEO3_USERS=User1,User2,...). Mặc định 3 user.
USERS = [u.strip() for u in os.getenv("VEO3_USERS", "User1,User2,User3").split(",") if u.strip()]
# Chạy ẩn trình duyệt? Khi đăng nhập lần đầu nên để hiện (false) để thao tác tay.
HEADLESS = os.getenv("FLOW_HEADLESS", "false").strip().lower() in ("1", "true", "yes")

# Số luồng chạy SONG SONG trong một lô Tab 1/Tab 2 (mỗi luồng một cửa sổ Chrome,
# xem `ui/jobs.start`). `.env` có thể đặt `FLOW_PARALLEL=1..10`.
# Nâng 4 -> 10 ngày 12/12/2026 theo yêu cầu; Flow giới hạn bao nhiêu lượt dựng
# đồng thời mỗi tài khoản thì CHƯA ĐO.
MAX_LANES = 10
PARALLEL_LANES = list(range(1, MAX_LANES + 1))
# Số mục tối đa một lô Tab 1 (ảnh sản phẩm) / Tab 2 (ảnh nguồn) — khớp số luồng.
MAX_BATCH = 10
try:
    PARALLEL_DEFAULT = min(MAX_LANES, max(1, int(os.getenv("FLOW_PARALLEL", "3"))))
except ValueError:
    PARALLEL_DEFAULT = 3

# Tài khoản Facebook cho Tab 4 — TÁCH khỏi VEO3_USERS: một người có thể dùng
# nhiều tài khoản Facebook, và tài khoản Google của Flow không liên quan gì.
FB_ACCOUNTS = [a.strip() for a in os.getenv("FB_ACCOUNTS", "FB1,FB2").split(",") if a.strip()]

# Tỉ lệ khung -> (rộng, cao). "Giữ nguyên" thì không crop và không đặt tỉ lệ.
ASPECT_RATIOS = {
    "Giữ nguyên (theo ảnh bối cảnh)": None,
    "1:1": (1, 1),
    "16:9": (16, 9),
    "9:16": (9, 16),
    "4:3": (4, 3),
    "3:4": (3, 4),
}


def aspect_key(ratio):
    """(16, 9) -> '16:9' — khoá mà `flow_selectors.ASPECT_ICON` dùng.

    Tỉ lệ đi hai đường song song: crop ảnh bối cảnh (`common.crop_to_ratio`, nhận
    tuple) VÀ đặt tab tỉ lệ trong Flow (`FlowEngine`, nhận chuỗi). Sinh chuỗi từ
    chính tuple để hai đường không bao giờ lệch nhau.
    """
    return f"{ratio[0]}:{ratio[1]}" if ratio else None

# Model ảnh lấy thẳng từ flow_selectors — một nguồn duy nhất như VIDEO_MODELS.
IMAGE_MODELS = FS.IMAGE_MODELS

# Model tạo video lấy thẳng từ flow_selectors — một nguồn duy nhất, đổi tên ở đó.
# Model đầu danh sách là mặc định.
VIDEO_MODELS = FS.VIDEO_MODELS

# Model Flow báo sắp ngừng (dòng chữ đỏ trong menu, đo 09/11/2026). Chỉ để HIỂN THỊ;
# hết hạn thì Flow bỏ khỏi menu và engine tự dừng kèm danh sách model còn lại.
# (Đợt 5/12/2026 đã qua và cả ba model bị gỡ — đo 12/12/2026.)
RETIRING: dict = {}


def model_label(model: str) -> str:
    """Nhãn trong ô chọn model — kèm ngày ngừng nếu Flow đã báo."""
    end = RETIRING.get(model)
    return f"{model} · ngừng {end}" if end else model


def has_duration(model: str) -> bool:
    """Model này có hàng chọn thời lượng trong Flow không."""
    return model in FS.VIDEO_MODELS_WITH_DURATION


def durations_for(model: str) -> list:
    """Các mức thời lượng Flow cho chọn với model này: Omni 1.2 Flash 3–15s (thanh
    kéo). Model không có thanh kéo trả list tab cũ (ô bị khoá với model Veo)."""
    rng = FS.VIDEO_DURATION_RANGE.get(model)
    if rng:
        return [f"{n}s" for n in range(rng[0], rng[1] + 1)]
    return VIDEO_DURATIONS


def default_duration(model: str) -> str:
    return "8s" if model in FS.VIDEO_DURATION_RANGE else "6s"


VIDEO_DURATIONS = ["4s", "6s", "8s", "10s"]     # hàng tab (Omni 1.1 Flash cũ)
VIDEO_ASPECTS = ["9:16", "16:9"]                # video chỉ có 2 tỉ lệ
VIDEO_QUALITIES = ["720p", "1080p"]             # 1080p do Flow phóng to lúc tải

# ---- Khoá session_state ---------------------------------------------------
K_IMAGES = "generated_images"     # list[str] path ảnh thành phẩm (Tab 1)
K_RECIPES = "image_recipes"       # dict[path ảnh] -> công thức đã tạo ra nó (Tab 1)
K_VID_RECIPES = "video_recipes"   # dict[path video] -> công thức đã tạo ra nó (Tab 2)
K_VIDEOS = "generated_videos"     # list[str] path video (Tab 2)
K_CLIPS = "vo_clips"              # list[str] path video ĐÃ SẮP THỨ TỰ để nối (Tab 3)
K_TRIMS = "clip_trims"            # dict[path] -> list[(start, end)] khoảng GIỮ LẠI
K_EXT_AUDIO = "vo_ext_audio"      # {"path","start","end"} file âm thanh có sẵn
K_MUSIC = "vo_music"              # {"path","volume","loop"} nhạc nền tuỳ chọn (Tab 3)
K_FINAL = "vo_final"              # str path video hoàn chỉnh
K_ENGINES = "_engines"            # dict[user] -> FlowEngine

# ---- Tab 4: đăng Facebook -------------------------------------------------
K_FB_ENGINES = "_fb_engines"      # dict[account] -> FBEngine
K_FB_PAGES = "fb_pages"           # dict[account] -> list[{"id","name","url"}]
K_FB_MEDIA = "fb_media"           # list[str] path ảnh/video sẽ đăng
K_FB_CAPTION = "fb_caption"       # {"th","vi","hashtags"}
K_FB_POSTED = "fb_posted"         # list[{"page","url","ts"}] đã đăng trong phiên


def get_engine(user_name: str) -> FlowEngine:
    """Lấy (hoặc tạo) FlowEngine cho user, lưu trong session_state để dùng lại.

    Engine được cache theo session, nhưng trình duyệt của nó thì có thể chết bất
    cứ lúc nào — người dùng đóng cửa sổ Chrome sau khi đăng nhập là chuyện bình
    thường, và vì mỗi user có `--user-data-dir` riêng nên đóng cửa sổ là tiến
    trình thoát hẳn. Không kiểm tra thì engine cũ thành xác sống và MỌI thao tác
    sau đó ném TargetClosedError thô ra màn hình.
    """
    engines = st.session_state.setdefault(K_ENGINES, {})
    eng = engines.get(user_name)

    if eng is not None and not eng.alive():
        eng.mark_dead()
        # Dọn ở luồng nền: `close()` chờ luồng của engine tới 30 giây, chặn ở đây
        # là đứng hình giao diện đúng từng đó.
        threading.Thread(target=eng.close, daemon=True).start()
        engines.pop(user_name, None)
        # Hạ cờ đăng nhập: `is_logged_in()` chỉ đọc cờ session, không hạ thì các
        # nút chạy Flow ở 3 tab vẫn mở khoá rồi thất bại ở tận bên trong.
        st.session_state[login_key(user_name)] = False
        eng = None

    if eng is None:
        eng = FlowEngine(user_name, headless=HEADLESS)
        engines[user_name] = eng
    return eng


def fb_login_key(account: str) -> str:
    return f"fb_logged_in_{account}"


def fb_is_logged_in(account: str) -> bool:
    """Đã xác nhận đăng nhập Facebook chưa. Chỉ đọc cờ session, không gọi engine."""
    return bool(st.session_state.get(fb_login_key(account)))


def get_fb_engine(account: str) -> "FBEngine":
    """Lấy (hoặc tạo) FBEngine cho một tài khoản Facebook.

    Cùng logic hồi sinh engine chết như `get_engine()` ở trên — người dùng đóng
    cửa sổ Chrome là tiến trình thoát hẳn, không kiểm thì engine thành xác sống
    và mọi thao tác sau đó ném TargetClosedError thô ra màn hình.

    Import nằm TRONG hàm: `fb_engine` kéo theo Playwright, mà Tab 4 có thể không
    bao giờ được mở trong một phiên — không bắt 3 tab kia trả giá khởi động.
    """
    from fb_engine import FBEngine

    engines = st.session_state.setdefault(K_FB_ENGINES, {})
    eng = engines.get(account)

    if eng is not None and not eng.alive():
        eng.mark_dead()
        # Dọn ở luồng nền: `close()` chờ luồng của engine tới 30 giây.
        threading.Thread(target=eng.close, daemon=True).start()
        engines.pop(account, None)
        st.session_state[fb_login_key(account)] = False
        eng = None

    if eng is None:
        eng = FBEngine(account, headless=False)   # đăng nhập FB luôn cần nhìn thấy
        engines[account] = eng
    return eng


def fb_pages(account: str) -> list:
    """Danh sách Page đã nạp của một tài khoản (rỗng nếu chưa bấm nạp)."""
    return st.session_state.setdefault(K_FB_PAGES, {}).get(account, [])


def fb_posted() -> list:
    return st.session_state.setdefault(K_FB_POSTED, [])


def login_key(user_name: str) -> str:
    return f"logged_in_{user_name}"


def is_logged_in(user_name: str) -> bool:
    """Đã bấm 'Kiểm tra đăng nhập' và thành công chưa.

    Chỉ đọc cờ trong session — KHÔNG gọi engine, vì hàm này chạy ở mọi rerun.
    """
    return bool(st.session_state.get(login_key(user_name)))


def images() -> list:
    return st.session_state.get(K_IMAGES, [])


def recipes() -> dict:
    """Công thức đã tạo ra từng ảnh ở Tab 1, để tạo lại riêng một ảnh.

    Khoá là path ảnh kết quả; giá trị gồm prompt, path ảnh sản phẩm + ảnh bối
    cảnh (bản ĐÃ crop) trong `outputs/_uploads`, model, quality, remove_wm.
    Chỉ sống trong session — F5 là mất, lúc đó nút "Tạo lại" tự khoá.
    """
    return st.session_state.setdefault(K_RECIPES, {})


def video_recipes() -> dict:
    """Công thức đã tạo ra từng video ở Tab 2, để tạo lại riêng một video.

    Khoá là path video; giá trị gồm prompt, path khung Bắt đầu/Kết thúc trong
    `outputs/_uploads`, model, duration, aspect, remove_wm. Cũng chỉ sống trong
    session — F5 là mất, lúc đó nút "Tạo lại" tự khoá.
    """
    return st.session_state.setdefault(K_VID_RECIPES, {})


def videos() -> list:
    return st.session_state.get(K_VIDEOS, [])


def clips() -> list:
    return st.session_state.setdefault(K_CLIPS, [])


def trims() -> dict:
    """Mốc cắt của từng video: path -> list các khoảng (start, end) GIỮ LẠI.

    Khoá theo PATH chứ không theo index vì danh sách đoạn ở Tab 3 đảo thứ tự
    được — index sẽ trỏ sai ngay khi bấm ↑/↓. Không có khoá = giữ nguyên cả
    video. Đây là mốc KHÔNG PHÁ HUỶ: file gốc trong outputs/ không bị đụng, việc
    cắt thật chỉ xảy ra lúc xuất.
    """
    return st.session_state.setdefault(K_TRIMS, {})


# ---- Thư viện: đọc lại thành quả từ đĩa sau khi F5 -------------------------
@st.cache_data(max_entries=8, show_spinner=False)
def _scan_cached(pattern: str, wm_suffix: str, dir_mtime_ns: int) -> list:
    """Quét thật. `dir_mtime_ns` chỉ để làm KHOÁ đệm — xem `_scan`."""
    found = [
        p for p in OUTPUTS.glob(pattern)
        if p.is_file() and not p.name.endswith(wm_suffix)
    ]
    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [str(p) for p in found]


def _scan(pattern: str, wm_suffix: str) -> list:
    """Liệt kê file trong outputs/, mới nhất trước, bỏ bản gốc còn watermark.

    ĐO 03/11/2026: quét ~245 file tốn ~11 ms và chạy 2–3 lần MỖI rerun (Tab 1,
    Tab 2, Tab 4) — gần 1/3 thời gian của một lượt rerun phiên trống (39 ms).
    Nên đệm lại, khoá theo `mtime` của THƯ MỤC: thư mục đổi `mtime` mỗi khi có
    file được tạo/xoá/đổi tên bên trong — đúng những lúc danh sách đổi. Sửa nội
    dung một file có sẵn thì không đổi `mtime` thư mục, nhưng cũng không đổi
    danh sách nên không cần quét lại.
    """
    try:
        stamp = OUTPUTS.stat().st_mtime_ns
    except OSError:
        return []
    return list(_scan_cached(pattern, wm_suffix, stamp))


def library_images() -> list:
    """Ảnh thành phẩm trong outputs/ (bỏ `*_wm.png` là bản còn watermark)."""
    return _scan("*.png", "_wm.png")


def library_videos() -> list:
    """Video trong outputs/ (bỏ `*_wm.mp4` là bản còn watermark)."""
    return _scan("*.mp4", "_wm.mp4")
