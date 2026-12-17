"""Tiện ích dùng chung cho các tab: lưu file upload, cache, tiến trình, tải về."""

import hashlib
import io
from pathlib import Path

import streamlit as st
from PIL import Image

import video_export
from flow_engine import BrowserGoneError, FlowCancelled, FlowError, NeedLoginError

from . import state


# --------------------------------------------------------------- Upload
def save_upload(data: bytes, prefix: str, suffix: str, *, unique: bool = False) -> str:
    """Ghi bytes upload vào outputs/_uploads/ và trả về path.

    Tên file lấy theo BĂM NỘI DUNG chứ không phải uuid ngẫu nhiên: Streamlit chạy
    lại cả script ở mỗi tương tác, dùng uuid sẽ đẻ một file mới mỗi lần tick
    checkbox (rác vô hạn + path đổi liên tục làm hỏng cache). Băm nội dung cho
    path ổn định và ghi đúng một lần.

    `unique=True` cho luồng ghép ảnh: Flow lọc @-mention THEO TÊN FILE trong thư
    viện dùng chung, nên mỗi lượt tạo bắt buộc phải có tên khác nhau.
    """
    state.UPLOADS.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(data).hexdigest()[:12]
    if unique:
        import uuid
        digest = f"{digest}_{uuid.uuid4().hex[:6]}"
    path = state.UPLOADS / f"{prefix}{digest}{suffix}"
    if not path.exists():
        path.write_bytes(data)
    return str(path)


def multiline_hint(text: str) -> None:
    """Nhắc rằng prompt nhiều dòng sẽ bị gộp lại trước khi gửi cho Flow.

    Không tự sửa chữ trong ô của người dùng — chỉ báo trước điều sẽ xảy ra. Lý do
    phải gộp nằm ở `flow_engine._flatten_prompt`: xuống dòng bị Flow hiểu là lệnh
    Gửi, gõ nguyên văn sẽ đẻ ra nhiều ảnh/video, mỗi cái chỉ có một đoạn prompt.
    """
    n = len([ln for ln in (text or "").splitlines() if ln.strip()])
    if n > 1:
        st.caption(f":material/info: Prompt đang có **{n} dòng** — app sẽ gộp "
                   "thành một dòng khi gửi đi (xuống dòng khiến Flow chạy sớm).")


# --------------------------------------------------------------- Cache
def _stamp(path: str) -> tuple:
    """Khoá cache: đổi khi file bị ghi đè, không chỉ khi đổi tên."""
    try:
        stt = Path(path).stat()
        return (path, stt.st_mtime_ns, stt.st_size)
    except OSError:
        return (path, 0, 0)


@st.cache_data(show_spinner=False, max_entries=64)
def _duration_cached(stamp: tuple) -> float:
    return video_export.total_duration([stamp[0]])


@st.cache_data(show_spinner=False, max_entries=32)
def _audio_dur_cached(stamp: tuple) -> float:
    return video_export.audio_duration(stamp[0])


def audio_duration(path: str) -> float:
    """Thời lượng file âm thanh, có cache. KHÔNG dùng `clip_duration` cho audio:
    `VideoFileClip` không mở được mp3/wav."""
    return _audio_dur_cached(_stamp(path))


def clip_duration(path: str) -> float:
    """Thời lượng THÔ của một video (giây), có cache theo (path, mtime, size).

    `video_export.total_duration` mở video bằng moviepy — không cache thì mỗi lần
    tick một checkbox là mở lại toàn bộ danh sách.
    """
    return _duration_cached(_stamp(path))


def total_duration(paths: list, trims: dict = None) -> float:
    """Tổng thời lượng sau khi áp mốc cắt.

    `trims`: dict[path] -> list các khoảng (start, end) GIỮ LẠI. Path không có
    trong dict thì tính nguyên thời lượng thô.

    Cộng bằng Python trên số đã cache nên kéo thanh trượt cắt KHÔNG mở lại file.
    """
    trims = trims or {}
    total = 0.0
    for p in paths:
        segs = trims.get(p)
        if segs:
            total += sum(max(0.0, float(e) - float(s)) for s, e in segs)
        else:
            total += clip_duration(p)
    return total


# Giới hạn số bản ghi để không ôm cả chục video trong RAM.
@st.cache_data(show_spinner=False, max_entries=8)
def _bytes_cached(stamp: tuple) -> bytes:
    return Path(stamp[0]).read_bytes()


