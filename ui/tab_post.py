"""Tab 4 — đăng bài lên Facebook.

Khép kín pipeline: video hoàn chỉnh của Tab 3 (hoặc file tự chọn) + caption tiếng
Thái do Gemini viết → đăng lên các Page, kèm nút "Gửi tin nhắn".

Hai điểm khác các tab kia, cố ý:

1. **Tài khoản Facebook tách khỏi user Flow** (`FB_ACCOUNTS` trong .env, không
   phải `VEO3_USERS`). Một người có thể quản nhiều tài khoản Facebook, còn tài
   khoản Google của Flow thì không liên quan gì. Vì vậy phần đăng nhập nằm NGAY
   TRONG tab này chứ không ở sidebar.
2. **Nút "Gửi tin nhắn" là cam kết cứng.** Gắn được cho mọi định dạng — Feed,
   Reels, có video hay không (app KHÔNG đoán trước là Facebook sẽ khoá; engine
   thử thật rồi mới kết luận). Nhưng nếu gắn không được thì bài **không** được
   đăng, thay vì lặng lẽ đăng ra bài thiếu nút. Bỏ tick thì app chèn link m.me
   vào cuối caption thay thế — chỉ được khi Page có ID thật.
3. **Bài Feed có hai đường đăng.** Đường chính là Meta Business Suite; hỏng ở
   giai đoạn chưa bấm Đăng thì engine tự đăng lại bằng giao diện thường của
   facebook.com (chuyển hồ sơ sang Page rồi soạn bài như làm tay). Người dùng
   không phải chọn gì — bảng "Đã đăng" ghi lại đường nào đã chạy.
"""

import time
from pathlib import Path

import streamlit as st

import fb_content
from fb_engine import (
    FBBrowserGoneError,
    FBCheckpointError,
    FBError,
    FBNeedLoginError,
    FBPublishUncertainError,
    check_reels_ready,
    human_pause,
)

from . import common, gallery, state

# Nhãn định dạng hiển thị -> mã gửi cho engine.
FORMATS = {
    "Video Feed (bài thường)": "feed",
    "Reels (dọc 9:16)": "reels",
    "Ảnh / chỉ chữ": "feed",
}
# Định dạng cần video.
NEEDS_VIDEO = ("Video Feed (bài thường)", "Reels (dọc 9:16)")

# Mã đường đăng của engine (`FBEngine.last_route`) -> chữ cho người dùng.
ROUTE_LABELS = {
    "biz": "Business Suite",
    # Business Suite tự đổi composer thành trình tạo Reel khi bài có video
    # dọc — bài vẫn lên, nhưng lên dưới dạng Reel. Nói thẳng cho người dùng.
    "biz_reel": "Business Suite → Reel",
    "www": "Trang Facebook (dự phòng)",
}

SRC_FINAL = "Video hoàn chỉnh (Tab 3)"
SRC_LIBRARY = "Thư viện"
SRC_UPLOAD = "Tải lên từ máy"


def _show_error(e: Exception) -> None:
    """Hiện lỗi Facebook theo cách dễ hiểu.

    Thứ tự nhánh QUAN TRỌNG: ba lớp con đều kế thừa `FBError` nên phải đứng
    trước lớp cha (cùng cái bẫy đã ghi ở `common.show_flow_error`).
    """
    if isinstance(e, FBCheckpointError):
        st.error(str(e), icon=":material/gpp_maybe:")
    elif isinstance(e, FBBrowserGoneError):
        st.error(str(e), icon=":material/tab_close:")
    elif isinstance(e, FBNeedLoginError):
        st.error(str(e), icon=":material/lock:")
    elif isinstance(e, FBPublishUncertainError):
        # KHÁC hẳn các lỗi kia: bài có thể ĐÃ LÊN. Dùng cảnh báo chứ không phải
        # lỗi đỏ, để người dùng đi kiểm tra thay vì bấm đăng lại ngay.
        st.warning(str(e), icon=":material/help:")
    elif isinstance(e, FBError):
        st.error(str(e), icon=":material/error:")
    else:
        st.error(f"Lỗi không mong đợi: {e}", icon=":material/error:")


