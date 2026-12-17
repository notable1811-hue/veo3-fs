"""VEO3 FS — điểm vào Streamlit.

Chỉ lo page config, header, thanh trạng thái pipeline và gọi 3 tab. Toàn bộ giao
diện nằm trong package `ui/`; engine nằm ở `flow_engine.py`, `voice_engine.py`,
`video_export.py`, `watermark.py`.
"""

import sys

# Console Windows mặc định dùng bảng mã cp1252 -> in chuỗi tiếng Việt sẽ ném
# UnicodeEncodeError ('charmap' codec...) và có thể làm hỏng cả lượt tạo ảnh/video.
# Ép stdout/stderr sang UTF-8 ngay từ đầu để mọi log đều an toàn.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import os

import streamlit as st

# Bản portable mở app trong cửa sổ Chrome `--app=` — cửa sổ đó lấy icon taskbar từ
# favicon của trang, nên dùng đúng icon V3 của app cho khớp icon ngoài Desktop.
# Chạy từ mã nguồn mà chưa sinh assets/ thì rơi về emoji như cũ.
_ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "veo3.png")

st.set_page_config(
    page_title="VEO3 FS — Tự động hoá Thời trang",
    page_icon=_ICON if os.path.exists(_ICON) else "👗",
    layout="wide",
    initial_sidebar_state="expanded",   # đăng nhập Flow nằm ở sidebar, đừng giấu
)

import ui
from ui import sidebar, state, tab_images, tab_post, tab_video, tab_voice

ui.inject_css()


def _password_gate() -> None:
    """Cổng mật khẩu khi mở app ra Internet (Cloudflare Tunnel).

    Ai có link là dùng được tài khoản Flow + đăng bài lên Page Facebook, nên khi
    `.env` có `APP_PASSWORD` thì mọi phiên truy cập TỪ XA phải nhập đúng mật khẩu.
    Máy chủ tự mở localhost thì miễn — nhận biết qua header `Cf-Connecting-Ip` mà
    cloudflared gắn vào mọi request đi qua đường hầm (request qua tunnel cũng tới từ
    127.0.0.1 nên KHÔNG dùng được IP để phân biệt).
    """
    import hmac
    import time

    pw = os.getenv("APP_PASSWORD", "").strip()
    if not pw or st.session_state.get("_auth_ok"):
        return
    try:
        headers = {k.lower(): v for k, v in st.context.headers.items()}
    except Exception:
        headers = {}
    host = headers.get("host", "").split(":")[0]
    if "cf-connecting-ip" not in headers and host in ("localhost", "127.0.0.1"):
        return
    st.title("VEO3 FS")
    with st.form("login_form"):
        typed = st.text_input("Mật khẩu truy cập", type="password")
        if st.form_submit_button("Vào app", type="primary"):
            if hmac.compare_digest(typed.encode(), pw.encode()):
                st.session_state["_auth_ok"] = True
                st.rerun()
            time.sleep(2)   # làm chậm dò mật khẩu
            st.error("Sai mật khẩu.")
    st.stop()


_password_gate()

st.title("VEO3 FS — Tự động hoá Thời trang")
st.caption("Ghép ảnh sản phẩm → tạo video → lồng giọng Thái và xuất video hoàn chỉnh.")


def _step_badge(col, order: int, name: str, count: int, unit: str) -> None:
    """Một ô trong thanh trạng thái pipeline.

    Tên bước phải TRÙNG KHÍT nhãn tab bên dưới — trước đây thanh này ghi
    "Ảnh"/"Video"/"Xuất" còn tab ghi "Xử lý ảnh"/"Tạo video"/"Voice & xuất
    video", đọc như hai hệ bước khác nhau.
    """
    with col.container(border=True):
        st.metric(f"Bước {order} · {name}", count, help=f"Số {unit} đang có")
        if count:
            st.badge("Đã có", color="green", icon=":material/check:")
        else:
            st.badge("Chưa có gì", color="gray",
                     icon=":material/radio_button_unchecked:")


selected_user = sidebar.render()

c1, c2, c3, c4 = st.columns(4)
_step_badge(c1, 1, "Xử lý ảnh", len(state.images()), "ảnh thành phẩm")
_step_badge(c2, 2, "Tạo video", len(state.videos()), "đoạn video")
_step_badge(c3, 3, "Voice & xuất video",
            1 if st.session_state.get(state.K_FINAL) else 0, "video hoàn chỉnh")
_step_badge(c4, 4, "Đăng Facebook",
            len(st.session_state.get(state.K_FB_POSTED, [])), "bài đã đăng")
st.space("medium")

# Nhãn tab để CHỮ TRẦN: st.tabs chỉ nhận Bold/Italics/Strikethrough/InlineCode/
# Links/Images, không nhận directive icon `:material/...:`.
# Container có key để `ui.inject_css()` ghim đúng thanh bước này ở góc phải.
with st.container(key="step_tabs"):
    tab1, tab2, tab3, tab4 = st.tabs(
        ["1 · Xử lý ảnh", "2 · Tạo video", "3 · Voice & xuất video",
         "4 · Đăng Facebook"]
    )

with tab1:
    tab_images.render(selected_user)
with tab2:
    tab_video.render(selected_user)
with tab3:
    tab_voice.render(selected_user)
with tab4:
    tab_post.render(selected_user)