def download_button(label: str, path: str, mime: str, *, key: str = None,
                    width="content", icon: str = None, help: str = None) -> None:
    """Nút tải về đọc file qua cache thay vì `open().read()` ở mọi rerun."""
    st.download_button(
        label, data=_bytes_cached(_stamp(path)),
        file_name=Path(path).name, mime=mime, key=key,
        width=width, icon=icon, help=help,
    )


# --------------------------------------------------------------- Ảnh
def crop_to_ratio(img_bytes: bytes, ratio) -> tuple:
    """Center-crop ảnh về đúng tỉ lệ (rộng:cao). Trả về `(bytes, đuôi_file)`.

    Vì Nano Banana lấy tỉ lệ đầu ra theo ẢNH BỐI CẢNH, ta crop ảnh bối cảnh về tỉ
    lệ mong muốn để điều khiển tỉ lệ ảnh thành phẩm.

    GIỮ NGUYÊN ĐỊNH DẠNG NGUỒN, và trả kèm đuôi file đúng với nó. Bản cũ luôn ghi
    ra PNG nhưng caller lại lưu với đuôi `.jpg`: đo được ảnh bối cảnh 195KB JPEG
    phình thành 884KB PNG (gấp 4,5 lần) và khai sai MIME khi nạp lên Flow. Ảnh
    nguồn phần lớn là JPEG chụp máy, không có lý do gì chuyển sang PNG.
    """
    if ratio is None:
        return img_bytes, suffix_of(img_bytes)
    tw, th = ratio
    im = Image.open(io.BytesIO(img_bytes))
    fmt = "PNG" if im.format == "PNG" else "JPEG"
    im = im.convert("RGB")
    w, h = im.size
    target = tw / th
    cur = w / h
    if cur > target:  # quá rộng -> cắt bớt hai bên
        new_w = int(round(h * target))
        x0 = (w - new_w) // 2
        box = (x0, 0, x0 + new_w, h)
    else:  # quá cao -> cắt bớt trên dưới
        new_h = int(round(w / target))
        y0 = (h - new_h) // 2
        box = (0, y0, w, y0 + new_h)
    out = io.BytesIO()
    if fmt == "JPEG":
        im.crop(box).save(out, format="JPEG", quality=95, subsampling=0)
    else:
        im.crop(box).save(out, format="PNG")
    return out.getvalue(), (".png" if fmt == "PNG" else ".jpg")


def suffix_of(img_bytes: bytes) -> str:
    """Đuôi file khớp với NỘI DUNG thật, không tin vào tên người dùng đặt."""
    return ".png" if img_bytes[:4] == b"\x89PNG" else ".jpg"


# --------------------------------------------------------------- Tiến trình
def run_batch(label: str, items: list, worker, names: list = None):
    """Chạy `worker(item)` lần lượt, hiện tiến trình và log từng bước.

    Một mục lỗi thì GHI NHẬN rồi chạy tiếp mục sau (giữ nguyên hành vi cũ) —
    mỗi mục tốn vài phút credit Flow, hỏng một cái không đáng bỏ cả loạt.

    Trả về `(results, errors)`; `results` được nối phẳng nếu worker trả list.
    """
    names = names or [str(i + 1) for i in range(len(items))]
    results, errors = [], []
    total = len(items)
    with st.status(f"{label} (0/{total})", expanded=True) as status:
        bar = st.progress(0.0)
        for i, (item, name) in enumerate(zip(items, names), start=1):
            status.update(label=f"{label} ({i}/{total})")
            st.write(f"⏳ **{i}/{total}** — {name} … (có thể mất vài phút)")
            try:
                out = worker(item)
                if isinstance(out, list):
                    results.extend(out)
                elif out is not None:
                    results.append(out)
                st.write(f"✅ **{i}/{total}** — xong")
            except Exception as e:  # noqa: BLE001 - hiện nguyên văn để dễ chẩn đoán
                errors.append((name, e))
                st.write(f"❌ **{i}/{total}** — {e}")
            bar.progress(i / total)
        if errors and not results:
            status.update(label=f"{label} — thất bại", state="error", expanded=True)
        elif errors:
            status.update(label=f"{label} — xong, {len(errors)} lỗi",
                          state="complete", expanded=True)
        else:
            status.update(label=f"{label} — hoàn tất", state="complete", expanded=False)
    return results, errors