# --------------------------------------------------------------- ① tài khoản
def _step_account(steps) -> str:
    steps.head("Tài khoản Facebook")

    account = st.selectbox(
        "Tài khoản", state.FB_ACCOUNTS,
        help="Mỗi tài khoản có một phiên đăng nhập riêng, được nhớ cho lần sau. "
             "Thêm bớt tài khoản bằng dòng FB_ACCOUNTS trong file .env.",
    )

    with st.container(border=True):
        if state.fb_is_logged_in(account):
            st.badge(f"{account} đã sẵn sàng", color="green",
                     icon=":material/check_circle:")
        else:
            st.badge("Chưa đăng nhập", color="orange", icon=":material/warning:")
            st.caption("Chọn MỘT trong hai cách dưới đây, rồi bấm kiểm tra.")

        c1, c2 = st.columns(2)
        with c1:
            if st.button("Mở & đăng nhập Facebook", width="stretch",
                         icon=":material/open_in_new:"):
                try:
                    state.get_fb_engine(account).open_login()
                    st.info("Cửa sổ Chrome đã mở. Đăng nhập xong thì bấm "
                            "'Kiểm tra đăng nhập'.", icon=":material/info:")
                except Exception as e:      # noqa: BLE001
                    _show_error(e)
        with c2:
            if st.button("Kiểm tra đăng nhập", width="stretch", type="primary",
                         icon=":material/verified_user:"):
                try:
                    ok = state.get_fb_engine(account).is_logged_in()
                    st.session_state[state.fb_login_key(account)] = ok
                    if ok:
                        st.rerun()
                    else:
                        st.warning("Chưa thấy đăng nhập. Hoàn tất trong cửa sổ "
                                   "Chrome rồi bấm lại.", icon=":material/warning:")
                except Exception as e:      # noqa: BLE001
                    _show_error(e)

        with st.expander("Đăng nhập bằng cookie", icon=":material/cookie:"):
            st.caption(
                "Dán cookie của facebook.com — nhận cả chuỗi `c_user=...; xs=...` "
                "lẫn bản xuất JSON. Cookie lấy từ máy khác dễ bị Facebook hỏi xác "
                "minh vì đổi thiết bị; gặp vậy thì xử lý trong cửa sổ Chrome."
            )
            raw = st.text_area("Cookie", key="fb_cookie_raw", height=110,
                               label_visibility="collapsed",
                               placeholder="c_user=100...; xs=32%3A...; datr=...")
            if st.button("Áp dụng cookie", icon=":material/login:",
                         disabled=not raw.strip()):
                try:
                    state.get_fb_engine(account).apply_cookies(raw)
                    st.session_state[state.fb_login_key(account)] = True
                    st.success("Cookie hợp lệ, đã đăng nhập.",
                               icon=":material/check_circle:")
                    st.rerun()
                except Exception as e:      # noqa: BLE001
                    _show_error(e)

    return account


