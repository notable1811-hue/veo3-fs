"""Lớp giao diện Streamlit của VEO3 FS.

Tách khỏi `app.py` để mỗi tab là một module đọc được. Engine (`flow_engine`,
`voice_engine`, `video_export`, `watermark`) KHÔNG bị đụng tới.

⚠️ Streamlit không nạp lại module đã import: sửa bất kỳ file nào trong `ui/`
đều phải KHỞI ĐỘNG LẠI Streamlit, bấm Rerun là không đủ.
"""

import streamlit as st

# Tài liệu Streamlit 1.60 khuyên không chèn CSS khi element native làm được, nên
# ở đây chỉ giữ đúng phần chiều rộng/lề trang mà config.toml không đặt được.
# Khung viền, cỡ ảnh/video, khoảng cách... đều dùng tham số native (xem ui/gallery.py).
_CSS = """
<style>
  .block-container { padding-top: 2.2rem; padding-bottom: 4rem; max-width: 1400px; }

  /* Ghim CHÍNH thanh tab thật ở góc phải, không dựng thanh riêng: chuyển bước
     vẫn là tab của Streamlit nên giá trị đang nhập ở các tab được giữ nguyên.
     Màu lấy từ biến theme để theo đúng chế độ sáng/tối. */
  .st-key-step_tabs [role="tablist"] {
    position: fixed; top: 0.6rem; right: 3.5rem; z-index: 999991;
    width: auto; gap: 1rem; padding: 0.15rem 0.8rem; border-radius: 0.6rem;
    background: var(--st-background-color);
    border: 1px solid var(--st-border-color);
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.12);
  }
</style>
"""

# Bấm bước thì đưa trang về đầu bước đó — không thì đang ở cuối bước này bấm sang
# bước khác vẫn nằm lưng chừng trang và lại phải cuộn tay. Lắng nghe trên
# `document` nên Streamlit vẽ lại tab cũng không mất; cờ chặn gắn trùng mỗi rerun.
_JS = """
<script>
if (!window.__veo3StepNav) {
  window.__veo3StepNav = true;
  document.addEventListener("click", (e) => {
    if (!e.target.closest('.st-key-step_tabs [role="tab"]')) return;
    const main = document.querySelector('[data-testid="stMain"]');
    const box = document.querySelector(".st-key-step_tabs");
    if (!main || !box) return;
    const top = box.getBoundingClientRect().top - main.getBoundingClientRect().top;
    main.scrollTo({ top: main.scrollTop + top - 64 });
  }, true);   // pha capture: thành phần tab chặn click lan lên document
}
</script>
"""


def inject_css() -> None:
    """Gọi MỘT lần ngay sau `st.set_page_config`."""
    st.markdown(_CSS, unsafe_allow_html=True)
    st.html(_JS, unsafe_allow_javascript=True)
