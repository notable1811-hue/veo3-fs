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


def render() -> str:
    """Vẽ sidebar, trả về tên user đang chọn."""
    if state.ASSETS.joinpath("veo3.png").exists():
        st.logo(str(state.ASSETS / "veo3.png"), size="large")

    sb = st.sidebar
    sb.subheader("VEO3 FS")
    sb.caption(f"Phiên bản {state.VERSION}")
    _license_badge(sb)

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