# ------------------------------------------------------------------ ② Page
def _step_pages(steps, account: str) -> list:
    steps.head("Chọn Page")

    ready = state.fb_is_logged_in(account)
    if st.button("Nạp danh sách Page", icon=":material/refresh:",
                 disabled=not ready,
                 help="" if ready else "Cần đăng nhập ở bước trên trước."):
        try:
            eng = state.get_fb_engine(account)
            with st.spinner("Đang đọc danh sách Page…"):
                pages = eng.list_pages()
            st.session_state.setdefault(state.K_FB_PAGES, {})[account] = pages
            st.session_state[f"fb_trunc_{account}"] = getattr(
                eng, "_pages_truncated", False)
            if not pages:
                st.warning("Không thấy Page nào. Tài khoản này có thể chưa quản "
                           "lý Page nào, hoặc Facebook đã đổi giao diện — nhập "
                           "Page ID tay bên dưới.", icon=":material/warning:")
            st.rerun()
        except Exception as e:              # noqa: BLE001
            _show_error(e)
    if not ready:
        common.locked("Chưa đăng nhập Facebook.")

    pages = state.fb_pages(account)
    chosen = []
    if pages:
        ok = [p for p in pages if p.get("asset_id")]
        st.caption(f"Nạp được **{len(pages)}** Page "
                   f"({len(ok)} đăng bài được).")
        if len(pages) > len(ok):
            st.warning(
                f"{len(pages) - len(ok)} Page không đăng được vì thiếu mã nội bộ "
                "của Business Suite — chúng bị ẩn khỏi danh sách chọn.",
                icon=":material/warning:")

        # Nhãn ghi tên là đủ; mã nội bộ dài loằng ngoằng chỉ làm rối ô chọn. Tên
        # trùng nhau thì mới thêm mã để phân biệt.
        counts = {}
        for p in ok:
            counts[p["name"]] = counts.get(p["name"], 0) + 1
        labels = {}
        for p in ok:
            label = p["name"] if counts[p["name"]] == 1 else \
                f"{p['name']} · {p['asset_id'][-6:]}"
            labels[label] = p

        picked = st.multiselect(
            "Đăng lên các Page", sorted(labels), key="fb_pick_pages",
            help="Gõ để tìm nhanh trong danh sách.")
        chosen = [labels[k] for k in picked]

    # Page không nạp ra danh sách vẫn đăng được: chỉ cần TÊN. Đường dự phòng
    # (đăng thẳng trên facebook.com) chuyển hồ sơ theo tên chứ không theo mã, nên
    # tên mới là thứ bắt buộc — mã chỉ giúp thử Business Suite trước cho nhanh.
    with st.expander("Page không có trong danh sách?", icon=":material/add:"):
        c_name, c_id = st.columns([3, 2])
        m_name = c_name.text_input(
            "Tên Page", key="fb_manual_name",
            placeholder="Arsenal Store.Thailand",
            help="Gõ ĐÚNG như tên hiển thị trên Facebook. App tìm Page này trong "
                 "bộ chuyển hồ sơ của Facebook rồi đăng dưới tên đó.",
        ).strip()
        m_id = c_id.text_input(
            "Mã Page (không bắt buộc)", key="fb_manual_page",
            placeholder="100387983022791",
            help="Mã asset của Business Suite, lấy ở URL khi mở Page trong "
                 "Business Suite (asset_id=…). Có mã thì app thử Business Suite "
                 "trước cho nhanh; không có cũng đăng được bài thường.",
        ).strip()
        st.caption("Chỉ cần **tên** là đăng được bài thường. **Reels bắt buộc có "
                   "mã Page** vì Reels chỉ đăng qua Business Suite.")

    if m_name or m_id:
        dup = any((m_id and p.get("asset_id") == m_id)
                  or (m_name and (p.get("name") or "").lower() == m_name.lower())
                  for p in chosen)
        if not dup:
            chosen.append({"id": None, "asset_id": m_id or None,
                           "name": m_name, "url": ""})
        if m_id and not m_name:
            st.warning(
                "Chỉ có mã mà không có tên: nếu Business Suite lỗi giữa chừng thì "
                "app KHÔNG chuyển sang đường dự phòng được (đường đó cần tên "
                "Page). Điền thêm tên cho chắc.", icon=":material/warning:")

    if chosen:
        st.badge(f"Đã chọn {len(chosen)} Page", color="green",
                 icon=":material/check:")
    return chosen


# ---------------------------------------------------------------- ③ nội dung
def _step_media(steps) -> list:
    steps.head("Ảnh / video đăng kèm")

    src = st.radio("Nguồn", [SRC_FINAL, SRC_LIBRARY, SRC_UPLOAD],
                   horizontal=True, key="fb_src")
    media = []

    if src == SRC_FINAL:
        final = st.session_state.get(state.K_FINAL)
        if final and Path(final).exists():
            media = [final]
            gallery.final_video(final, key="fb_final")
        else:
            gallery.empty_state(
                "movie", "Chưa có video hoàn chỉnh",
                "Hoàn tất Tab 3 để có video, hoặc chọn nguồn khác.")

    elif src == SRC_LIBRARY:
        lib = state.library_videos() + state.library_images()
        if lib:
            picked = st.multiselect(
                "Chọn từ thư viện", lib, key="fb_lib_pick",
                format_func=lambda p: Path(p).name,
                help="Danh sách đọc lại từ thành quả đã tạo, còn nguyên sau F5.")
            media = picked
        else:
            gallery.empty_state("photo_library", "Thư viện trống",
                                "Tạo ảnh ở Tab 1 hoặc video ở Tab 2 trước.")

    else:
        ups = st.file_uploader(
            "Tải lên", type=["mp4", "mov", "jpg", "jpeg", "png"],
            accept_multiple_files=True, key="fb_upload")
        for u in ups or []:
            suffix = Path(u.name).suffix.lower()
            media.append(common.save_upload(u.getvalue(), "fb_", suffix))

    # Xem lại thứ đã chọn (trừ nguồn Tab 3 vì đã có khung xem trước riêng).
    if media and src != SRC_FINAL:
        vids = [p for p in media if Path(p).suffix.lower() in (".mp4", ".mov")]
        imgs = [p for p in media if p not in vids]
        if vids:
            gallery.video_grid(vids, "fb_v")
        if imgs:
            gallery.image_grid(imgs, "fb_i", captions=True)

    return media


