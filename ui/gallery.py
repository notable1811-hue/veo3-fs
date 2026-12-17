"""Hiển thị ảnh/video: lưới card + modal phóng to.

Đây là nơi DUY NHẤT gọi `st.image`/`st.video` trong app — muốn đổi cách trình bày
thumbnail thì sửa file này, không phải đi sửa từng tab.

Trong lưới, mỗi phần tử nằm trong một CARD `st.container(border=True)`, còn
ảnh/video vẫn giữ bề rộng PIXEL cố định và được căn giữa card. Đừng đổi sang
`width="stretch"`: ảnh sản phẩm phần lớn là ảnh dọc 9:16, lấp đầy card ~310px sẽ
cho thumbnail cao tới ~500px — một hàng đã tràn khỏi khung cuộn.

`BOX_H` phải đủ chứa TRỌN một hàng card (ảnh dọc + tên file + hàng nút), nếu
không người dùng thấy một hàng bị cắt ngang và tưởng giao diện vỡ.
"""

import io
from pathlib import Path

import streamlit as st
from PIL import Image

from . import common

THUMB_W = 260      # px — ảnh trong lưới card
VIDEO_W = 280      # px — trình phát nhỏ trong lưới card
PREVIEW_W = 140    # px — hàng xem lại file vừa tải lên
FINAL_W = 520      # px — video thành phẩm (kết quả cuối, để to hơn)
BOX_H = 700        # px — chiều cao khung cuộn khi có nhiều phần tử

# 3 cột cho lưới CÓ nút: vùng nội dung thật rộng ~1050px, trừ viền + đệm của
# card còn ~318px cho mỗi ô, chia ba nút là ~103px — vừa đủ. Để 4 cột thì mỗi
# nút chỉ ~66px và nhãn vỡ thành "Tạo / lại" (đã đo được).
GRID_COLS = 3
# Lưới chọn (checkbox, KHÔNG có nút) hẹp hơn nhiều nên xếp được 5 cột.
PICK_COLS = 5


# ---- Ảnh thu nhỏ có bộ nhớ đệm ------------------------------------------------
# ĐO 03/11/2026: đưa thẳng ĐƯỜNG DẪN vào `st.image(path, width=260)` thì MỖI lượt
# rerun Streamlit lại mở file PNG gốc 1,6–1,9 MB, giải nén, thu nhỏ rồi nén lại
# thành PNG ~215 KB (32 ms/ảnh) — và một ảnh của Tab 1 còn được vẽ lại ở ô chọn
# nguồn của Tab 2 và Tab 3, nên phiên có 4 ảnh tốn ~210 ms cho riêng việc này
# (rerun 39 ms -> ~250 ms). Ở đây làm việc đó MỘT LẦN, ra JPEG ~46 KB, rồi nhớ lại.
#
# CHỈ dùng cho thumbnail. Nút "Xem" (`zoom`) vẫn đưa ảnh GỐC — đó là chỗ người
# dùng soi chất lượng thành phẩm, và ảnh gốc trong outputs/ KHÔNG bị đụng tới.
THUMB_QUALITY = 85
THUMB_CACHE_MAX = 200      # ~200 x 46 KB ~ 9 MB RAM


@st.cache_data(max_entries=THUMB_CACHE_MAX, show_spinner=False)
def _thumb_bytes(path: str, width: int, mtime_ns: int, size: int) -> bytes:
    """JPEG đã thu nhỏ đúng `width` px. `mtime_ns`/`size` chỉ để làm KHOÁ đệm.

    Khoá phải có `mtime`: xoá watermark GHI ĐÈ file tại chỗ, thiếu nó là lưới
    ảnh tiếp tục hiện bản thu nhỏ CÒN watermark dù file đã sạch.
    """
    with Image.open(path) as im:
        im.load()
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            # JPEG không có kênh trong suốt — lót nền TRẮNG, không thì vùng
            # trong suốt thành màu đen.
            rgba = im.convert("RGBA")
            flat = Image.new("RGB", rgba.size, (255, 255, 255))
            flat.paste(rgba, mask=rgba.getchannel("A"))
            im = flat
        else:
            im = im.convert("RGB")
        if im.width > width:
            im = im.resize((width, round(im.height * width / im.width)),
                           Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=THUMB_QUALITY, optimize=True)
        return buf.getvalue()


def _thumb(data, width: int):
    """Thứ đưa vào `st.image` cho thumbnail: JPEG đã đệm nếu là đường dẫn file.

    Bytes (ảnh vừa tải lên, chưa ghi đĩa) thì giữ nguyên. Lỗi gì cũng lùi về
    cách cũ — đưa thẳng đường dẫn — chứ không để một thumbnail làm vỡ cả tab.
    """
    if not isinstance(data, (str, Path)):
        return data
    try:
        st_ = Path(data).stat()
        return _thumb_bytes(str(data), width, st_.st_mtime_ns, st_.st_size)
    except Exception:       # noqa: BLE001 — thumbnail là phụ, không được làm hỏng trang
        return str(data)


