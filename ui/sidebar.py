"""Thanh bên: nhận diện sản phẩm, chọn user và đăng nhập Flow.

Đăng nhập là bước BẮT BUỘC trước mọi thao tác nên trạng thái của nó phải là thứ
nhìn thấy đầu tiên. Phần cảnh báo rủi ro nằm trong mục "Giới thiệu & lưu ý" —
vẫn đủ nội dung nhưng không còn là thứ đập vào mắt người dùng mới.
"""

import streamlit as st

from flow_engine import FlowError

from . import state


def _license_badge(sb) -> None:
    """Tình trạng bản quyền. Không hiện gì khi cổng bản quyền chưa bật.

    App đang chạy nghĩa là `launcher.py` đã cho qua rồi, nên ở đây chỉ báo tin —
    không chặn. Việc chặn nằm ở launcher, trước khi Streamlit khởi động.
    """
    try:
        import licensing
        res = licensing.check()
    except Exception:   # noqa: BLE001 - thiếu module thì coi như chưa bật
        return
    if not res["enforced"] or not res["ok"]:
        return

    left = res["days_left"]
    color = "orange" if left <= 7 else "gray"
    sb.badge(f"{res['customer']} — còn {left} ngày", color=color,
             icon=":material/workspace_premium:",
             help=f"Bản quyền có hiệu lực đến {res['expires']}")


def _flow_watch_banner(sb) -> None:
    """Kết quả lượt kiểm Flow tự động mỗi sáng (tools/flow_watch/watch.py).

    Đọc `reports/flow-watch/status.json` — file nhỏ, đọc mỗi rerun không đáng kể.
    Không có file (máy chưa cài bộ theo dõi, hay bản portable) thì không hiện gì.
    """
    import json
    try:
        st_ = json.loads((state.ROOT / "reports" / "flow-watch" / "status.json")
                         .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    kind, when = st_.get("state"), st_.get("updated", "")
    summary = (st_.get("summary_vi") or "").strip()
    if kind == "pending_review":
        sb.warning("Flow vừa thay đổi giao diện. Đã có bản sửa đang chờ duyệt — một số "
                   "chức năng có thể lỗi cho tới khi bản sửa được áp dụng.",
                   icon=":material/build:")
        if summary:
            sb.caption(summary)
    elif kind in ("broken", "watch_error"):
        sb.error("Lượt kiểm Flow sáng nay phát hiện thay đổi mà chưa sửa được — tạo "
                 "ảnh/video có thể lỗi. Báo người quản lý app.",
                 icon=":material/report:")
        if summary:
            sb.caption(summary)
    elif kind in ("need_login", "skipped"):
        sb.caption(f":material/info: Kiểm Flow tự động ({when}): {summary}")
    elif kind == "ok":
        sb.caption(f":material/verified: Đã kiểm Flow lúc {when} — bình thường.")


def render() -> str:
    """Vẽ sidebar, trả về tên user đang chọn."""
    if state.ASSETS.joinpath("veo3.png").exists():
        st.logo(str(state.ASSETS / "veo3.png"), size="large")

    sb = st.sidebar
    sb.subheader("VEO3 FS")
    sb.caption(f"Phiên bản {state.VERSION}")
    _license_badge(sb)
    _flow_watch_banner(sb)

    user = sb.selectbox(
        "Người dùng", state.USERS,
        help="Mỗi người dùng có một phiên đăng nhập Google riêng, được nhớ lại "
             "cho các lần chạy sau.",
    )

    # Trạng thái ngay dưới ô chọn user: đây là thứ quyết định có bấm được các
    # nút chạy Flow hay không.
    with sb.container(border=True):
        if state.is_logged_in(user):
            st.badge(f"{user} đã sẵn sàng", color="green",
                     icon=":material/check_circle:")
        else:
            st.badge("Chưa đăng nhập", color="orange",
                     icon=":material/warning:")
            st.caption("Làm lần lượt hai bước dưới đây.")

        if st.button("Mở & đăng nhập Flow", width="stretch",
                     icon=":material/open_in_new:"):
            try:
                state.get_engine(user).open_login()
                st.info("Cửa sổ Chrome đã mở. Đăng nhập Google, vào Flow, rồi "
                        "bấm nút kiểm tra bên dưới.", icon=":material/info:")
            except FlowError as e:
                st.error(str(e), icon=":material/error:")

        if st.button("Kiểm tra đăng nhập", width="stretch", type="primary",
                     icon=":material/verified_user:"):
            try:
                ok = state.get_engine(user).is_logged_in()
                st.session_state[state.login_key(user)] = ok
                if ok:
                    st.rerun()   # cập nhật ngay các nút đang bị khoá ở 3 tab
                else:
                    st.warning("Chưa thấy đăng nhập. Hoàn tất trong cửa sổ "
                               "Chrome rồi bấm lại.", icon=":material/warning:")
            except FlowError as e:
                st.error(str(e), icon=":material/error:")

    with sb.expander("Giới thiệu & lưu ý", icon=":material/info:"):
        st.markdown(
            "**VEO3 FS** ghép ảnh sản phẩm vào bối cảnh, biến ảnh thành video "
            "và lồng giọng đọc quảng cáo tiếng Thái."
        )
        st.caption(
            "App điều khiển trực tiếp giao diện web Google Flow thay cho bạn. "
            "Vì phụ thuộc giao diện của Google, thao tác có thể ngừng hoạt động "
            "khi Google thay đổi trang, và việc dùng ở cường độ cao có rủi ro "
            "với tài khoản. Hãy dùng chừng mực."
        )

    return user