# ----------------------------------------------------------------- ④ caption
def _bump_caption(cap: dict) -> None:
    """Ghi caption mới vào state rồi ĐỔI KEY của ô nhập và chạy lại.

    Đổi key là cách duy nhất bắt `st.text_area` nhận giá trị mới do code sinh ra
    (xem chú thích ở `_step_caption`).
    """
    st.session_state[state.K_FB_CAPTION] = cap
    st.session_state["fb_cap_ver"] = st.session_state.get("fb_cap_ver", 0) + 1
    st.rerun()


def _step_caption(steps, media: list) -> str:
    steps.head("Nội dung bài đăng")

    mode = st.radio("Cách viết", ["Gemini tự viết", "Tự nhập"],
                    horizontal=True, key="fb_cap_mode")

    if mode == "Gemini tự viết":
        c1, c2 = st.columns(2)
        tone = c1.selectbox("Giọng điệu", list(fb_content.TONES), key="fb_tone")
        length = c2.selectbox("Độ dài", list(fb_content.LENGTHS), key="fb_len")
        notes = st.text_input(
            "Thông tin sản phẩm", key="fb_notes",
            placeholder="giá 590 baht, freeship, size S-XL",
            help="Gemini đã NHÌN thấy ảnh/video bạn chọn ở bước trên, nên ô này "
                 "để bổ sung thứ nhìn không ra: giá, size, chất liệu, khuyến "
                 "mãi. Không ghi thì caption sẽ KHÔNG nhắc tới những thứ đó — "
                 "app không cho Gemini bịa.")

        if not media:
            st.caption("Chưa chọn ảnh/video ở bước trên — Gemini sẽ viết mò. "
                       "Chọn media trước rồi hãy bấm Viết caption.")

        if st.button("Viết caption", icon=":material/auto_awesome:",
                     type="primary"):
            try:
                # Gửi CẢ video: Gemini không đọc .mp4 nên `fb_content` cắt sẵn
                # khung hình. Bỏ video ra như bản cũ thì luồng chính (Tab 3 →
                # video hoàn chỉnh → Tab 4) chẳng có hình nào để nhìn, caption
                # thành sáo rỗng.
                imgs = [p for p in media
                        if Path(p).suffix.lower() in (".png", ".jpg", ".jpeg")]
                vids = [p for p in media
                        if Path(p).suffix.lower() in (".mp4", ".mov")]
                with st.spinner("Gemini đang xem media và viết caption…"):
                    new_cap = fb_content.write_caption(
                        image_paths=imgs, video_paths=vids,
                        notes=notes, tone=tone, length=length)
                _bump_caption(new_cap)
            except Exception as e:          # noqa: BLE001
                st.error(str(e), icon=":material/error:")

    cap = st.session_state.get(state.K_FB_CAPTION) or {}

    st.markdown("**🇹🇭 Caption đăng lên Facebook**")
    # Widget đã có `key` thì Streamlit BỎ QUA tham số `value`. Muốn đổi nội dung ô
    # bằng code (Gemini vừa viết xong, vừa chèn hashtag) thì phải cấp KEY MỚI —
    # cùng cách `ui/trim.py` đổi giá trị thanh trượt. Không có bước này thì bấm
    # "Viết caption" xong ô vẫn hiện text cũ trong khi state đã có caption mới.
    ver = st.session_state.get("fb_cap_ver", 0)
    th = st.text_area("Tiếng Thái", value=cap.get("th", ""), height=190,
                      key=f"fb_cap_th_{ver}", label_visibility="collapsed")

    if cap.get("hashtags"):
        st.caption("Hashtag gợi ý: " + "  ".join(cap["hashtags"]))
        if st.button("Chèn hashtag vào caption", icon=":material/tag:"):
            cap["th"] = (th + "\n\n" + " ".join(cap["hashtags"])).strip()
            st.session_state[state.K_FB_CAPTION] = cap
            _bump_caption(cap)

    if cap.get("vi") or th:
        with st.expander("🇻🇳 Bản dịch để duyệt", icon=":material/translate:"):
            st.write(cap.get("vi") or "_Chưa có bản dịch._")
            if st.button("Dịch lại", icon=":material/refresh:", disabled=not th):
                try:
                    with st.spinner("Đang dịch…"):
                        cap["vi"] = fb_content.translate_vi(th)
                    st.session_state[state.K_FB_CAPTION] = cap
                    st.rerun()
                except Exception as e:      # noqa: BLE001
                    st.error(str(e), icon=":material/error:")

    return th