def _mime(path: str) -> str:
    return "video/mp4" if path.lower().endswith(".mp4") else "image/png"


def empty_state(icon: str, title: str, hint: str = "") -> None:
    """Khối "chưa có gì" — thay cho một dòng chữ trần thả giữa trang.

    `icon` là tên Material Symbol (không kèm `:material/`).
    """
    # `horizontal_alignment` chỉ căn VỊ TRÍ phần tử; markdown mặc định rộng bằng
    # cả container nên chữ vẫn dính lề trái — phải đặt `text_alignment` riêng.
    with st.container(border=True, horizontal_alignment="center"):
        st.markdown(f"### :material/{icon}:", text_alignment="center")
        st.markdown(f"**{title}**", text_alignment="center")
        if hint:
            st.caption(hint, text_alignment="center")


# Chỉ MỘT dialog được mở trong một lượt chạy script. Vì mỗi lượt chỉ có đúng một
# nút được bấm nên gọi thẳng hàm này trong nhánh `if st.button(...)` là an toàn.
@st.dialog("Xem chi tiết", width="large")
def zoom(kind: str, path: str) -> None:
    if kind == "video":
        st.video(path, width="stretch")
    else:
        st.image(path, width="stretch")
    st.caption(Path(path).name)
    common.download_button("Tải về", path, _mime(path), key=f"zoom_dl_{path}")


def _actions(path: str, kind: str, key: str, on_remove, on_regen) -> None:
    """Hàng nút dưới mỗi thumbnail.

    Nút tải về nằm trong modal phóng to — tải là việc ít làm hơn, không đáng
    chiếm chỗ ở mọi thumbnail. Nhãn phải có chữ: nút chỉ có icon render ra không
    text lẫn aria-label.

    `on_regen` là `(path) -> str`: trả lý do KHÔNG tạo lại được (chuỗi rỗng =
    được), và tự lo phần mở hộp thoại khi được bấm.
    """
    # Dùng st.columns chứ KHÔNG dùng container(horizontal=True): container ngang
    # tự ngắt dòng kể cả khi còn thừa chỗ (đo được: ô 316px, ba nút chỉ 236px mà
    # vẫn rớt hàng). Cột thì luôn nằm cạnh nhau.
    # KHÔNG đặt icon: mỗi nút chỉ được ~64px, thêm icon là chữ vỡ thành "Xe m" /
    # "Tạ o lại". Ý nghĩa đã có trong tooltip `help`.
    acts = [("Xem", "Phóng to xem chi tiết", "zm", None)]
    if on_regen is not None:
        acts.append(("Tạo lại", "Tạo lại riêng ảnh này bằng Flow", "rg",
                     on_regen(path, check_only=True)))
    if on_remove is not None:
        acts.append(("Xoá", "Bỏ khỏi danh sách làm việc — file vẫn còn trong thư viện",
                     "rm", None))

    for col, (label, tip, pre, why) in zip(st.columns(len(acts)), acts):
        if col.button(label, key=f"{pre}_{key}", width="stretch",
                      disabled=bool(why), help=why or tip):
            if pre == "zm":
                zoom(kind, path)
            elif pre == "rg":
                on_regen(path, check_only=False)
            else:
                on_remove(path)


def _sel_key(key_prefix: str, path: str) -> str:
    """Khoá ô "Chọn" theo PATH, không theo vị trí: tạo lại xong path đổi nên ô tự
    bỏ tick, còn mục lỗi giữ nguyên tick để bấm thử lại."""
    return f"sel_{key_prefix}_{path}"


def _set_all(keys: list, value: bool) -> None:
    # Phải là callback: nó chạy TRƯỚC khi các ô được vẽ lại, gán sau đó là lỗi.
    for k in keys:
        st.session_state[k] = value


def _batch_bar(paths, key_prefix: str, noun: str, on_regen, on_batch) -> None:
    """Thanh "Chọn tất cả / Tạo lại N mục đã chọn", đặt NGOÀI khung cuộn của lưới.

    Đọc lựa chọn thẳng từ `session_state` vì thanh này vẽ TRƯỚC các ô tick.
    """
    whys = {p: on_regen(p, check_only=True) for p in paths}
    ok = [p for p in paths if not whys[p]]
    picked = [p for p in ok if st.session_state.get(_sel_key(key_prefix, p))]
    all_on = bool(ok) and len(picked) == len(ok)

    c_all, c_run = st.columns([1, 2])
    c_all.button(
        "Bỏ chọn tất cả" if all_on else "Chọn tất cả", key=f"selall_{key_prefix}",
        width="stretch", disabled=not ok, on_click=_set_all,
        args=([_sel_key(key_prefix, p) for p in ok], not all_on),
    )
    why = whys[paths[0]] if not ok else ("" if picked else
                                         f"Tick ô Chọn dưới {noun} muốn tạo lại.")
    label = f"Tạo lại {len(picked)} {noun} đã chọn" if picked else f"Tạo lại {noun} đã chọn"
    if c_run.button(label, key=f"regen_many_{key_prefix}", type="primary",
                    icon=":material/refresh:", width="stretch", disabled=bool(why),
                    help=why or "Chạy lần lượt theo đúng cài đặt cũ của từng mục."):
        on_batch(picked)