def show_flow_error(e: Exception, user: str = "", count: int = 1) -> None:
    """Hiển thị lỗi từ FlowEngine theo cách dễ hiểu.

    Thứ tự nhánh QUAN TRỌNG: `FlowCancelled`, `BrowserGoneError` và
    `NeedLoginError` đều kế thừa `FlowError`, nên các nhánh con phải đứng trước
    nhánh cha.

    `count` > 1 nghĩa là cả lô cùng dính một lỗi — gộp thành MỘT khối thay vì
    lặp lại y hệt mỗi ảnh một lần.
    """
    more = f" (cả {count} mục trong lô đều lỗi này)" if count > 1 else ""

    if isinstance(e, FlowCancelled):
        # Người dùng tự bấm Dừng — đây KHÔNG phải lỗi, đừng hiện màu đỏ.
        st.info(str(e), icon=":material/stop_circle:")
    elif isinstance(e, BrowserGoneError):
        st.error(str(e) + more, icon=":material/tab_close:")
    elif isinstance(e, NeedLoginError):
        # HẠ CỜ đăng nhập. Cờ này chỉ ghi "đã bấm kiểm tra và thành công" tại một
        # thời điểm; phiên Google có thể hết hạn sau đó. Không hạ thì thanh bên
        # vẫn khoe "đã sẵn sàng" trong khi mọi lượt chạy đều báo "chưa đăng nhập"
        # — hai chỗ nói ngược nhau, người dùng không biết tin cái nào (đã gặp).
        if user:
            st.session_state[state.login_key(user)] = False
        st.error(str(e) + more, icon=":material/lock:")
    elif isinstance(e, FlowError):
        st.error(str(e) + more, icon=":material/error:")
    else:
        st.error(f"Lỗi không mong đợi: {e}{more}", icon=":material/error:")


def login_gate(user: str) -> str:
    """Trả về lý do KHÔNG được bấm nút chạy Flow, hoặc chuỗi rỗng nếu sẵn sàng."""
    if not state.is_logged_in(user):
        return "Chưa xác nhận đăng nhập Flow — làm ở thanh bên trái trước."
    return ""


def lanes_picker(key: str, n_items: int = 4) -> int:
    """Ô chọn số luồng chạy song song (1–`state.MAX_LANES`) — dùng chung Tab 1 và Tab 2.

    Mỗi tab một `key` riêng: cả hai tab được vẽ trong cùng một lượt chạy nên
    dùng chung key là lỗi trùng widget.
    """
    n = st.select_slider(
        "Số luồng chạy cùng lúc", state.PARALLEL_LANES,
        value=state.PARALLEL_DEFAULT, key=key,
        help="Mỗi luồng mở một cửa sổ Chrome riêng và tạo một mục cùng lúc với "
             "các luồng khác — nhiều luồng thì cả lô xong nhanh hơn. Gặp lỗi Flow "
             "giới hạn hoặc máy chậm thì giảm xuống. 1 = chạy lần lượt như cũ.",
    )
    if n > 1 and n_items > 1:
        st.caption(f"Sẽ chạy song song {min(n, n_items)} mục một lúc, "
                   "mỗi mục một cửa sổ Chrome.")
    return n


def locked(reason: str) -> None:
    """Nhãn giải thích vì sao nút bên trên đang bị khoá."""
    st.badge(reason, color="gray", icon=":material/lock:")


# --------------------------------------------------------------- Đánh số bước
class Steps:
    """Đánh số bước tự tăng trong MỘT tab.

    Tạo một thể hiện mới ở đầu mỗi `render()`. Trước đây Tab 3 dùng biến toàn
    cục ở cấp module — chạy được nhưng dễ vỡ, và Tab 1/Tab 2 viết cứng số nên đã
    nhảy số khi thêm mục (mục "Cài đặt" không số, "Chạy" bị đánh nhầm thành ③).
    """

    MARKS = "①②③④⑤⑥⑦⑧⑨"

    def __init__(self) -> None:
        self.n = 0

    def head(self, title: str) -> None:
        self.n += 1
        st.markdown(f"#### {self.MARKS[self.n - 1]} {title}")