# ------------------------------------------------------- ⑤ định dạng & nút CTA
def _step_format(steps, media: list, pages: list = None) -> tuple:
    steps.head("Định dạng & nút hành động")

    label = st.radio("Định dạng", list(FORMATS), horizontal=True, key="fb_fmt")
    fmt = FORMATS[label]
    is_reels = label == "Reels (dọc 9:16)"

    # KHÔNG khoá sẵn ô này theo loại media. Bản trước khoá cứng khi có video (dựa
    # trên một lần đo thấy composer để `aria-disabled="true"`), nhưng phiên thật
    # sau đó gắn được nút cho bài Video Feed bình thường — khoá sẵn ở UI là tự
    # cắt mất tính năng. Nay để engine thử thật: gắn không được thì nó dừng và
    # báo lỗi, không đăng ra bài thiếu nút.
    key = "fb_cta_reels" if is_reels else "fb_cta"
    cta = st.checkbox(
        "Gắn nút 'Gửi tin nhắn'", value=True, key=key,
        help="Nút hành động thật hiện dưới bài — gắn được cho cả bài có video. "
             "Business Suite khoá nút thì app tự đăng lại bằng giao diện thường "
             "của facebook.com; cả hai đường đều hỏng mới thôi, và khi đó bài sẽ "
             "KHÔNG được đăng chứ không đăng thiếu nút. Bỏ tick thì app chèn link "
             "Messenger vào cuối caption.")

    # Kiểm tra điều kiện — làm ở đây, trước khi tốn công mở trình duyệt.
    problems = []
    vids = [p for p in media if Path(p).suffix.lower() in (".mp4", ".mov")]

    if label in NEEDS_VIDEO and not vids:
        problems.append("Định dạng này cần ít nhất một video.")
    if is_reels:
        if len(vids) > 1:
            problems.append("Reels chỉ đăng được MỘT video mỗi lần.")
        # Reels chỉ đăng qua Business Suite, mà composer của nó mở bằng mã asset.
        # Page nhập tay chỉ có tên thì đăng bài thường được, Reels thì không.
        no_id = [p["name"] or "Page nhập tay" for p in (pages or [])
                 if not (p.get("asset_id") or "").strip()]
        if no_id:
            problems.append(
                "Reels cần mã Page, mà các Page sau chỉ có tên: "
                + ", ".join(no_id)
                + ". Hãy điền mã Page, hoặc chuyển sang 'Video Feed (bài thường)'.")
        for v in vids[:1]:
            reason = check_reels_ready(v)
            if reason:
                problems.append(reason)

    for p in problems:
        st.warning(p, icon=":material/warning:")

    return fmt, cta, problems