def _grid(paths, key_prefix: str, kind: str, cols: int, item_w: int,
          box_height, on_remove, on_regen, captions: bool, on_batch=None) -> None:
    if not paths:
        return
    # Một mục thì nút Tạo lại trên mục đó là đủ, ô chọn chỉ thêm rối.
    batch = on_batch is not None and on_regen is not None and len(paths) > 1
    if batch:
        _batch_bar(paths, key_prefix, "video" if kind == "video" else "ảnh",
                   on_regen, on_batch)
    # Chỉ dựng khung cuộn khi thật sự tràn một hàng — ít phần tử mà bọc khung
    # cao 520px thì thừa khoảng trắng.
    need_box = box_height is not None and len(paths) > cols
    box = st.container(border=True, height=box_height) if need_box else st.container()
    with box:
        grid = st.columns(cols)
        for i, p in enumerate(paths):
            with grid[i % cols]:
                # height="stretch" cho các card cùng hàng bằng nhau kể cả khi
                # ảnh cao thấp hoặc tên file dài ngắn khác nhau — không thì lưới
                # bị so le.
                with st.container(border=True, height="stretch",
                                  horizontal_alignment="center"):
                    if kind == "video":
                        st.video(p, width=item_w)
                    else:
                        st.image(_thumb(p, item_w), width=item_w)
                    if captions:
                        name = Path(p).name
                        st.caption(name if len(name) <= 24 else name[:21] + "…",
                                   help=name)
                    if batch:
                        why = on_regen(p, check_only=True)
                        st.checkbox("Chọn", key=_sel_key(key_prefix, p),
                                    disabled=bool(why), help=why or None)
                    _actions(p, kind, f"{key_prefix}_{i}", on_remove, on_regen)


def image_grid(paths, key_prefix: str, *, cols: int = GRID_COLS,
               box_height=BOX_H, on_remove=None, on_regen=None,
               captions: bool = False, on_batch=None) -> None:
    _grid(paths, key_prefix, "image", cols, THUMB_W, box_height,
          on_remove, on_regen, captions, on_batch)


def video_grid(paths, key_prefix: str, *, cols: int = GRID_COLS,
               box_height=BOX_H, on_remove=None, on_regen=None,
               captions: bool = True, on_batch=None) -> None:
    _grid(paths, key_prefix, "video", cols, VIDEO_W, box_height,
          on_remove, on_regen, captions, on_batch)


def preview_row(items, *, width: int = PREVIEW_W, cols: int = 6) -> None:
    """Hàng thumbnail nhỏ KHÔNG có nút — cho file vừa tải lên, chỉ để xem lại.

    `items` là list `(caption, data)` với data là bytes hoặc path.
    """
    if not items:
        return
    grid = st.columns(min(cols, max(len(items), 1)))
    for i, (caption, data) in enumerate(items):
        with grid[i % len(grid)]:
            st.image(_thumb(data, width), width=width)
            st.caption(caption)


def live_row(kind: str, paths, *, cols: int = 4) -> None:
    """Dải kết quả vừa xong trong lúc lô còn đang chạy — KHÔNG có nút.

    Cố tình không dùng `image_grid`/`video_grid`: khối này nằm trong một
    `st.fragment` tự làm mới, mà `st.dialog` (nút "Xem") không đặt được bên trong
    fragment. Lưới đầy đủ sẽ thay chỗ ngay khi lô chạy xong.
    """
    if not paths:
        return
    grid = st.columns(cols)
    for i, p in enumerate(paths):
        with grid[i % cols]:
            if kind == "video":
                st.video(p, width=PREVIEW_W * 2)
            else:
                st.image(_thumb(p, PREVIEW_W), width=PREVIEW_W)
            st.caption(Path(p).name)


def picker_grid(paths, key_prefix: str, *, cols: int = PICK_COLS,
                width: int = 160, label=None) -> list:
    """Lưới thumbnail có checkbox — trả về list path được tick.

    Dùng cho chỗ chọn ảnh nguồn (Tab 2) và ảnh phân tích (Tab 3).
    """
    chosen = []
    if not paths:
        return chosen
    grid = st.columns(cols)
    for i, p in enumerate(paths):
        with grid[i % cols]:
            st.image(_thumb(p, width), width=width)
            text = label(i, p) if label else f"Dùng ảnh {i + 1}"
            if st.checkbox(text, key=f"{key_prefix}_{i}"):
                chosen.append(p)
    return chosen


def final_video(path: str, key: str = "final") -> None:
    """Video thành phẩm — to hơn thumbnail nhưng vẫn không tràn trang."""
    st.video(path, width=FINAL_W)
    with st.container(horizontal=True, gap="small"):
        if st.button("Xem lớn", icon=":material/zoom_in:", key=f"zm_{key}"):
            zoom("video", path)
        with st.container(width="content"):
            common.download_button("Tải video hoàn chỉnh", path, "video/mp4",
                                   key=f"dl_{key}", icon=":material/download:")