# -------------------------------------------------------------------- ⑥ đăng
def _step_publish(steps, account, pages, media, caption, fmt, cta,
                  problems) -> None:
    steps.head("Đăng bài")

    reasons = []
    if not state.fb_is_logged_in(account):
        reasons.append("chưa đăng nhập Facebook")
    if not pages:
        reasons.append("chưa chọn Page")
    if not caption.strip() and not media:
        reasons.append("bài đăng đang trống")
    if problems:
        reasons.append("còn lỗi ở bước trên")

    if st.button(f"Đăng lên {len(pages)} Page" if pages else "Đăng bài",
                 type="primary", icon=":material/send:", disabled=bool(reasons)):
        _run_publish(account, pages, media, caption, fmt, cta)
    if reasons:
        common.locked("Chưa đăng được: " + ", ".join(reasons) + ".")

    posted = state.fb_posted()
    if posted:
        st.markdown("**Đã đăng trong phiên này**")
        st.dataframe(
            [{"Page": r["page"], "Lúc": r["ts"],
              "Đường đăng": ROUTE_LABELS.get(r.get("route", ""), "—"),
              "Link": r["url"] or "—"}
             for r in posted],
            width="stretch", hide_index=True,
        )


def _run_publish(account, pages, media, caption, fmt, cta) -> None:
    """Đăng tuần tự lên từng Page.

    KHÔNG song song: engine chỉ có một luồng browser. Giữa hai Page có nghỉ ngẫu
    nhiên — đăng liên tiếp trong vài giây là mẫu hành vi Facebook đánh dấu bot.
    """
    eng = state.get_fb_engine(account)

    def _worker(page):
        text = caption
        # Người dùng bỏ tick nút thật thì link Messenger trong caption là cách
        # duy nhất còn lại để người xem nhắn tin.
        #
        # CHỈ chèn khi có PAGE ID THẬT. Phần lớn Page lấy từ Business Settings
        # chỉ có `asset_id` — đó là ID nội bộ của Business, đưa vào m.me sẽ ra
        # link chết. Thà không có link còn hơn có link hỏng.
        if not cta and page.get("id"):
            text = fb_content.append_messenger_link(text, page["id"])

        # Truyền cả dict (không chỉ id) để engine đối chiếu được đúng Page trước
        # khi đăng — Business Suite có thể lẳng lặng mở Page khác.
        url = eng.post(page, text, media=media, fmt=fmt, cta=cta)
        state.fb_posted().append({
            "page": page["name"] or f"Page {page.get('asset_id')}",
            "url": url,
            # Engine có thể đã chuyển sang đường dự phòng giữa chừng — đọc SAU
            # khi `post()` xong mới ra đường thật sự đã dùng.
            "route": getattr(eng, "last_route", ""),
            "ts": time.strftime("%H:%M:%S"),
        })
        # Nghỉ sau MỖI Page trừ Page cuối — nghỉ rồi mới báo xong thì thanh tiến
        # trình đứng im vài chục giây không rõ lý do.
        if page is not pages[-1]:
            human_pause()
        return url

    _, errors = common.run_batch(
        "Đang đăng bài", pages, _worker,
        names=[p["name"] or f"Page {p.get('asset_id')}" for p in pages])

    if errors:
        st.warning(
            "Một số Page đăng không thành công. Hãy MỞ PAGE KIỂM TRA trước khi "
            "đăng lại — có trường hợp bài đã lên nhưng app không đọc được xác nhận.",
            icon=":material/warning:")
    else:
        st.success("Đã đăng xong.", icon=":material/check_circle:")


# ------------------------------------------------------------------- render
def render(_user: str = "") -> None:
    """Vẽ Tab 4. Tham số user của Flow không dùng ở đây — tài khoản Facebook
    được chọn riêng trong tab, xem docstring đầu file."""
    steps = common.Steps()

    st.warning(
        "Đăng bài Facebook bằng tự động hoá rủi ro hơn hẳn việc tạo ảnh/video: "
        "Facebook chủ động phát hiện và có thể yêu cầu xác minh hoặc khoá tài "
        "khoản. Hãy đăng chừng mực và ưu tiên đăng nhập tay trên chính máy này.",
        icon=":material/gpp_maybe:",
    )

    account = _step_account(steps)
    pages = _step_pages(steps, account)
    media = _step_media(steps)
    caption = _step_caption(steps, media)
    fmt, cta, problems = _step_format(steps, media, pages)
    _step_publish(steps, account, pages, media, caption, fmt, cta, problems)
