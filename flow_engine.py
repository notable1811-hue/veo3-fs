"""
Lõi tự động hoá Google Flow bằng Playwright.

Ý tưởng: KHÔNG gọi API. Thay vào đó mở một trình duyệt Chrome thật với "persistent
profile" riêng cho từng user (mỗi user một thư mục trong profiles/). User đăng nhập
Google + vào Flow MỘT LẦN trong cửa sổ đó; phiên đăng nhập (cookie) được Chrome tự
lưu trong thư mục profile, lần sau mở lại không phải đăng nhập nữa. Sau đó ta điều
khiển giao diện web Flow để tạo ảnh / video và tải kết quả về thư mục outputs/.

Vì sao TỰ chạy Chrome rồi KẾT NỐI qua CDP (không để Playwright tự mở)? Vì sao
chạy Playwright trong MỘT luồng riêng? — hai câu hỏi đó nay trả lời ở
`browser_common.py`, nơi giữ phần hạ tầng dùng chung với `fb_engine.py`.

Mọi selector nằm ở flow_selectors.py — sửa ở đó khi Google đổi giao diện.
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

import flow_selectors as S
from browser_common import (
    BASE_DIR,
    DEBUG_DIR,
    NAV_TIMEOUT_MS,
    OUTPUTS_DIR,
    PROFILES_DIR,
    ThreadedBrowser,
)
from browser_common import first_present as _first_present
from browser_common import first_visible as _first_visible
from browser_common import is_dead_browser_error as _is_dead_browser_error
from browser_common import kill_proc as _kill_proc
from browser_common import log as _log
from browser_common import safe_goto as _safe_goto
from browser_common import safe_name as _safe_name

# Thời gian chờ (mili-giây).
IMAGE_TIMEOUT_MS = 180_000         # chờ tạo ảnh (tối đa 3 phút)
VIDEO_TIMEOUT_MS = 600_000         # chờ tạo video (tối đa 10 phút)
POLL_INTERVAL_S = 2.0             # nhịp poll khi chờ kết quả

# Chờ ảnh hiện trong bảng chọn thành phần. ĐÃ ĐO: bình thường ~1,2 giây (kể cả
# file 864KB), nên 25 giây chỉ tốn thời gian đúng lúc thật sự hỏng.
MENTION_WAIT_MS = 25_000
# Số lượt làm lại CẢ luồng ghép ảnh khi thiếu ảnh trong bảng chọn. Xảy ra trước
# lúc bấm nút Tạo nên KHÔNG tốn thêm credit, chỉ mất ~30-40s dựng lại dự án.
MENTION_RETRIES = 2


class FlowError(Exception):
    """Lỗi có thông báo tiếng Việt thân thiện để hiển thị trên UI."""


class NeedLoginError(FlowError):
    """Ném ra khi chưa đăng nhập Flow."""


class FlowCancelled(FlowError):
    """Người dùng bấm Dừng — KHÔNG phải lỗi.

    Kế thừa `FlowError` để mọi chỗ đang `except FlowError` vẫn bắt được (không có
    lượt chạy nào lọt ra ngoài dưới dạng traceback thô), nhưng UI phải xếp nhánh
    này TRƯỚC `FlowError` và hiện dạng thông báo xám, không phải lỗi đỏ.
    """


class WrongMentionError(FlowError):
    """Câu lệnh gắn NHẦM ảnh (sai tên file hoặc sai thứ tự vai trò).

    Cố ý KHÔNG kế thừa `MentionMissingError`: lớp kia được `generate_image` tự thử
    lại, còn gắn nhầm ảnh thì phải DỪNG HẲN. Nano Banana vẫn tạo ra ảnh khi vai trò
    bị đảo — chỉ là ảnh sai — nên chạy tiếp là đốt credit lấy kết quả hỏng.
    """


class MentionMissingError(FlowError):
    """Ảnh đã nạp không có mặt trong bảng chọn thành phần khi cần gán vai trò.

    Lớp RIÊNG để `generate_image` phân biệt được "thiếu ảnh, làm lại là xong" với
    các lỗi khác. Xảy ra TRƯỚC lúc bấm nút Tạo nên làm lại KHÔNG tốn thêm credit.
    """


class BrowserGoneError(FlowError):
    """Trình duyệt Flow đã đóng/chết — engine này không dùng lại được nữa.

    Hay gặp nhất khi người dùng tự đóng cửa sổ Chrome sau lúc đăng nhập: mỗi user
    có `--user-data-dir` riêng nên đóng cửa sổ là tiến trình thoát hẳn. UI bắt
    lỗi này để tự mở trình duyệt mới (xem `ui/state.get_engine`).
    """


_BROWSER_GONE_MSG = (
    "Cửa sổ trình duyệt Flow đã đóng. Bấm 'Mở & đăng nhập Flow' ở thanh bên "
    "để mở lại, rồi chạy lại thao tác vừa rồi."
)


# Dấu câu coi là "đã kết thúc ý" khi gộp các dòng của prompt lại.
_END_PUNCT = (".", "!", "?", ",", ";", ":", "-", "—")


def _early_submit_msg(kind: str, n: int, shot) -> str:
    """Câu báo khi phát hiện Flow đã tự chạy TRƯỚC lúc app bấm nút Tạo."""
    return (
        f"Flow đã tự tạo {n} {kind} ngay trong lúc app đang gõ prompt, nghĩa là "
        "có thao tác gõ bị Flow hiểu thành lệnh Gửi. Lượt này dừng lại để không "
        "giao nhầm kết quả — hãy kiểm tra lại prompt rồi chạy lại. "
        f"Ảnh chụp lúc lỗi: {shot}"
    )


def _flatten_prompt(text: str) -> str:
    """Gộp prompt nhiều dòng về MỘT dòng trước khi gõ vào Flow.

    **Bắt buộc, không phải làm đẹp.** Playwright dịch mỗi ký tự xuống dòng trong
    `keyboard.type()` thành một cú nhấn **Enter thật**, mà Enter trong ô compose
    của Flow là LỆNH GỬI. Vì vậy prompt 3 đoạn tạo ra 3 video, mỗi cái chỉ có một
    đoạn, kèm lỗi "Bạn phải cung cấp..." vì ô khung hình bị xoá sau lần gửi đầu
    (đã gặp thật). Ký tự xuống dòng không mang nghĩa gì với model nên gộp lại là
    mất hình thức chứ không mất nội dung.

    `splitlines()` nuốt luôn cả kiểu xuống dòng của Windows lẫn Unix. Dòng nào
    chưa kết thúc bằng dấu câu thì thêm '.' để hai câu không dính vào nhau thành
    một câu vô nghĩa.
    """
    lines = [ln.strip() for ln in (text or "").splitlines()]
    lines = [ln for ln in lines if ln]
    if not lines:
        return ""
    out = []
    for ln in lines:
        if out and not out[-1].endswith(_END_PUNCT):
            out[-1] += "."
        out.append(ln)
    return " ".join(out)


def _current_img_srcs(page, min_size=0):
    """Trả về danh sách src của các <img> hiện có (lọc theo kích thước nếu cần)."""
    try:
        return page.evaluate(
            """(minSize) => [...document.querySelectorAll('img')]
                .filter(im => (im.naturalWidth||im.width||0) >= minSize)
                .map(im => im.currentSrc || im.src)
                .filter(Boolean)""",
            min_size,
        )
    except Exception:
        return []


def _current_video_srcs(page):
    """Trả về danh sách src của các <video> hiện có (kết quả video)."""
    try:
        return page.evaluate(
            """() => [...document.querySelectorAll('video')]
                .map(v => v.currentSrc || v.src
                     || ((v.querySelector('source') || {}).src) || '')
                .filter(Boolean)"""
        )
    except Exception:
        return []


def _mention_options(page) -> list:
    """Nội dung các mục đang có trong bảng chọn thành phần (@-mention).

    Dùng cho cả việc XÁC NHẬN ảnh đã vào thư viện lẫn việc ghi vào thông báo lỗi.
    Ca thật 15/08/2026: lỗi cũ chỉ nói "không thấy ảnh bc_…" mà không nói bảng
    đang có gì, nên phải mở ảnh chụp màn hình mới biết ảnh bối cảnh chưa vào.
    """
    try:
        return page.evaluate(
            """() => [...document.querySelectorAll("[role=option]")]
                .map(e => (e.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 60))
                .filter(Boolean)"""
        )
    except Exception:
        return []


def _agent_is_on(page) -> bool:
    """True nếu thanh compose đang ở CHẾ ĐỘ TÁC NHÂN (còn nút 'Hướng dẫn cho tác nhân')."""
    try:
        return page.evaluate(
            """(marker) => [...document.querySelectorAll('button')].some(b =>
                new RegExp(marker, 'i').test(
                    (b.getAttribute('aria-label') || '') + (b.innerText || '')))""",
            _label_pat(S.AGENT_ON_MARKER),
        )
    except Exception:
        return False


_OUT_LOCK = threading.Lock()


def _claim_output(stem: str, ext: str) -> Path:
    """Giữ chỗ một tên file kết quả CHƯA tồn tại (tạo file rỗng ngay trong khoá).

    Tên theo giây (`User1_vid_<giây>`) từng là đủ khi chạy tuần tự; chạy song
    song thì hai luồng xong trong cùng một giây sẽ GHI ĐÈ lên nhau và mất một
    kết quả đã trả credit. Trùng thì thêm hậu tố `_b`, `_c`…
    """
    with _OUT_LOCK:
        OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
        out = OUTPUTS_DIR / f"{stem}{ext}"
        n = 0
        while out.exists():
            n += 1
            out = OUTPUTS_DIR / f"{stem}_{chr(ord('a') + n)}{ext}"
        out.touch()
        return out


# Tải file qua menu (video, ảnh 2K) phải đi LẦN LƯỢT giữa các luồng song song.
# Playwright đặt `Browser.setDownloadBehavior` cho context mặc định của
# `connect_over_cdp` KHÔNG kèm browserContextId -> thiết lập TOÀN TRÌNH DUYỆT, kết
# nối mở sau (luồng phụ) ghi đè thư mục tải của kết nối trước. Ca thật 16/11/2026:
# chạy 2 luồng video, Chrome lưu cả hai file vào thư mục của luồng phụ, luồng kia
# đọc ra 0 byte và ghi một file .mp4 rỗng (video đã trả credit coi như mất).
# Cách chữa: trong khoá, tự đặt lại thư mục tải về `_DL_DIR` của app rồi mới bấm.
_DL_LOCK = threading.Lock()
_DL_DIR = OUTPUTS_DIR / "_dl_tmp"
_MIN_DOWNLOAD_BYTES = 10_000   # ít hơn thế thì chắc chắn không phải ảnh/video thật


class FlowEngine(ThreadedBrowser):
    """Một instance điều khiển Flow cho MỘT user.

    Vòng đời browser (mở Chrome, hàng đợi lệnh một luồng, phát hiện browser chết)
    nằm ở `ThreadedBrowser` trong `browser_common.py` — dùng chung với `FBEngine`.
    Lớp này chỉ còn phần "lái giao diện Flow".
    """

    HOME_URL = S.FLOW_URL
    GONE_MSG = _BROWSER_GONE_MSG

    def __init__(self, user_name: str, headless: bool = False, attach_to=None):
        # Giữ tên `user_name`: nó đi vào TÊN FILE kết quả (`{user}_img_…`), không
        # chỉ là tên profile.
        self.user_name = user_name
        self.last_video_quality = None
        super().__init__(user_name, headless=headless, attach_to=attach_to)

    def spawn_lane(self) -> "FlowEngine":
        """Mở một LUỒNG PHỤ để chạy song song: cửa sổ Chrome riêng, nối vào chính
        Chrome của engine này (cùng phiên đăng nhập), luồng Playwright riêng và
        dùng chung cờ huỷ. Gọi `close()` khi xong — chỉ đóng cửa sổ của nó."""
        return FlowEngine(self.user_name, headless=self.headless, attach_to=self)

    def _gone_error(self, msg: str) -> Exception:
        return BrowserGoneError(msg)

    def _launch_error(self, msg: str) -> Exception:
        return FlowError(msg)

    def _ck(self) -> None:
        """Điểm kiểm tra huỷ. Gọi trong các vòng chờ và giữa các bước dài.

        Cơ chế cờ nằm ở `ThreadedBrowser.request_cancel()` (đọc docstring ở đó để
        biết giới hạn: không cắt ngang được lời gọi Playwright đang chạy dở).
        """
        if self.cancel_requested():
            raise FlowCancelled("Đã dừng theo yêu cầu.")

    # ------------------------------------------------------------- API công khai
    def is_logged_in(self) -> bool:
        """True nếu trang Flow đang ở trạng thái đã đăng nhập.

        Tín hiệu đáng tin nhất: khi CHƯA đăng nhập, Flow tự chuyển hướng sang
        accounts.google.com; khi ĐÃ đăng nhập thì URL vẫn nằm trên tên miền Flow
        (xem `S.FLOW_HOSTS`).
        """
        def _check():
            _safe_goto(self._page, S.FLOW_URL)
            # Đợi mọi chuyển hướng (nếu có) ổn định rồi mới đọc URL cuối.
            self._page.wait_for_timeout(2_000)
            return _is_flow_logged_in(self._page.url)
        return self._submit(_check)

    def open_login(self):
        """Đưa cửa sổ về trang đăng nhập Google để user tự nhập tài khoản."""
        def _open():
            _safe_goto(self._page, S.LOGIN_URL)
            try:
                self._page.bring_to_front()
            except Exception:
                pass
            return True
        return self._submit(_open)

    def generate_image(self, prompt: str, product_img: str, context_img: str,
                       remove_wm: bool = True, aspect: str | None = None,
                       model: str = "Nano Banana 3", count: int = 1,
                       quality: str = "1K") -> list:
        """Tạo ảnh từ prompt + ảnh sản phẩm + ảnh bối cảnh. Trả về DANH SÁCH path ảnh.

        `aspect`: '1:1'/'16:9'/'9:16'/'4:3'/'3:4' (khoá của `S.ASPECT_ICON`), hoặc
        None = giữ tỉ lệ mặc định của Flow. Mặc định là None chứ KHÔNG phải '1:1':
        trước đây mặc định '1:1' nhưng tham số bị bỏ không dùng, đổi sang có tác
        dụng thật mà vẫn để '1:1' là lặng lẽ ép mọi ảnh về vuông.

        Luồng ĐÃ KIỂM CHỨNG cho ra kết quả ghép đúng (Nano Banana):
        1. "Dự án mới" -> editor (/project/...)
        2. Đóng panel "Tác nhân" (để lộ thanh prompt chính)
        3. Upload 2 ảnh vào input[type=file] -> ảnh vào thư viện dự án
        4. Gõ prompt, chèn @-mention thật của Flow tại token @sanpham / @boicanh
           (gõ "@" mở dropdown -> click đúng ảnh theo tên file) -> gán rõ vai trò
        5. Bấm nút mũi tên "arrow_forward" (Tạo) -> chờ ảnh mới -> tải về

        Mấu chốt: phải @-mention đích danh từng ảnh trong câu thì Nano Banana mới
        biết ảnh nào là sản phẩm, ảnh nào là bối cảnh (chỉ upload/đính chung -> sai).
        """
        def _gen():
            # LÀM LẠI CẢ LƯỢT TRONG DỰ ÁN MỚI KHI THIẾU ẢNH.
            #
            # Ca thật 15/08/2026: thỉnh thoảng một ảnh nạp lên không có mặt trong
            # bảng chọn thành phần, dù bước xác nhận ngay trước đó đã thấy nó. Đã
            # dành cả buổi đo mà KHÔNG tái hiện được (15+ lượt có kiểm soát đều
            # tốt): thử file thật, file 1157KB, PNG-đội-lốt-.jpg, 3 dự án liên
            # tiếp, và cả 3 kiểu đóng bảng chọn khác nhau (Escape+Backspace,
            # Escape, không mở bảng) — 9/9 đều đủ ảnh.
            #
            # Nhiều khả năng mục hiện trong bảng NGAY KHI CHỌN FILE (phía trình
            # duyệt) rồi biến mất nếu việc nạp lên máy chủ hỏng sau đó — nên
            # không phép xác nhận nào tin được tuyệt đối. Với một lỗi chập chờn
            # không tái hiện được, lưới an toàn đúng là LÀM LẠI, không phải đi dò
            # thêm selector.
            #
            # KHÔNG tốn thêm credit: lỗi này luôn xảy ra TRƯỚC lúc bấm nút Tạo.
            for attempt in range(1, MENTION_RETRIES + 1):
                try:
                    return _attempt()
                except MentionMissingError as e:
                    if attempt >= MENTION_RETRIES:
                        raise
                    _log(f"[flow] Thiếu ảnh trong bảng chọn (lượt {attempt}/"
                         f"{MENTION_RETRIES}) — làm lại trong dự án mới. {e}")

        def _attempt():
            page = self._page
            _safe_goto(page, S.FLOW_URL)
            page.wait_for_timeout(2_000)

            if not _is_flow_logged_in(page.url):
                raise NeedLoginError(
                    "Phiên đăng nhập Flow đã hết hạn. Ở thanh bên trái, bấm "
                    "'Mở & đăng nhập Flow', đăng nhập Google trong cửa sổ Chrome "
                    "vừa mở, rồi bấm 'Kiểm tra đăng nhập' và chạy lại."
                )

            # 1) Mở dự án mới -> vào editor.
            self._ck()
            self._open_new_project(page)

            # 2) Đóng panel Tác nhân để lộ thanh prompt chính.
            self._ck()
            _close_agent_panel(page)
            page.wait_for_timeout(1_000)

            # 2b) ÉP chế độ 'Hình ảnh' (chống rò rỉ chế độ 'Video' còn lại sau khi tạo
            # video), rồi đặt MODEL + TỈ LỆ KHUNG ngay trong popover, cuối cùng đóng
            # popover. Tỉ lệ đặt SAU model: đổi model làm popover vẽ lại hàng tỉ lệ.
            self._ck()
            self._ensure_media_mode(page, want_video=False)
            self._set_image_model_popover(page, model)
            self._set_image_aspect_popover(page, aspect)
            page.keyboard.press("Escape")
            page.wait_for_timeout(800)

            # 3) Upload 2 ảnh vào thư viện dự án, RỒI XÁC NHẬN cả hai đã vào.
            self._ck()
            self._upload_and_verify(page, [product_img, context_img])

            # 4) Gõ prompt + chèn @-mention đích danh 2 ảnh.
            self._ck()
            self._type_prompt_with_mentions(page, prompt, product_img, context_img)

            # 5) Bấm Tạo rồi chờ ảnh MỚI (khác tập 'before').
            # KHÔNG có chốt chặn "gửi sớm" theo kiểu luồng video ở đây: bảng chọn
            # @-mention render thumbnail của chính hai ảnh vừa upload, nên trong lúc
            # gõ prompt DOM luôn mọc thêm <img> mới — đếm ảnh sẽ báo nhầm mọi lượt.
            # Luồng video đếm <video> nên không dính (bảng chỉ hiện ảnh khung hình).
            self._ck()
            before = set(_current_img_srcs(page))
            btn = _first_visible(page, S.IMAGE_GENERATE_BUTTON, timeout_ms=8_000)
            if btn is None:
                shot = self._screenshot("image_no_button")
                raise FlowError(_ui_changed_msg("nút Tạo ảnh", shot))
            btn.click()

            srcs = self._wait_new_images(page, before, max(1, count), IMAGE_TIMEOUT_MS)
            # TỪ ĐÂY KHÔNG KIỂM CỜ HUỶ NỮA: ảnh đã tạo xong, credit đã trừ. Bỏ đi
            # để "dừng nhanh hơn vài giây" là vứt thẳng thứ vừa trả tiền. Huỷ chỉ
            # cắt phần CHỜ, không cắt phần tải về + lưu.
            stamp = int(time.time())
            base = _safe_name(self.user_name)
            out_paths = []
            for i, src in enumerate(srcs):
                if quality == "2K":
                    try:
                        data = self._download_via_menu(page, src, "2K")
                    except Exception as e:
                        self._screenshot("dl_2k_fail")
                        _log(f"[flow] Tải 2K lỗi, dùng 1K thay thế: {e}")
                        data = self._download_src(page, src, "image")
                else:
                    data = self._download_src(page, src, "image")
                suffix = "" if len(srcs) == 1 else f"_{i + 1}"
                out = _claim_output(f"{base}_img_{stamp}{suffix}", ".png")
                out.write_bytes(data)
                out_paths.append(str(out))
            return out_paths

        out_paths = self._submit(_gen)
        if remove_wm:
            # KHÔNG lưu bản `_wm.png` nữa (yêu cầu 09/11/2026: chỉ giữ bản sạch).
            # Xoá hỏng thì file vẫn là bản gốc nên không mất gì.
            # Chạy NGOÀI luồng trình duyệt: việc nặng CPU trong luồng đó làm kết
            # nối Playwright đứng im, các luồng song song khác treo (IDLE_PUMP_S).
            import watermark
            for p in out_paths:
                watermark.remove_watermark(p)  # xoá tại chỗ
        return out_paths

    def _set_image_model(self, page, model: str):
        """Chỉ đặt MODEL ảnh trong panel 'tune' rồi Lưu (không đụng tỉ lệ/số ảnh vì
        chúng không áp cho luồng ghép ảnh). Bọc lỗi mềm để không chặn việc tạo ảnh."""
        try:
            opener = _first_visible(page, S.SETTINGS_OPEN_BUTTON, timeout_ms=8_000)
            if opener is None:
                self._screenshot("no_settings_button")
                return
            opener.click()
            page.wait_for_selector("button[role='tab']", timeout=8_000)
            page.wait_for_timeout(700)

            mbtn = _first_visible(page, S.IMAGE_MODEL_BUTTON, timeout_ms=5_000)
            if mbtn is not None:
                mbtn.click()
                page.wait_for_timeout(500)
                # Neo cuối chuỗi để 'Nano Banana 2' không dính 'Nano Banana 2 Lite'.
                page.get_by_role(
                    "menuitem", name=re.compile(re.escape(model) + r"\s*$")
                ).first.click()
                page.wait_for_timeout(400)

            save = _first_visible(page, S.SETTINGS_SAVE_BUTTON, timeout_ms=5_000)
            if save is not None:
                save.click()
            page.wait_for_timeout(1_200)
        except Exception as e:
            shot = self._screenshot("set_model_error")
            _log(f"[flow] Bỏ qua đặt model (lỗi: {e}); ảnh chụp: {shot}")

    # ĐÃ XOÁ `_set_image_options` (panel 'tune'): mã chết — `generate_image` chưa
    # bao giờ gọi. Panel 'tune' là cài đặt của chế độ TÁC NHÂN, không áp cho chế
    # độ trực tiếp mà luồng ghép ảnh đang dùng. Model nay đặt bằng
    # `_set_image_model_popover`, tỉ lệ khung bằng `_set_image_aspect_popover` —
    # cả hai đều trong chip popover.

    # ------------------------------------------------- upload + xác nhận
    def _upload_files(self, page, paths) -> None:
        """Đưa file vào thư viện dự án Flow. Dùng chung cho ảnh và khung hình video.

        HAI đường, thử theo thứ tự:
        ① `input[type=file]` ẩn — đường CŨ, nhanh và chắc.
        ② **Bản Flow mới (đo 30/08/2026) KHÔNG CÒN input đó trong DOM**: bấm "Tải
          lên" là hệ điều hành mở hộp chọn file. Phải bọc cú bấm trong
          `page.expect_file_chooser()` để Playwright chặn hộp thoại đó lại — không
          bọc thì Chrome bung hộp thoại Windows và treo cả lượt chạy.

        Đây chính là chỗ làm hỏng luồng ghép ảnh sau khi Google đổi giao diện:
        `set_input_files` không có gì để nhắm nên báo "không tìm thấy ô tải ảnh".
        """
        paths = [str(p) for p in paths]
        fi = _first_present(page, S.IMAGE_UPLOAD_INPUT, timeout_ms=3_000)
        if fi is not None:
            fi.set_input_files(paths)
            return

        menu = _first_visible(page, S.MEDIA_MENU_BUTTON, timeout_ms=10_000)
        if menu is None:
            shot = self._screenshot("image_no_media_menu")
            raise FlowError(_ui_changed_msg("trình đơn thêm nội dung", shot))
        menu.click()
        page.wait_for_timeout(1_200)

        pat = _label_re(S.MEDIA_UPLOAD_ITEM, anchored=True)
        try:
            with page.expect_file_chooser(timeout=20_000) as fc:
                page.get_by_text(pat).first.click(timeout=8_000)
            fc.value.set_files(paths)
        except Exception as e:
            shot = self._screenshot("image_upload_chooser_fail")
            raise FlowError(
                "Không đưa được ảnh vào Flow qua hộp chọn file của hệ điều hành. "
                f"Chi tiết: {str(e)[:120]}. "
                f"Ảnh chụp màn hình: {shot or '(không chụp được)'}"
            )
        page.wait_for_timeout(1_500)

    def _upload_and_verify(self, page, paths, attempts: int = 2):
        """Nạp ảnh vào thư viện dự án và XÁC NHẬN từng ảnh đã vào, có nạp lại.

        Vì sao phải có (ca thật 15/08/2026): bản cũ nạp cả hai ảnh bằng một lời gọi
        rồi `wait_for_timeout(16_000)` và **coi như xong** — không kiểm gì. Có lượt
        ảnh bối cảnh không vào được thư viện, app cứ thế chạy tiếp và chỉ vỡ ở tận
        `_insert_mention` với thông báo không nói được nguyên nhân.

        ĐÃ ĐO trên phiên thật: ảnh hiện trong bảng chọn sau **~1,2 giây**, kể cả file
        864KB. Nên chờ cứng 16 giây vừa thừa ~15 giây MỖI ẢNH, vừa không cứu được
        lượt nào chậm hơn 16 giây. Nay: hỏi thẳng bảng chọn, ai vào rồi thì đi tiếp
        ngay, ai thiếu thì NẠP LẠI ảnh đó.

        Nạp lại được vì @-mention lọc theo TÊN FILE: nạp lại cùng file là cùng tên,
        không sinh ra mục trùng gây chọn nhầm.

        GIỚI HẠN — ĐỪNG TIN TUYỆT ĐỐI VÀO HÀM NÀY. Đã gặp ca nó báo đủ hai ảnh rồi
        ~17 giây sau chính bảng đó chỉ còn một. Giả thuyết hợp lý nhất: mục hiện
        trong bảng NGAY KHI CHỌN FILE (phía trình duyệt) rồi biến mất nếu việc nạp
        lên máy chủ hỏng sau đó. Vì vậy lưới an toàn thật nằm ở `generate_image`:
        gặp `MentionMissingError` thì LÀM LẠI cả lượt trong dự án mới.

        (Đã nghi cú Escape+Backspace đóng bảng ở `_wait_library` là thủ phạm xoá
        mất ảnh, và đã ĐO ĐỂ LOẠI TRỪ: 3 kiểu đóng bảng × 3 vòng, 9/9 đều đủ ảnh.
        Đừng bỏ hàm này chỉ vì nghi ngờ đó — nó tiết kiệm ~15 giây mỗi ảnh so với
        chờ mù 16 giây, và vẫn cứu được ca ảnh thật sự chưa nạp xong.)
        """
        stems = [Path(p).stem for p in paths]
        missing, opts = list(stems), []
        for attempt in range(1, attempts + 1):
            self._ck()
            todo = paths if attempt == 1 else [
                p for p in paths if Path(p).stem in missing]
            self._upload_files(page, todo)

            present, opts = self._wait_library(page, stems, timeout_ms=45_000)
            missing = [s for s in stems if s not in present]
            if not missing:
                if attempt > 1:
                    _log(f"[flow] Nạp lại lần {attempt} đã đủ ảnh.")
                return
            _log(f"[flow] Sau lần nạp {attempt}, còn THIẾU {missing}. "
                 f"Bảng đang có: {opts}")

        shot = self._screenshot("upload_missing")
        # Cùng lớp lỗi với `_insert_mention` để `generate_image` làm lại cả lượt.
        raise MentionMissingError(
            "Ảnh không vào được thư viện của Flow nên không gán được vai trò cho "
            f"model.\nThiếu: {', '.join(missing)}\n"
            f"Bảng chọn đang có: {' | '.join(opts) or '(trống)'}\n\n"
            f"Ảnh chụp màn hình: {shot or '(không chụp được)'}"
        )

    def _wait_library(self, page, stems, timeout_ms: int):
        """Mở bảng chọn thành phần, chờ tới khi đủ `stems`, rồi đóng lại sạch sẽ.

        Trả về `(tập stem đã thấy, danh sách mục đang có)`.

        Mở bảng phải gõ ký tự '@' vào ô prompt, nên khi xong BẮT BUỘC xoá ký tự đó
        đi (Escape rồi Backspace) — để sót thì `_type_prompt_with_mentions` sẽ gõ
        chồng lên một '@' thừa và mở nhầm bảng giữa câu.
        """
        pbox = _first_visible(page, S.IMAGE_PROMPT_INPUT, timeout_ms=15_000)
        if pbox is None:
            shot = self._screenshot("image_no_prompt")
            raise FlowError(_ui_changed_msg("ô nhập prompt", shot))
        pbox.click()
        page.wait_for_timeout(300)
        page.keyboard.type("@")
        try:
            page.wait_for_selector("[role='option']", timeout=15_000)
        except Exception:
            pass

        deadline = time.time() + timeout_ms / 1000
        present, opts = set(), []
        while time.time() < deadline:
            self._ck()
            opts = _mention_options(page)
            present = {s for s in stems if any(s in o for o in opts)}
            if len(present) == len(stems):
                break
            page.wait_for_timeout(1_000)

        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        page.keyboard.press("Backspace")      # xoá ký tự '@' vừa gõ để mở bảng
        page.wait_for_timeout(300)
        return present, opts

    def _type_prompt_tokens(self, page, prompt, token_to_stem, drop_tokens=()) -> list:
        """Gõ prompt vào ô contenteditable, thay mỗi token bằng @-mention thật.

        Dùng chung cho CẢ HAI luồng: ảnh (`@sanpham`/`@boicanh`) và video
        (`@batdau`/`@ketthuc`). Trả về DANH SÁCH tên file đã chèn, **theo đúng thứ
        tự xuất hiện trong câu** — caller đưa thẳng vào `_verify_prompt_chips` để
        đối chiếu. Danh sách rỗng nghĩa là prompt không có token nào.

        `drop_tokens` là các token bị XOÁ HẲN khỏi câu (vd `@ketthuc` khi lượt này
        không có khung cuối). Phải xoá chứ không được gõ nguyên chữ ra: gõ ký tự
        `@` sẽ mở bảng chọn thành phần và làm hỏng phần câu gõ sau đó.
        """
        prompt_box = _first_visible(page, S.IMAGE_PROMPT_INPUT, timeout_ms=15_000)
        if prompt_box is None:
            shot = self._screenshot("image_no_prompt")
            raise FlowError(_ui_changed_msg("ô nhập prompt", shot))
        prompt_box.click()
        page.wait_for_timeout(400)

        # BẮT BUỘC gộp về một dòng: xuống dòng = Enter = LỆNH GỬI của Flow.
        n_lines = len([ln for ln in (prompt or "").splitlines() if ln.strip()])
        prompt = _flatten_prompt(prompt)
        if n_lines > 1:
            _log(f"[flow] Prompt {n_lines} dòng -> đã gộp thành 1 dòng "
                 f"({len(prompt)} ký tự) để Flow không gửi sớm.")

        known = list(token_to_stem) + list(drop_tokens)
        if not known:
            page.keyboard.type(prompt, delay=5)
            page.wait_for_timeout(1_000)
            return False

        # Token dài đứng trước để tiền tố không nuốt mất token dài hơn.
        alt = "|".join(re.escape(t) for t in sorted(known, key=len, reverse=True))
        inserted = []
        for part in re.split(f"({alt})", prompt):
            if part in token_to_stem:
                self._insert_mention(page, token_to_stem[part])
                inserted.append(token_to_stem[part])
            elif part in drop_tokens:
                _log(f"[flow] Bỏ token '{part}' khỏi prompt (lượt này không có ảnh tương ứng).")
            elif part:
                page.keyboard.type(part, delay=5)
            page.wait_for_timeout(150)

        page.wait_for_timeout(1_000)
        return inserted

    def _type_prompt_with_mentions(self, page, prompt, product_img, context_img):
        """Prompt luồng GHÉP ẢNH: token @sanpham/@boicanh -> @-mention thật.

        Có fallback riêng cho luồng này: prompt không chứa token nào thì vẫn phải
        đính cả 2 ảnh vào cuối câu, vì không @-mention thì Nano Banana không biết
        ảnh nào là sản phẩm / ảnh nào là bối cảnh và ghép ra SAI. Luồng video
        không có fallback này — khung hình đã gán qua ô Bắt đầu/Kết thúc rồi.
        """
        inserted = self._type_prompt_tokens(page, prompt, {
            "@sanpham": Path(product_img).stem,
            "@boicanh": Path(context_img).stem,
        })
        if not inserted:
            page.keyboard.type(" ", delay=5)
            self._insert_mention(page, Path(context_img).stem)
            page.keyboard.type(" ", delay=5)
            self._insert_mention(page, Path(product_img).stem)
            page.wait_for_timeout(1_000)
            inserted = [Path(context_img).stem, Path(product_img).stem]

        # CHỐT CHẶN: đối chiếu chip thật với thứ tự mong đợi. Sai thì dừng, không
        # bấm Tạo — ghép nhầm vai trò vẫn ra ảnh, chỉ là ảnh sai.
        self._verify_prompt_chips(page, inserted)

    def _insert_mention(self, page, stem: str):
        """Chèn một @-mention: gõ '@' + TÊN FILE để lọc bảng còn đúng một mục, rồi
        chọn mục đó; chỉ bấm 'Thêm vào câu lệnh' khi chip chưa vào câu.

        Lọc theo tên là mấu chốt — xem khối chú thích trong thân hàm để biết vì sao
        cách bấm-theo-hàng cũ gây ra ca "gọi ảnh bị sai và bị ngược".
        """
        page.keyboard.type("@")
        # Chờ bảng chọn thành phần (có các option ảnh).
        try:
            page.wait_for_selector("[role='option']", timeout=8_000)
        except Exception:
            shot = self._screenshot("no_mention_picker")
            raise FlowError(
                f"Không mở được bảng @-mention cho '{stem}'. "
                f"Ảnh chụp: {shot or '(không chụp được)'}"
            )
        page.wait_for_timeout(600)

        # LỌC BẢNG BẰNG CHÍNH TÊN FILE trước khi chọn.
        #
        # Vì sao (ca thật 17/08/2026 — câu lệnh gắn nhầm ảnh, sản phẩm ↔ bối cảnh):
        # bảng mở ra hiện TOÀN BỘ thư viện dùng chung và TỰ CHỌN SẴN mục đầu tiên,
        # còn nút "Thêm vào câu lệnh" thì chèn cái ĐANG ĐƯỢC CHỌN chứ không phải
        # cái ta vừa bấm. Cú bấm hàng chỉ cần trượt một lần (bảng nạp lại, hàng
        # dịch chỗ) là nút kia lặng lẽ chèn mục đầu tiên — ra đúng triệu chứng
        # "gọi ảnh bị sai và bị ngược". Gõ tên file để bảng rút còn ĐÚNG MỘT MỤC
        # thì không còn chỗ cho nhầm lẫn.
        #
        # ĐÃ ĐO: gõ stem xong bảng còn đúng 1 mục, khớp 1 — lọc hoạt động.
        page.keyboard.type(stem, delay=8)
        filtered = True
        page.wait_for_timeout(1_200)

        opt = page.locator("[role='option']", has_text=stem).first
        deadline = time.time() + MENTION_WAIT_MS / 1000
        clicked = False
        while time.time() < deadline:
            self._ck()
            try:
                opt.wait_for(state="visible", timeout=2_000)
                opt.click()
                clicked = True
                break
            except Exception:
                # Lọc không ra gì cả -> có thể Flow bỏ tính năng lọc. Xoá phần chữ
                # vừa gõ (nếu không nó nằm lại thành text thường trong câu lệnh)
                # rồi quay về cách cũ: quét bảng đầy đủ.
                if filtered and not _mention_options(page):
                    for _ in range(len(stem)):
                        page.keyboard.press("Backspace")
                    page.wait_for_timeout(1_000)
                    filtered = False
                    _log(f"[flow] Bảng không lọc được theo tên — quay về quét cả bảng "
                         f"cho '{stem}'.")
                    continue
                page.wait_for_timeout(500)

        if not clicked:
            # LIỆT KÊ MỤC ĐANG CÓ vào chính thông báo. Bản cũ chỉ nói "không thấy
            # ảnh X" nên ca 15/08/2026 phải đi mở ảnh chụp mới biết bảng chỉ có
            # ảnh sản phẩm, còn ảnh bối cảnh chưa vào thư viện.
            opts = _mention_options(page)
            shot = self._screenshot("no_mention_option")
            # Lớp lỗi RIÊNG: `generate_image` bắt nó để làm lại cả lượt trong dự
            # án mới (chưa bấm Tạo nên không tốn credit).
            raise MentionMissingError(
                f"Không thấy ảnh '{stem}' trong bảng chọn thành phần.\n"
                f"Bảng đang có {len(opts)} mục: {' | '.join(opts) or '(trống)'}\n\n"
                "Nghĩa là ảnh này chưa vào được thư viện của Flow.\n"
                f"Ảnh chụp màn hình: {shot or '(không chụp được)'}"
            )
        page.wait_for_timeout(700)

        # Bấm 'Thêm vào câu lệnh' CHỈ KHI chip chưa thật sự vào câu.
        #
        # Kiểm bằng cách ĐỌC LẠI ô prompt, không đoán qua `is_visible()` của nút:
        # nút đó chèn cái ĐANG ĐƯỢC CHỌN trong bảng, nên bấm thừa một lần là có
        # nguy cơ chèn nhầm ảnh khác (xem giải thích ở khối lọc phía trên).
        #
        # PHẢI GHI LOG KHI BỎ QUA, ĐỪNG QUAY LẠI `except Exception: pass`.
        # Bản 1.3.1 nuốt ở đúng đây một NameError (`re` chưa import) nên cú bấm
        # KHÔNG BAO GIỜ chạy: mention không được chèn, app vẫn báo thành công, và
        # ảnh ghép ra sai trong im lặng. Một dòng log là đủ để thấy ngay.
        if stem in self._prompt_text(page):
            page.wait_for_timeout(600)
            return
        try:
            commit = page.get_by_text(
                _label_re(S.FRAME_ADD_BUTTON)).first
            if commit.is_visible():
                commit.click()
                _log(f"[flow] Đã bấm 'Thêm vào câu lệnh' để chèn '{stem}'.")
        except Exception as e:      # noqa: BLE001
            _log(f"[flow] Bỏ qua bấm 'Thêm vào câu lệnh' cho '{stem}': {e}")
        page.wait_for_timeout(1_200)

    @staticmethod
    def _prompt_text(page) -> str:
        """Chữ đang có trong ô prompt, KỂ CẢ tên file của các chip @-mention.

        Chip hiển thị chính tên file trong ô contenteditable (đã đo), nên đây là
        cách đọc ngược xem câu lệnh thật sự đang gắn ảnh nào.
        """
        try:
            box = page.locator(S.IMAGE_PROMPT_INPUT[0]).first
            return (box.inner_text() or "").replace("\xa0", " ")
        except Exception:
            return ""

    def _verify_prompt_chips(self, page, expected_stems):
        """Đối chiếu chip thật trong câu lệnh với thứ tự MONG ĐỢI. Fail-closed.

        `expected_stems` là danh sách tên file theo ĐÚNG thứ tự chúng phải xuất
        hiện trong câu. Đòi mỗi tên có mặt ĐÚNG MỘT LẦN và đúng thứ tự đó.

        Vì sao phải kiểm (ca thật 17/08/2026): Nano Banana vẫn tạo ra ảnh khi vai
        trò hai ảnh bị đảo — chỉ là ảnh SAI — nên không kiểm thì người dùng mất
        credit rồi mới phát hiện. Kiểm ở đây là TRƯỚC nút Tạo nên không tốn gì.
        """
        if not expected_stems:
            return
        txt = self._prompt_text(page)
        problems = []
        for s in expected_stems:
            n = txt.count(s)
            if n == 0:
                problems.append(f"thiếu '{s}'")
            elif n > 1:
                problems.append(f"'{s}' bị lặp {n} lần")
        if not problems:
            pos = [txt.find(s) for s in expected_stems]
            if pos != sorted(pos):
                problems.append("sai THỨ TỰ vai trò (hai ảnh bị đảo chỗ)")
        if not problems:
            return

        shot = self._screenshot("wrong_mention")
        _log(f"[flow] Câu lệnh gắn nhầm ảnh: {'; '.join(problems)}. Thực tế: {txt[:200]!r}")
        raise WrongMentionError(
            "Câu lệnh gửi cho Flow đang gắn NHẦM ảnh nên đã DỪNG trước khi tạo "
            "(nếu chạy tiếp sẽ ra ảnh sai mà vẫn mất credit).\n\n"
            f"Vấn đề: {'; '.join(problems)}\n"
            f"Thứ tự mong đợi: {' → '.join(expected_stems)}\n"
            f"Câu lệnh thực tế: {txt[:300]}\n\n"
            "Hãy chạy lại lượt này.\n"
            f"Ảnh chụp màn hình: {shot or '(không chụp được)'}"
        )

    def _add_references(self, page, *img_paths):
        """Mở picker '+' và đính các ảnh vừa upload vào câu lệnh làm reference."""
        # Bấm '+' (biểu tượng 'add' ở góc trái thanh prompt).
        if not _click_plus(page):
            shot = self._screenshot("no_plus")
            raise FlowError(_ui_changed_msg("nút '+' thêm ảnh", shot))
        # Chờ picker "Chọn thành phần" (nhận biết qua nút "Thêm vào câu lệnh").
        # Dùng hằng số đa ngôn ngữ, KHÔNG gõ thẳng chữ tiếng Việt vào đây.
        try:
            page.get_by_text(
                _label_re(S.FRAME_ADD_BUTTON)
            ).first.wait_for(state="visible", timeout=15_000)
        except Exception:
            shot = self._screenshot("no_picker")
            raise FlowError(_ui_changed_msg("bảng chọn thành phần", shot))
        page.wait_for_timeout(2_000)

        # Chọn từng ảnh vừa upload theo tiền tố tên file (bản mới nhất nằm đầu).
        for p in img_paths:
            prefix = Path(p).name[:16]
            try:
                page.get_by_text(re.compile(re.escape(prefix), re.I)).first.click()
                page.wait_for_timeout(700)
            except Exception:
                pass  # nếu không khớp tên, bỏ qua (sẽ kiểm ở bước thêm)

        # Bấm "Thêm vào câu lệnh".
        page.get_by_text(_label_re(S.FRAME_ADD_BUTTON)).first.click()
        page.wait_for_timeout(2_500)

    def _open_new_project(self, page):
        """Bấm 'Dự án mới' và chờ vào editor (/project/...)."""
        btn = _first_visible(page, S.NEW_PROJECT_BUTTON, timeout_ms=8_000)
        if btn is None:
            # Giao diện trang chủ MỚI (A/B, đo 18/12/2026): nút 'Dự án mới' chỉ hiện
            # SAU khi mở tab 'Dự án'/'Projects'. Trang chủ cũ thì không có tab này
            # nên bước này bỏ qua êm, không ảnh hưởng máy đang chạy tốt.
            tab = _first_visible(page, S.PROJECTS_TAB, timeout_ms=5_000)
            if tab is not None:
                _log("[flow] Trang chủ mới — mở tab 'Dự án' để tìm nút 'Dự án mới'.")
                tab.click()
                page.wait_for_timeout(2_000)
                btn = _first_visible(page, S.NEW_PROJECT_BUTTON, timeout_ms=10_000)
        if btn is None:
            shot = self._screenshot("no_new_project")
            raise FlowError(_ui_changed_msg("nút 'Dự án mới'", shot))
        btn.click()
        try:
            page.wait_for_url(re.compile(S.PROJECT_URL_PATTERN), timeout=30_000)
        except Exception:
            shot = self._screenshot("no_editor")
            raise FlowError(
                "Không mở được trình chỉnh sửa dự án Flow. "
                f"Ảnh chụp: {shot or '(không chụp được)'}"
            )
        page.wait_for_timeout(5_000)

    def _wait_new_image(self, page, before: set, timeout_ms: int) -> str:
        """Chờ tới khi có <img> src mới (ảnh vừa tạo) đủ lớn; trả về src."""
        deadline = time.time() + timeout_ms / 1000
        while time.time() < deadline:
            self._ck()
            for src in _current_img_srcs(page, min_size=256):
                if src and src not in before and src.startswith(("http", "blob:")):
                    return src
            self._pause(POLL_INTERVAL_S)
        shot = self._screenshot("image_timeout")
        raise FlowError(
            "Quá thời gian chờ Flow tạo ảnh (có thể hết credit, đang chậm, hoặc UI đổi). "
            f"Ảnh chụp: {shot or '(không chụp được)'}"
        )

    def _wait_new_images(self, page, before: set, n: int, timeout_ms: int) -> list:
        """Chờ thu thập tối đa 'n' ảnh MỚI (khác tập 'before'). Trả về danh sách src.

        Trả về ngay khi đủ n ảnh; nếu hết giờ mà có ít nhất 1 ảnh thì trả về số đã có
        (Flow đôi khi tạo ít hơn yêu cầu). Chỉ báo lỗi khi KHÔNG có ảnh nào.
        """
        deadline = time.time() + timeout_ms / 1000
        found = []
        seen = set()
        while time.time() < deadline:
            self._ck()
            for src in _current_img_srcs(page, min_size=256):
                if (src and src not in before and src not in seen
                        and src.startswith(("http", "blob:"))):
                    seen.add(src)
                    found.append(src)
            if len(found) >= n:
                return found[:n]
            self._pause(POLL_INTERVAL_S)
        if found:
            return found
        shot = self._screenshot("image_timeout")
        raise FlowError(
            "Quá thời gian chờ Flow tạo ảnh (có thể hết credit, đang chậm, hoặc UI đổi). "
            f"Ảnh chụp: {shot or '(không chụp được)'}"
        )

    def generate_video(self, start_frame: str, prompt: str,
                       model: str = "Omni 1.2 Flash", duration: str = "6s",
                       aspect: str = "9:16", end_frame: str | None = None,
                       remove_wm: bool = True, quality: str = "720p") -> str:
        """Tạo video image-to-video bằng chế độ KHUNG HÌNH của Flow (đã kiểm chứng).

        - start_frame: ảnh khung hình đầu (BẮT BUỘC). end_frame: khung cuối (tuỳ chọn).
        - model: một tên trong `S.VIDEO_MODELS`. Không chọn được -> FlowError, dừng
          TRƯỚC nút Tạo (không âm thầm dùng model mặc định).
        - duration: 'Ns'. Omni 1.1 Flash: 4/6/8/10s (hàng tab). Omni 1.2 Flash: 3–15s
          (thanh kéo, sai số giây -> FlowError trước nút Tạo). Model Veo: bỏ qua.
        - aspect: '9:16' / '16:9'. Số lượng cố định x1 (mỗi lần 1 video).
        - quality: '720p' (bản gốc) / '1080p' (Flow phóng to lúc tải). 1080p hỏng thì
          tự lùi về 720p; mức thật sự tải được ghi ở `self.last_video_quality`.

        Trả về path .mp4 đã lưu. Luồng: dự án mới -> đóng panel tác nhân -> TẮT chế độ
        Tác nhân -> mở popover -> Video/Khung hình -> model/tỉ lệ/thời lượng/x1 ->
        gán khung hình đầu (+cuối) -> gõ prompt -> Tạo -> chờ <video> -> tải qua src.
        """
        def _gen():
            page = self._page
            _safe_goto(page, S.FLOW_URL)
            page.wait_for_timeout(2_000)
            if not _is_flow_logged_in(page.url):
                raise NeedLoginError(
                    "Phiên đăng nhập Flow đã hết hạn. Ở thanh bên trái, bấm "
                    "'Mở & đăng nhập Flow' rồi 'Kiểm tra đăng nhập', sau đó chạy lại."
                )

            # 1) Dự án mới -> đóng panel tác nhân.
            self._ck()
            self._open_new_project(page)
            _close_agent_panel(page)
            page.wait_for_timeout(1_000)

            # 2) ÉP chế độ 'Video' (đối xứng với tạo ảnh — chống rò rỉ chế độ), rồi
            # chọn 'Khung hình' (image-to-video). Popover vẫn mở để đặt tiếp.
            self._ck()
            self._ensure_media_mode(page, want_video=True)
            self._select_tab(page, S.POPOVER_FRAMES_TAB, "tab Khung hình")
            page.wait_for_timeout(800)

            # 3) Model + tỉ lệ + (thời lượng nếu Omni Flash) + x1.
            self._ck()
            self._set_video_model(page, model)
            self._set_video_aspect(page, aspect)
            if model in S.VIDEO_DURATION_RANGE:
                self._set_duration_slider(page, duration, *S.VIDEO_DURATION_RANGE[model])
            elif model in S.VIDEO_MODELS_WITH_DURATION:
                self._set_video_duration(page, duration)
            self._select_tab(page, "x1", "x1", anchored=True, soft=True)
            page.keyboard.press("Escape")
            page.wait_for_timeout(1_000)

            # 4) Gán khung hình đầu (bắt buộc) + cuối (tuỳ chọn).
            self._ck()
            self._set_frame(page, S.FRAME_START_SLOT, start_frame)
            if end_frame:
                self._set_frame(page, S.FRAME_END_SLOT, end_frame)

            # 5) Gõ prompt chuyển động, thay @batdau/@ketthuc bằng @-mention thật.
            # Làm được vì bước 4 đã upload hai khung hình vào thư viện dự án, nên
            # bảng chọn thành phần tìm thấy chúng theo TÊN FILE.
            self._ck()
            # Chụp tập video TRƯỚC khi gõ prompt — cùng lý do như luồng ảnh.
            before = set(_current_video_srcs(page))
            n_tiles_before = len(self._video_tiles(page))
            if prompt and prompt.strip():
                tokens = {"@batdau": Path(start_frame).stem}
                drop = ()
                if end_frame:
                    tokens["@ketthuc"] = Path(end_frame).stem
                else:
                    drop = ("@ketthuc",)
                inserted = self._type_prompt_tokens(page, prompt, tokens,
                                                    drop_tokens=drop)
                # Cùng chốt chặn như luồng ghép ảnh: chip phải đúng tên, đúng thứ tự.
                self._verify_prompt_chips(page, inserted)
                # Bản Flow mới không còn thẻ <video> nên `before` luôn rỗng — đếm
                # thêm theo Ô VIDEO (cùng thước đo `_wait_video_tile` dùng). Giữ
                # phép so `<video>` cho máy còn giao diện cũ.
                grown = len(set(_current_video_srcs(page)) - before)
                grown = max(grown, len(self._video_tiles(page)) - n_tiles_before)
                if grown > 0:
                    shot = self._screenshot("video_early_submit")
                    raise FlowError(_early_submit_msg("video", grown, shot))

            # 5b) CHỐT CHẶN: không yêu cầu khung cuối thì ô Kết thúc phải TRỐNG.
            if not end_frame:
                self._ensure_end_slot_empty(page)

            # 6) Bấm Tạo -> chờ video MỚI xuất hiện. `before` đã chụp từ bước 5.
            self._ck()
            clicked = self._click_generate(page)
            try:
                # Bản Flow mới không còn thẻ <video> -> chờ theo Ô VIDEO mới.
                tile = self._wait_video_tile(page, n_tiles_before, VIDEO_TIMEOUT_MS)
            except FlowError:
                if not clicked:
                    shot = self._screenshot("video_no_generate")
                    raise FlowError(
                        "Không bấm được nút Tạo video (nút bị vô hiệu hoá suốt). "
                        "Hãy kiểm tra: khung hình đầu đã gán chưa, prompt hợp lệ, còn "
                        "credit Flow, hoặc đang có video khác chạy. "
                        f"Ảnh chụp: {shot or '(không chụp được)'}"
                    )
                raise
            # Từ đây không kiểm cờ huỷ nữa — video đã tạo xong, credit đã trừ.
            data = self._download_video_via_menu(page, tile, quality)
            if len(data) < _MIN_DOWNLOAD_BYTES:     # phòng thủ: không ghi .mp4 rỗng
                raise FlowError("Video tải về bị rỗng — mở dự án trên Flow để tải tay.")
            base = _safe_name(self.user_name)
            out = _claim_output(f"{base}_vid_{int(time.time())}", ".mp4")
            out.write_bytes(data)
            return str(out)

        out = self._submit(_gen)
        if remove_wm:
            # Xoá watermark tại chỗ; KHÔNG lưu bản `_wm.mp4` nữa (09/11/2026).
            # Xoá hỏng thì file vẫn là bản gốc nên không mất gì. Chạy NGOÀI luồng
            # trình duyệt (vài chục giây CPU) — xem ghi chú ở `generate_image`.
            import watermark
            watermark.remove_watermark_video(out)
        return out

    # --------------------------------------- chế độ media (Hình ảnh / Video)
    def _ensure_media_mode(self, page, want_video: bool):
        """Ép chế độ media của thanh compose về đúng 'Hình ảnh' hoặc 'Video'.

        QUAN TRỌNG: chế độ này TỒN TẠI DAI DẲNG trong Flow (không reset khi mở dự án
        mới). Nếu không ép, sau khi tạo video thì tạo ảnh sẽ ra... video. Vì vậy CẢ
        HAI luồng đều gọi hàm này để tự khẳng định chế độ của mình.

        Cần TẮT chế độ Tác nhân để lộ chip cài đặt. Hàm ĐỂ POPOVER MỞ để caller đặt
        tiếp (model/tỉ lệ/khung hình...) rồi tự Escape.
        """
        self._video_turn_off_agent(page)
        self._open_gen_popover(page)
        tab = S.POPOVER_VIDEO_TAB if want_video else S.POPOVER_IMAGE_TAB
        self._select_tab(page, tab, f"tab {'Video' if want_video else 'Hình ảnh'}")
        page.wait_for_timeout(800)

    def _ensure_popover_open(self, page) -> None:
        """Bảo đảm popover cài đặt đang mở trước khi bấm tỉ lệ / thời lượng / model.

        Chọn xong một menuitem model thì Flow ĐÓNG luôn popover. Các bước sau đó
        (tỉ lệ, thời lượng) chạy trên màn hình không còn hàng lựa chọn nào, và vì
        chúng đều `soft=True` nên trượt trong im lặng — chip giữ nguyên cài đặt cũ
        mà người dùng vẫn tưởng đã đặt được (đã đo: chọn 9:16 + 6s nhưng chip vẫn
        'crop_16_9 · 8 giây').
        """
        try:
            n = page.evaluate("() => document.querySelectorAll('[role=radio],[role=tab]').length")
        except Exception:
            n = 0
        if n:
            return
        try:
            self._open_gen_popover(page)
        except Exception as e:      # noqa: BLE001
            _log(f"[flow] Không mở lại được popover cài đặt: {e}")

    def _pick_model(self, page, model: str, what: str) -> None:
        """Bấm đúng mục model trong menu đang mở, không thì DỪNG kèm danh sách thật.

        Khớp phần tử có chữ ĐÚNG BẰNG tên model bên trong menuitem, không khớp theo
        tên của cả menuitem: từ 09/11/2026 Flow chèn dòng phụ "Sẽ ngừng hoạt động
        vào ngày 5 thg 12" vào chính menuitem, nên kiểu cũ "tên + khoảng trắng + hết chuỗi" trượt; còn
        khớp lỏng theo tiền tố thì "Nano Banana 2" dính nhầm "Nano Banana 2 Lite".

        CỐ Ý ném lỗi thay vì ghi log rồi chạy tiếp: bản cũ lặng lẽ dùng model mặc
        định của Flow, người dùng chọn Omni 1.1 Flash / Nano Banana 2 mà nhận model
        khác suốt nhiều ngày. Chỗ này còn trước nút Tạo nên dừng chưa tốn credit.
        """
        # So từng đoạn CHỮ TRỰC TIẾP của mọi phần tử trong menuitem, sau khi bỏ ký
        # hiệu ở đầu. Đo 09/11/2026: menu video tách "volume_up" và tên model thành
        # hai phần tử, còn menu ảnh để "🍌 Nano Banana 2.1" CHUNG một đoạn chữ — nên
        # `get_by_text(exact=True)` ăn được video mà trượt ảnh.
        found = False
        try:
            found = page.evaluate(
                r"""(m) => {
                    const norm = s => (s || '').replace(/\s+/g, ' ').trim()
                        .replace(/^[^\p{L}\p{N}]+/u, '').trim();
                    document.querySelectorAll('[data-vf-model]')
                        .forEach(e => e.removeAttribute('data-vf-model'));
                    const items = [...document.querySelectorAll('[role=menuitem]')]
                        .filter(e => e.getBoundingClientRect().width > 0);
                    for (const it of items) {
                        const hit = [it, ...it.querySelectorAll('*')].some(el =>
                            norm([...el.childNodes].filter(n => n.nodeType === 3)
                                 .map(n => n.textContent).join(' ')) === m);
                        if (hit) { it.setAttribute('data-vf-model', '1'); return true; }
                    }
                    return false;
                }""", model)
        except Exception as e:  # noqa: BLE001 — báo lỗi rõ ở dưới
            _log(f"[flow] Lỗi khi dò menu model: {e}")
        if found:
            page.locator("[data-vf-model='1']").first.click(timeout=6_000)
            page.wait_for_timeout(700)
            return
        names = []
        try:
            names = page.evaluate(
                """() => [...document.querySelectorAll('[role=menuitem]')]
                    .filter(e => e.getBoundingClientRect().width > 0)
                    .map(e => (e.innerText || '').trim().replace(/\\s+/g, ' '))""")
        except Exception:       # noqa: BLE001
            pass
        shot = self._screenshot(f"{what}_model_fail")
        page.keyboard.press("Escape")       # đóng menu, đừng để nó chắn bước sau
        raise FlowError(
            f"Flow không có model '{model}'. Model Flow đang có: "
            f"{' | '.join(names) or '(không đọc được menu)'}. Chọn model khác trong "
            f"'Cài đặt nâng cao' rồi chạy lại (chưa tốn credit). "
            f"Ảnh chụp: {shot or '(không chụp được)'}")

    def _set_image_model_popover(self, page, model: str):
        """Đặt model ẢNH qua dropdown trong chip popover (chế độ trực tiếp), rồi để
        caller Escape. Khác `_set_image_model` (panel 'tune' của tác nhân).

        Không đặt được thì ném FlowError — xem `_pick_model`."""
        # UI mới (30/08/2026): nút dropdown mang aria-label "Chọn nhóm mô hình" /
        # "Select model family", phân biệt được với CHIP dưới thanh compose.
        drop = _first_visible(page, S.MODEL_DROPDOWN, timeout_ms=6_000)
        if drop is None:
            shot = self._screenshot("img_model_popover_fail")
            raise FlowError("Không thấy nút chọn model ảnh trong Flow (có thể Flow "
                            f"đã đổi giao diện). Ảnh chụp: {shot or '(không chụp được)'}")
        drop.click()
        page.wait_for_timeout(600)
        self._pick_model(page, model, "img")

    def _set_image_aspect_popover(self, page, aspect):
        """Đặt TỈ LỆ KHUNG của ảnh bằng hàng tab trong chip popover.

        Đối xứng với `_set_video_aspect`. Bằng chứng tỉ lệ là cài đặt của CHIP chứ
        không phải của panel 'tune': chip ở chế độ ảnh hiện đúng ligature tỉ lệ
        đang chọn ("🍌 Nano Banana 2 crop_16_9 x2" — xem `S.GEN_CHIP_NAME`).

        Khớp bằng LIGATURE (`crop_16_9`, `crop_square`…) nên không dính ngôn ngữ
        tài khoản. `aspect=None` ("Giữ nguyên") thì không đụng vào gì.

        Trước đây app KHÔNG hề đặt tỉ lệ trong Flow — chỉ center-crop ảnh bối cảnh
        rồi trông cậy Nano Banana bám tỉ lệ ảnh tham chiếu, nên chọn 9:16 vẫn có
        thể ra 16:9. Nay làm cả hai: crop cho ảnh tham chiếu đúng khung, tab này
        nói thẳng tỉ lệ mong muốn cho Flow.
        """
        if not aspect:
            return
        self._ensure_popover_open(page)
        icon = S.ASPECT_ICON.get(aspect)
        if not icon:
            _log(f"[flow] Không có ligature tỉ lệ cho '{aspect}' — bỏ qua đặt tỉ lệ.")
            return
        # Bản Flow mới (đo 30/08/2026) để ligature trong một span `aria-hidden`, nên
        # TÊN của nút chỉ còn nhãn chữ ("16:9") — khớp mỗi ligature là trượt sạch.
        # Truyền CẢ HAI: ligature (UI cũ) và chính chuỗi tỉ lệ (UI mới).
        if not self._select_tab(page, (icon, aspect), f"tỉ lệ ảnh {aspect}", soft=True):
            # KHÔNG chặn luồng (ảnh vẫn tạo được, chỉ là tỉ lệ theo mặc định của
            # Flow) nhưng phải để lại dấu vết — đây đúng là triệu chứng người dùng
            # báo "chọn tỉ lệ mà ra sai".
            shot = self._screenshot("img_aspect_fail")
            _log(f"[flow] Không bấm được tab tỉ lệ '{aspect}' ({icon}) trong popover. "
                 f"Tab đang có: {self._visible_tab_names(page)}; ảnh chụp: {shot}")
            return
        page.wait_for_timeout(400)

    # ------------------------------------------------- trợ giúp cho tạo VIDEO
    def _video_turn_off_agent(self, page):
        """Tắt chế độ Tác nhân nếu đang bật (bắt buộc để hiện ô Bắt đầu/Kết thúc).

        KIỂM LẠI SAU KHI BẤM rồi mới kết luận. Bản cũ chỉ ghi một dòng log khi cú
        bấm hỏng: viên 'Tác nhân' KHÔNG có icon trong accessible name nên nhãn của
        nó chỉ là chữ, tức là chỗ dễ chết nhất vì ngôn ngữ tài khoản trong cả luồng
        video — mà hỏng ở đây thì ô Bắt đầu/Kết thúc không bao giờ hiện và người
        dùng nhận thông báo lỗi ở tận `_set_frame`, chỉ sang hướng sai.

        Chỉ ném lỗi khi chế độ Tác nhân THẬT SỰ vẫn còn bật — máy đang chạy tốt
        (không tìm thấy viên nhưng chế độ vốn đã tắt) không bị ảnh hưởng.
        """
        if not _agent_is_on(page):
            return
        try:
            page.get_by_role(
                "button", name=_label_re(S.AGENT_PILL_NAME, anchored=True)
            ).first.click()
            page.wait_for_timeout(1_500)
        except Exception as e:
            _log(f"[flow] Không bấm được viên 'Tác nhân': {e}")

        if not _agent_is_on(page):
            return
        names = self._visible_button_names(page)
        shot = self._screenshot("video_agent_still_on")
        _log(f"[flow] Vẫn ở chế độ Tác nhân sau khi bấm. Nút đang có: {names}")
        raise FlowError(
            "Không tắt được chế độ Tác nhân của Flow, nên ô khung hình "
            "Bắt đầu/Kết thúc không hiện ra.\n"
            f"Các nút đang có trên màn hình: {' | '.join(names) or '(không đọc được)'}\n\n"
            "Nếu tên nút hiện bằng thứ tiếng khác thì đây là lỗi NGÔN NGỮ, không "
            "phải Google đổi giao diện: hãy thêm biến thể nhãn vào AGENT_PILL_NAME "
            "trong flow_selectors.py, hoặc đổi ngôn ngữ tài khoản Google về tiếng Việt.\n"
            f"Ảnh chụp màn hình: {shot or '(không chụp được)'}"
        )

    @staticmethod
    def _visible_button_names(page) -> list:
        """Tên mọi nút đang hiện — đối xứng `_visible_tab_names`, để thông báo lỗi
        ở luồng video tự chẩn đoán được chuyện ngôn ngữ."""
        try:
            return page.evaluate(
                """() => [...document.querySelectorAll('button, [role=button]')]
                    .filter(e => e.getBoundingClientRect().width > 0)
                    .map(e => ((e.getAttribute('aria-label') || e.innerText || '')
                        .trim().replace(/\\s+/g, ' ')))
                    .filter(Boolean)
                    .slice(0, 40)"""
            )
        except Exception:
            return []

    @staticmethod
    def _visible_short_texts(page) -> list:
        """Các nhãn NGẮN đang hiện trên màn hình (≤ 24 ký tự, đã khử trùng lặp).

        Ô khung hình Bắt đầu/Kết thúc không phải button lẫn tab — nó là chữ hiển
        thị — nên `_visible_button_names`/`_visible_tab_names` không thấy. Lọc theo
        độ dài để bỏ mấy khối văn bản dài, giữ lại đúng loại nhãn đang cần đối chiếu.
        """
        try:
            return page.evaluate(
                """() => {
                    const out = [];
                    for (const e of document.querySelectorAll(
                            'span, div, p, button, [role=button]')) {
                        if (e.children.length) continue;      // chỉ lấy nút lá
                        const r = e.getBoundingClientRect();
                        if (r.width <= 0 || r.height <= 0) continue;
                        const t = (e.innerText || '').trim().replace(/\\s+/g, ' ');
                        if (t && t.length <= 24 && !out.includes(t)) out.push(t);
                    }
                    return out.slice(0, 40);
                }"""
            )
        except Exception:
            return []

    def _open_gen_popover(self, page):
        """Bấm chip cài đặt generation trên thanh compose để mở popover chọn media.

        HAI đường, vì Flow đổi UI (đo 30/08/2026):
        ① theo TÊN nút — đường cũ, còn đúng ở máy chưa lên bản mới;
        ② theo CHỮ trong nút — bản mới gắn `aria-label="Điều kiện kích hoạt cài đặt"`,
          mà aria-label ĐÈ LÊN chữ khi tính tên nút, nên đường ① trượt sạch.
        """
        try:
            page.get_by_role("button", name=re.compile(S.GEN_CHIP_NAME)).first.click(timeout=4_000)
            page.wait_for_timeout(1_200)
            return
        except Exception:
            pass
        chip = _first_visible(page, S.GEN_CHIP_TEXT, timeout_ms=8_000)
        if chip is None:
            shot = self._screenshot("video_no_chip")
            raise FlowError(_ui_changed_msg("chip cài đặt video", shot))
        chip.click()
        page.wait_for_timeout(1_200)

    def _select_tab(self, page, name_sub, what, anchored=False, soft=False) -> bool:
        """Click một role=tab. `name_sub` là nhãn hoặc TUPLE nhiều biến thể ngôn
        ngữ (xem `_label_pat`). soft=True: bỏ qua nếu lỗi.

        Trả về True nếu bấm được. Nhánh soft dùng giá trị này để GHI LOG thay vì
        im lặng — một tỉ lệ khung không đặt được mà không để lại dấu vết là đúng
        kiểu hỏng âm thầm đã tốn công dò ở luồng ảnh.
        """
        pat = _label_re(name_sub, anchored=anchored)
        # Bản Flow mới (đo 30/08/2026) đổi các lựa chọn trong popover từ `role=tab`
        # sang `role=radio` (Hình ảnh/Video, tỉ lệ khung, x1/x2/x3). Thử cả hai vai
        # trò: máy nào còn UI cũ vẫn chạy, máy lên bản mới cũng chạy.
        for role in ("tab", "radio"):
            try:
                page.get_by_role(role, name=pat).first.click(timeout=4_000)
                return True
            except Exception:
                continue

        if soft:
            return False
        # LIỆT KÊ TAB THẬT SỰ CÓ TRÊN MÀN HÌNH vào cả log lẫn thông báo lỗi.
        # Bản cũ chỉ nói "nhiều khả năng Google đã đổi UI" — câu đó đã dẫn sai
        # hướng suốt một tuần cho một ca thật ra chỉ là tài khoản để tiếng Anh.
        found = self._visible_tab_names(page)
        shot = self._screenshot("video_no_tab")
        _log(f"[flow] Không thấy {what}. Tab đang có: {found}")
        raise FlowError(
            f"Không tìm thấy {what} trên giao diện Flow.\n"
            f"Các tab đang có trên màn hình: {' | '.join(found) or '(không đọc được)'}\n\n"
            "Nếu tên tab hiện bằng thứ tiếng khác thì đây là lỗi NGÔN NGỮ, không "
            "phải Google đổi giao diện: hãy thêm biến thể nhãn vào "
            "flow_selectors.py, hoặc đổi ngôn ngữ tài khoản Google về tiếng Việt.\n"
            f"Ảnh chụp màn hình: {shot or '(không chụp được)'}"
        )

    @staticmethod
    def _visible_tab_names(page) -> list:
        """Tên mọi role=tab đang hiện — để thông báo lỗi tự chẩn đoán được."""
        try:
            return page.evaluate(
                """() => [...document.querySelectorAll('[role=tab],[role=radio]')]
                    .filter(e => e.getBoundingClientRect().width > 0)
                    .map(e => ((e.getAttribute('aria-label') || e.innerText || '')
                        .trim().replace(/\\s+/g, ' ')))
                    .filter(Boolean)"""
            )
        except Exception:
            return []

    def _set_video_model(self, page, model: str):
        """Mở dropdown model video rồi chọn đúng model; không được thì FlowError
        (xem `_pick_model`)."""
        # UI cũ khớp theo tên nút ('Omni Flash'/'Veo 3.1'); UI mới (30/08/2026)
        # gắn aria-label "Chọn nhóm mô hình" đè lên chữ nên phải dò như luồng ảnh.
        try:
            page.get_by_role(
                "button", name=re.compile(S.VIDEO_MODEL_DROPDOWN_NAME)
            ).first.click(timeout=4_000)
        except Exception:       # noqa: BLE001 — thử đường aria-label bên dưới
            drop = _first_visible(page, S.MODEL_DROPDOWN, timeout_ms=6_000)
            if drop is None:
                shot = self._screenshot("video_model_fail")
                raise FlowError("Không thấy nút chọn model video trong Flow (có thể "
                                "Flow đã đổi giao diện). "
                                f"Ảnh chụp: {shot or '(không chụp được)'}")
            drop.click()
        page.wait_for_timeout(700)
        self._pick_model(page, model, "video")

    def _set_video_aspect(self, page, aspect: str):
        self._ensure_popover_open(page)
        self._select_tab(page, aspect, f"tỉ lệ {aspect}", soft=True)
        page.wait_for_timeout(400)

    def _set_video_duration(self, page, duration: str):
        """Đặt thời lượng. UI cũ ghi '8s', UI mới (30/08/2026) ghi '8 giây' /
        '8 seconds' — khớp cả ba dạng, nếu không thì lượt nào cũng rơi về mặc định
        mà chẳng ai hay (đúng kiểu hỏng âm thầm đã gặp ở log ngày 28/08)."""
        self._ensure_popover_open(page)
        n = re.sub(r"[^0-9]", "", duration or "")
        variants = (duration,) if not n else (duration, f"{n} giây", f"{n} seconds", f"{n}s")
        self._select_tab(page, variants, f"thời lượng {duration}",
                         anchored=True, soft=True)
        page.wait_for_timeout(400)

    def _set_duration_slider(self, page, duration: str, lo: int, hi: int):
        """Đặt thanh kéo 'Độ dài' (Omni 1.2 Flash, 3–15 giây).

        ĐO 09/11/2026: <input type=range aria-label="Độ dài"> min=0 max=12, value =
        giây - lo. Kéo bằng BÀN PHÍM (Home rồi ArrowRight n lần) để React nhận sự
        kiện thật, rồi đọc lại value. Không đặt được -> FlowError (chưa bấm Tạo, chưa
        tốn credit) thay vì âm thầm tạo video sai độ dài.
        """
        self._ensure_popover_open(page)
        n = int(re.sub(r"[^0-9]", "", duration or "") or lo)
        n = max(lo, min(hi, n))
        slider = None
        for name in S.VIDEO_DURATION_SLIDER:
            loc = page.locator(f'input[type=range][aria-label="{name}"]')
            if loc.count() and loc.first.is_visible():
                slider = loc.first
                break
        if slider is None:
            loc = page.locator("input[type=range]")
            if loc.count() == 1 and loc.first.is_visible():
                slider = loc.first
        if slider is None:
            shot = self._screenshot("video_duration_fail")
            page.keyboard.press("Escape")
            raise FlowError(
                f"Không thấy thanh kéo 'Độ dài' để đặt {n} giây. Chưa bấm Tạo (chưa tốn "
                f"credit). Ảnh chụp: {shot or '(không chụp được)'}")
        mn = int(slider.get_attribute("min") or 0)
        target = mn + (n - lo)
        slider.focus()
        page.keyboard.press("Home")
        for _ in range(n - lo):
            page.keyboard.press("ArrowRight")
        page.wait_for_timeout(300)
        got = slider.input_value()
        if got != str(target):
            shot = self._screenshot("video_duration_fail")
            page.keyboard.press("Escape")
            raise FlowError(
                f"Đặt độ dài {n} giây không được (thanh kéo đang ở {got}, cần {target}). "
                f"Chưa bấm Tạo (chưa tốn credit). Ảnh chụp: {shot or '(không chụp được)'}")
        _log(f"[flow] Độ dài video: {n} giây (thanh kéo = {got}).")

    @staticmethod
    def _frame_thumb_buttons(page) -> list:
        """Các nút XOÁ trên thumbnail khung hình ở thanh compose, sắp theo trái→phải.

        ĐÃ ĐO (15/08/2026): mỗi ô khung hình đã có ảnh thì hiện một thumbnail 50×50
        kèm nút xoá mang ligature `cancel`. Ô Bắt đầu ở bên trái, ô Kết thúc bên
        phải, giữa hai ô là nút `swap_horiz`. Vậy:
            1 nút  -> chỉ có khung Bắt đầu
            2 nút  -> có cả khung Kết thúc

        Khớp bằng LIGATURE `cancel` nên không dính ngôn ngữ tài khoản. Lọc thêm
        theo kích thước và nửa dưới màn hình để không vớ phải nút `cancel` khác.
        """
        try:
            return page.evaluate(
                """() => [...document.querySelectorAll('button, [role=button]')]
                    .map(e => ({r: e.getBoundingClientRect(),
                                n: (e.getAttribute('aria-label') || e.innerText || '').trim()}))
                    .filter(o => /cancel/i.test(o.n)
                                 && o.r.width >= 36 && o.r.width <= 72
                                 && o.r.height >= 36 && o.r.height <= 72
                                 && o.r.y > window.innerHeight * 0.5)
                    .map(o => ({name: o.n.replace(/\\s+/g, ' '),
                                x: Math.round(o.r.x), y: Math.round(o.r.y)}))
                    .sort((a, b) => a.x - b.x)"""
            )
        except Exception:
            return []

    def _ensure_end_slot_empty(self, page, tries: int = 2):
        """Gỡ ảnh bị nhét nhầm vào ô khung hình KẾT THÚC. Chỉ gọi khi KHÔNG yêu
        cầu khung cuối.

        VÌ SAO CẦN (ca thật 15/08/2026): ở chế độ Khung hình, gõ `@` để chèn
        @-mention mở đúng cái bảng mà Flow dùng để GÁN ảnh vào ô Bắt đầu/Kết thúc.
        Hệ quả đo được: prompt có `@batdau` thì sau khi gõ xong, ô Kết thúc **tự
        nhận ảnh khung đầu** — và Flow gắn ngay nhãn `error` lên thumbnail đó
        (accessible name thành 'error cancel cancel'). Bấm Tạo lúc này chắc chắn
        ra "Rất tiếc, đã xảy ra lỗi", mất cả credit lẫn vài phút chờ.

        Đối chứng đã đo: prompt KHÔNG có token thì số thumbnail không đổi (3→3),
        có token thì 3→4. Nguồn gốc đã chặn ở `ui/tab_video.py` (prompt mặc định
        bỏ token); hàm này chặn nốt đường người dùng tự gõ.

        FAIL-CLOSED: gỡ không được thì NÉM LỖI, không bấm Tạo — cả cái chốt này
        sinh ra là để khỏi đốt credit vào lượt chắc chắn hỏng.
        """
        for attempt in range(1, tries + 1):
            btns = self._frame_thumb_buttons(page)
            if len(btns) <= 1:
                if attempt > 1:
                    _log("[flow] Đã gỡ ảnh thừa khỏi ô khung hình Kết thúc.")
                return
            extra = btns[-1]        # ô bên PHẢI là Kết thúc
            _log(f"[flow] Ô Kết thúc bị nhét ảnh ngoài ý muốn ({extra['name']!r}) "
                 f"— đang gỡ (lượt {attempt}/{tries}).")
            try:
                # Bấm bằng JS ngay tại toạ độ đã đo: nút xoá nằm đè lên thumbnail
                # nên `locator.click()` dễ bị chính thumbnail chắn mất.
                page.evaluate(
                    """([x, y]) => {
                        const el = document.elementFromPoint(x + 8, y + 8);
                        if (el) el.click();
                    }""",
                    [extra["x"], extra["y"]],
                )
            except Exception as e:      # noqa: BLE001
                _log(f"[flow] Không bấm được nút gỡ khung hình: {e}")
            page.wait_for_timeout(1_500)

        shot = self._screenshot("end_slot_stuck")
        raise FlowError(
            "Ô khung hình 'Kết thúc' đang có một ảnh không mong muốn mà app gỡ "
            "không được, nên đã DỪNG trước khi tạo (video chắc chắn sẽ lỗi).\n\n"
            "Thường gặp khi prompt có `@batdau`/`@ketthuc` mà không tải khung hình "
            "kết thúc. Hãy bỏ hai từ khoá đó khỏi prompt, hoặc tải thêm khung hình "
            "kết thúc rồi chạy lại.\n"
            f"Ảnh chụp màn hình: {shot or '(không chụp được)'}"
        )

    @staticmethod
    def _wait_no_overlay(page, timeout_ms: int = 6_000) -> None:
        """Chờ lớp phủ của popover tan hết. Không tan thì Escape thêm một nhát."""
        import time as _t
        deadline = _t.time() + timeout_ms / 1000
        while _t.time() < deadline:
            try:
                n = page.evaluate(
                    "() => document.querySelectorAll('.cdk-overlay-backdrop').length")
            except Exception:
                return
            if not n:
                return
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            page.wait_for_timeout(500)

    def _set_frame(self, page, slot_label: str, image_path: str):
        """Gán 1 ảnh vào ô 'Bắt đầu'/'Kết thúc': mở picker -> upload -> chọn dòng ảnh.

        (Đã kiểm chứng) bấm vào DÒNG ảnh vừa upload là tự gán vào ô và đóng picker;
        nút 'Thêm vào câu lệnh' chỉ là fallback nếu picker chưa tự đóng.
        """
        stem = Path(image_path).stem
        # Popover cài đặt để lại một lớp phủ (cdk-overlay-backdrop) nuốt hết cú
        # bấm; Escape xong phải ĐỢI nó tan, không thì click treo tới 30 giây rồi
        # báo lỗi vu vơ (đã gặp khi dò UI mới).
        self._wait_no_overlay(page)

        # NẠP ẢNH TRƯỚC KHI MỞ PICKER. Bản Flow mới (đo 30/08/2026) đổi picker
        # khung hình thành bảng "Chọn một hình ảnh khung" CHỈ liệt kê thành phần
        # đã có trong dự án — không còn nút tải lên bên trong. Mở bảng rồi mới nạp
        # thì nút "thêm nội dung" nằm sau lớp phủ, cú bấm treo 60 giây rồi chết.
        self._upload_files(page, [image_path])
        page.wait_for_timeout(2_500)
        self._wait_no_overlay(page)

        # slot_label là TUPLE nhiều biến thể ngôn ngữ -> khớp bằng regex, không
        # dùng exact=True với một chuỗi cứng.
        label_txt = slot_label if isinstance(slot_label, str) else "/".join(slot_label)
        # HAI ĐƯỜNG DÒ, vì hai ngôn ngữ dựng ô này khác nhau (đo 10/09/2026):
        #   • tiếng Việt — ô là CHỮ HIỂN THỊ "Bắt đầu"/"Kết thúc" -> get_by_text;
        #   • tiếng Anh  — ô là BUTTON có accessible name "Start"/"End" và KHÔNG
        #     có chữ hiển thị nào, nên `get_by_text` khớp 0 phần tử.
        # Thiếu đường thứ hai là tài khoản tiếng Anh chết ở đây với thông báo
        # "không tìm thấy ô khung hình" dù ô vẫn nằm sờ sờ trên màn hình.
        pat = _label_re(slot_label, anchored=True)
        try:
            try:
                page.get_by_text(pat).first.click(timeout=6_000)
            except Exception:
                page.get_by_role("button", name=pat).first.click(timeout=6_000)
        except Exception:
            # Thông báo TỰ CHẨN ĐOÁN, cùng khuôn với `_select_tab`. Nhãn ô khung
            # hình là CHỮ HIỂN THỊ (không có ligature icon) nên đây là một trong
            # hai chỗ dễ chết vì ngôn ngữ tài khoản nhất của luồng video — báo
            # "Google đã đổi UI" ở đây là chỉ sai hướng, đã từng tốn một tuần.
            found = self._visible_short_texts(page)
            shot = self._screenshot("video_no_slot")
            _log(f"[flow] Không thấy ô khung hình '{label_txt}'. Chữ đang có: {found}")
            raise FlowError(
                f"Không tìm thấy ô khung hình '{label_txt}' trên giao diện Flow.\n"
                f"Các nhãn ngắn đang có trên màn hình: "
                f"{' | '.join(found) or '(không đọc được)'}\n\n"
                "Nếu chúng hiện bằng thứ tiếng khác thì đây là lỗi NGÔN NGỮ, không "
                "phải Google đổi giao diện: hãy thêm biến thể nhãn vào "
                "FRAME_START_SLOT/FRAME_END_SLOT trong flow_selectors.py, hoặc đổi "
                "ngôn ngữ tài khoản Google về tiếng Việt.\n"
                f"Ảnh chụp màn hình: {shot or '(không chụp được)'}"
            )
        page.wait_for_timeout(1_800)

        # Ảnh đã nạp ở trên; giờ chỉ chờ dòng của nó hiện trong bảng.
        # Chờ upload xong: dòng ảnh (theo tên file) hiện ra rồi bấm để gán.
        # Chờ theo NHỊP NGẮN có kiểm cờ huỷ, thay vì một lời gọi chặn 60 giây —
        # nếu không, bấm Dừng đúng lúc này sẽ đứng im cả phút.
        row = page.get_by_text(re.compile(re.escape(stem[:20]), re.I)).first
        row_deadline = time.time() + 60
        while True:
            self._ck()
            try:
                row.wait_for(state="visible", timeout=2_000)
                break
            except Exception:
                if time.time() >= row_deadline:
                    shot = self._screenshot("video_frame_upload_timeout")
                    raise FlowError(
                        f"Quá thời gian chờ tải khung hình '{label_txt}'. Ảnh chụp: {shot}"
                    )
        page.wait_for_timeout(1_500)
        try:
            row.click()
        except Exception:
            pass
        page.wait_for_timeout(1_200)
        # Fallback nếu picker chưa tự đóng.
        try:
            add = page.get_by_role(
                "button", name=_label_re(S.FRAME_ADD_BUTTON)).first
            if add.is_visible():
                add.click()
        except Exception:
            pass
        page.wait_for_timeout(2_000)

    def _click_generate(self, page, wait_enabled_s: int = 30) -> bool:
        """Bấm nút 'Tạo' (arrow_forward) chống treo.

        Vấn đề: nút 'Tạo' của thanh compose chỉ BẬT khi input hợp lệ, và NGAY sau khi
        submit lại chuyển aria-disabled=true + detach (đang render). `Locator.click()`
        thường của Playwright sẽ chờ 'enabled & stable' + hậu-điều-hướng -> TREO 60s dù
        generation đã chạy. Ngoài ra có thể có nhiều nút arrow_forward (nút agent đang
        disabled) khiến `.first` trúng nút sai.

        Cách làm: chờ tới khi có nút arrow_forward ĐANG BẬT (không aria-disabled) rồi
        click bằng JS (không qua actionability, không chờ hậu sự). Trả True nếu đã bấm.
        """
        deadline = time.time() + wait_enabled_s
        sel = "button:has-text('arrow_forward'):not([aria-disabled='true'])"
        while time.time() < deadline:
            self._ck()
            loc = page.locator(sel).first
            try:
                if loc.count() > 0:
                    loc.evaluate("el => el.click()")  # JS click: không treo hậu sự
                    return True
            except Exception:
                pass
            self._pause(0.5)
        self._screenshot("video_generate_disabled")
        return False

    def _wait_new_video(self, page, before: set, timeout_ms: int) -> str:
        """Chờ tới khi có <video> src MỚI và ĐÃ HOÀN TẤT. Trả về src.

        Lúc Flow đang render, một <video> có thể xuất hiện với src blob/preview tạm
        chưa tải được. Ta ưu tiên URL http (bản final `…/media…Redirect?name=…`) và
        yêu cầu src GIỮ NGUYÊN qua ≥2 vòng poll mới coi là xong -> tránh bắt src dở.
        """
        deadline = time.time() + timeout_ms / 1000
        stable_src = None
        stable_count = 0
        last_blob = None
        while time.time() < deadline:
            self._ck()
            new_srcs = [s for s in _current_video_srcs(page)
                        if s and s not in before]
            http = [s for s in new_srcs if s.startswith("http")]
            for s in new_srcs:
                if s.startswith("blob:"):
                    last_blob = s
            cand = None
            for s in http:  # ưu tiên URL media (tải được bằng request.get)
                if "getMediaUrlRedirect" in s or "/media" in s:
                    cand = s
                    break
            if cand is None and http:
                cand = http[0]
            if cand:
                if cand == stable_src:
                    stable_count += 1
                else:
                    stable_src, stable_count = cand, 1
                if stable_count >= 2:  # ổn định qua 2 vòng -> đã final
                    return cand
            self._pause(POLL_INTERVAL_S)
        # Hết giờ: vẫn ưu tiên src http đã thấy; cuối cùng mới tới blob.
        if stable_src:
            return stable_src
        if last_blob:
            return last_blob
        shot = self._screenshot("video_timeout")
        raise FlowError(
            "Quá thời gian chờ Flow tạo video (có thể hết credit, đang chậm, hoặc UI đổi). "
            f"Ảnh chụp: {shot or '(không chụp được)'}"
        )

    def _download_video(self, page, src: str, attempts: int = 6,
                        delay_s: float = 3.0) -> bytes:
        """Tải video, THỬ LẠI vài lần vì bản final có thể chưa sẵn ngay sau khi <video>
        xuất hiện (request.get trả lỗi/độ dài bất thường). Chụp màn hình nếu thất bại."""
        last = None
        for i in range(attempts):
            try:
                data = self._download_src(page, src, "video")
                if data and len(data) > 1_000:  # video hợp lệ tối thiểu
                    return data
                last = FlowError(
                    f"Dữ liệu video bất thường ({len(data) if data else 0} bytes)"
                )
            except Exception as e:
                last = e
            page.wait_for_timeout(int(delay_s * 1_000))
            # Cập nhật src mới nhất (Flow có thể đổi sang URL final).
            for s in _current_video_srcs(page):
                if s and s.startswith("http") and (
                        "getMediaUrlRedirect" in s or "/media" in s):
                    src = s
                    break
        shot = self._screenshot("video_download_fail")
        raise FlowError(
            f"Tải video thất bại sau {attempts} lần thử ({last}). "
            f"Ảnh chụp: {shot or '(không chụp được)'}"
        )

    # ------------------------------------------------------ tiện ích trong luồng
    def _wait_result(self, selectors, timeout_ms, kind):
        """Chờ (poll) phần tử kết quả xuất hiện. Chạy trong luồng nền."""
        deadline = time.time() + timeout_ms / 1000
        while time.time() < deadline:
            loc = _first_visible(self._page, selectors, timeout_ms=2_000)
            if loc is not None:
                return loc
            self._pause(POLL_INTERVAL_S)
        shot = self._screenshot(f"{kind}_timeout")
        raise FlowError(
            f"Quá thời gian chờ tạo {kind}. Có thể Flow đang chậm, hết credit, "
            f"hoặc giao diện đã đổi. Ảnh chụp lỗi: {shot or '(không chụp được)'}"
        )

    def _download_media(self, locator, kind):
        """Lấy dữ liệu media từ locator (img/video) qua src. Chạy trong luồng nền."""
        page = self._page
        # Lấy src: img -> src; video -> src của chính nó hoặc <source> con.
        src = None
        try:
            tag = locator.evaluate("el => el.tagName.toLowerCase()")
        except Exception:
            tag = ""
        try:
            if tag == "video":
                src = locator.get_attribute("src")
                if not src:
                    src = locator.locator("source").first.get_attribute("src")
            else:
                src = locator.get_attribute("src")
        except Exception:
            src = None

        if not src:
            shot = self._screenshot(f"{kind}_no_src")
            raise FlowError(
                f"Không đọc được dữ liệu {kind} từ Flow (thiếu src). "
                f"Ảnh chụp lỗi: {shot or '(không chụp được)'}"
            )

        # blob: -> đọc qua fetch trong trang; https: -> tải qua request context.
        if src.startswith("blob:"):
            b64 = page.evaluate(
                """async (url) => {
                    const r = await fetch(url);
                    const buf = await r.arrayBuffer();
                    let bin = '';
                    const bytes = new Uint8Array(buf);
                    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
                    return btoa(bin);
                }""",
                src,
            )
            import base64
            return base64.b64decode(b64)
        else:
            resp = page.request.get(src)
            if not resp.ok:
                raise FlowError(f"Tải {kind} thất bại (HTTP {resp.status}).")
            return resp.body()

    def _download_src(self, page, src: str, kind: str) -> bytes:
        """Tải dữ liệu media trực tiếp từ một chuỗi src (blob: hoặc http)."""
        if not src:
            raise FlowError(f"Không có src để tải {kind}.")
        if src.startswith("blob:"):
            b64 = page.evaluate(
                """async (url) => {
                    const r = await fetch(url);
                    const buf = await r.arrayBuffer();
                    let bin = '';
                    const bytes = new Uint8Array(buf);
                    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
                    return btoa(bin);
                }""",
                src,
            )
            import base64
            return base64.b64decode(b64)
        resp = page.request.get(src)
        if not resp.ok:
            raise FlowError(f"Tải {kind} thất bại (HTTP {resp.status}).")
        return resp.body()

    @staticmethod
    def _video_tiles(page) -> list:
        """Hộp bao của mọi Ô VIDEO trong lưới kết quả.

        Bản Flow mới KHÔNG còn thẻ `<video>`: video xong là một `div` chứa ligature
        `play_circle`, thumbnail vẽ bằng nền. Lọc theo kích thước để bỏ các phần tử
        cha khổng lồ và cái icon 22px bên trong.
        """
        try:
            return page.evaluate(
                r"""(mark) => [...document.querySelectorAll('div')]
                    .filter(e => (e.textContent || '').includes(mark))
                    .map(e => { const r = e.getBoundingClientRect();
                                return {x: r.x, y: r.y, w: r.width, h: r.height,
                                        txt: (e.textContent || '').replace(/[\s]+/g, ' ').trim()
                                             .slice(0, 60)}; })
                    .filter(r => r.w > 100 && r.h > 100 && r.w < 900 && r.h < 900)
                    .sort((a, b) => a.w * a.h - b.w * b.h)
                    // Div lồng nhau đều chứa 'play_circle' nên MỘT video ra 4 hộp
                    // gần trùng — gộp theo vị trí, không thì đếm ô sai gấp mấy lần.
                    .filter((r, i, all) => !all.slice(0, i).some(
                        o => Math.abs(o.x - r.x) < 12 && Math.abs(o.y - r.y) < 12))""",
                S.VIDEO_TILE_MARK,
            )
        except Exception:
            return []

    def _wait_video_tile(self, page, n_before: int, timeout_ms: int) -> dict:
        """Chờ tới khi có Ô VIDEO mới và nó đã RENDER XONG. Trả hộp bao của ô đó.

        Ô hiện ra NGAY khi Flow bắt đầu dựng, kèm phần trăm tiến trình ("7%"), nên
        chỉ đếm ô là tải quá sớm: menu ⋮ lúc đó chưa có mục "Tải xuống" và app chết
        sau ~74 giây (đã gặp). Coi là xong khi chữ trong ô KHÔNG còn phần trăm.
        """
        deadline = time.time() + timeout_ms / 1000
        seen_pct = False
        while time.time() < deadline:
            self._ck()
            tiles = self._video_tiles(page)
            if len(tiles) > n_before:
                tile = tiles[0]
                if re.search(r"\d+\s*%", tile.get("txt", "")):
                    if not seen_pct:
                        _log("[flow] Video đang dựng… (Flow báo tiến trình theo %)")
                        seen_pct = True
                else:
                    return tile
            self._pause(POLL_INTERVAL_S)
        shot = self._screenshot("video_timeout")
        raise FlowError(
            "Quá thời gian chờ Flow tạo video (có thể hết credit, đang chậm, hoặc "
            f"UI đổi). Ảnh chụp: {shot or '(không chụp được)'}"
        )

    def _download_video_via_menu(self, page, box: dict, quality: str = "720p",
                                 attempts: int = 8) -> bytes:
        """Thử tải nhiều lần: menu ⋮ của ô chỉ có mục "Tải xuống" KHI VIDEO ĐÃ XONG.

        Ô video hiện ra ngay lúc Flow bắt đầu dựng, nên lần thử đầu hay gặp menu
        chưa có mục đó (đã đo: chết ở giây thứ 74). Thử lại mỗi 20 giây thay vì
        bỏ cuộc — tổng cộng chờ thêm tối đa ~2,5 phút.
        """
        last = None
        for i in range(1, attempts + 1):
            self._ck()
            try:
                return self._try_download_video(page, box, quality)
            except Exception as e:      # noqa: BLE001
                last = e
                _log(f"[flow] Lần {i}/{attempts}: chưa tải được video "
                     f"({str(e)[:70]}). Chờ rồi thử lại.")
                try:
                    page.keyboard.press("Escape")
                except Exception:
                    pass
                page.wait_for_timeout(20_000)
        shot = self._screenshot("video_download_fail")
        items = []
        try:
            items = page.evaluate(
                "() => [...document.querySelectorAll('[role=menuitem]')]"
                ".map(e => (e.textContent||'').trim()).slice(0, 12)")
        except Exception:
            pass
        raise FlowError(
            "Không tải được video về sau khi Flow đã tạo xong. "
            f"Menu đang có: {' | '.join(items) or '(không đọc được)'}. "
            f"Chi tiết: {str(last)[:150]}. "
            f"Ảnh chụp: {shot or '(không chụp được)'}")

    def _try_download_video(self, page, box: dict, quality: str = "720p") -> bytes:
        """Tải video qua menu ⋮ của ô -> 'Tải xuống' -> mức chất lượng đã chọn.

        Cùng khuôn `_download_via_menu` của ảnh. Đây là đường DUY NHẤT còn lại sau
        khi Flow bỏ thẻ `<video>`: không có `src` nào để `page.request.get` nữa.

        1080p hỏng thì tải NGAY bản gốc: credit đã trừ, không được mất video, và
        cũng không để vòng thử lại bên ngoài chờ phóng to thêm nhiều lượt 5 phút.
        """
        page.mouse.move(box["x"] + box["w"] / 2, box["y"] + box["h"] / 2)
        page.wait_for_timeout(1_200)

        # Nút ⋮ phải nằm BÊN TRONG ô video. Bản cũ chỉ lấy nút more_vert GẦN NHẤT
        # góc trên-phải ô, mà nút "Các lựa chọn khác cho dự án" ở thanh tiêu đề chỉ
        # cách đó ~90px nên bị bấm nhầm — menu dự án mở ra, không có mục "Tải xuống"
        # (đã đo, ảnh chụp cho thấy tooltip của nút dự án).
        idx = page.evaluate(
            """(t) => {
                const inside = (r) => {
                    const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
                    return cx >= t.x - 8 && cx <= t.x + t.w + 8
                        && cy >= t.y - 8 && cy <= t.y + t.h + 8;
                };
                const bs = [...document.querySelectorAll('button')];
                let best = -1, bd = 1e12;
                bs.forEach((b, i) => {
                    const s = (b.innerText || '') + (b.getAttribute('aria-label') || '');
                    if (!/more_vert|Tuỳ chọn|options/i.test(s)) return;
                    const r = b.getBoundingClientRect();
                    if (r.width === 0 || !inside(r)) return;
                    const d = (r.x - (t.x + t.w)) ** 2 + (r.y - t.y) ** 2;
                    if (d < bd) { bd = d; best = i; }
                });
                if (best >= 0) bs[best].setAttribute('data-vdl', '1');
                return best;
            }""",
            box,
        )
        if idx is None or idx < 0:
            raise FlowError("Không thấy nút ⋮ NẰM TRONG ô video để tải xuống.")
        page.locator("button[data-vdl='1']").first.click()
        page.wait_for_timeout(1_500)

        dl = page.get_by_role(
            "menuitem", name=_label_re(S.IMAGE_DOWNLOAD_MENUITEM)).first
        dl.wait_for(state="visible", timeout=8_000)
        dl.hover()               # menu con độ phân giải chỉ mở khi HOVER
        page.wait_for_timeout(2_000)

        if quality == "1080p":
            try:
                data = self._save_video_download(page, S.VIDEO_DOWNLOAD_1080)
                self.last_video_quality = "1080p"
                return data
            except Exception as e:      # noqa: BLE001
                if _is_dead_browser_error(e):
                    raise
                self._screenshot("dl_1080_fail")
                _log(f"[flow] Tải 1080p lỗi, dùng bản gốc 720p thay thế: {e}")
                page.keyboard.press("Escape")
                page.wait_for_timeout(1_000)
                return self._try_download_video(page, box)

        data = self._save_video_download(page, S.VIDEO_DOWNLOAD_QUALITY)
        self.last_video_quality = "720p"
        return data

    def _save_video_download(self, page, labels) -> bytes:
        """Bấm một mục trong menu con 'Tải xuống' đang mở, chờ file về, trả bytes."""
        item = page.get_by_role("menuitem", name=_label_re(labels)).first
        item.wait_for(state="visible", timeout=8_000)
        return self._capture_download(page, item.click, 300_000)

    def _capture_download(self, page, click, timeout_ms: int) -> bytes:
        """Bấm `click()` rồi lấy bytes của file trình duyệt tải về — AN TOÀN khi
        nhiều luồng cùng chạy (xem ghi chú ở `_DL_LOCK`).

        Chờ khoá bằng `self._pause`, KHÔNG chặn cứng: kết nối Playwright đứng im
        làm trang của kết nối khác treo (bẫy đã đo, xem `IDLE_PUMP_S`) — luồng
        đang giữ khoá cần chính luồng đang chờ này tiếp tục "bơm".
        """
        while not _DL_LOCK.acquire(blocking=False):
            self._pause(0.25)
        try:
            _DL_DIR.mkdir(parents=True, exist_ok=True)
            if getattr(self, "_dl_cdp", None) is None:
                self._dl_cdp = self._browser.new_browser_cdp_session()
            self._dl_cdp.send("Browser.setDownloadBehavior", {
                "behavior": "allowAndName", "downloadPath": str(_DL_DIR),
                "eventsEnabled": True,
            })
            with page.expect_download(timeout=timeout_ms) as di:
                click()
            download = di.value
            # path() chờ tải xong; tên file Playwright đặt = guid của Chrome, và
            # Chrome đã ghi file đó vào `_DL_DIR` theo thiết lập vừa đặt.
            pw_path = Path(download.path())
            candidates = [_DL_DIR / pw_path.name, pw_path]
            data = b""
            for p in candidates:
                if p.is_file() and p.stat().st_size > 0:
                    data = p.read_bytes()
                    break
            for p in candidates:
                try:
                    p.unlink()
                except Exception:
                    pass
        finally:
            _DL_LOCK.release()
        if len(data) < _MIN_DOWNLOAD_BYTES:
            raise FlowError(f"File tải về rỗng/hỏng ({len(data)} byte).")
        return data

    def _download_via_menu(self, page, src: str, quality: str) -> bytes:
        """Tải ảnh qua menu ⋮ của ô ảnh -> 'Tải xuống' -> chọn '1K'/'2K' (bản Flow
        tăng độ phân giải). Bắt sự kiện download của trình duyệt rồi trả về bytes.

        Cấu trúc UI (đã dò): hover ô ảnh -> nút 'more_vert' góc trên-phải ô -> menu
        có 'Tải xuống' -> flyout '1K Kích thước gốc' / '2K Đã tăng độ phân giải'.
        """
        # 1) Lấy bounding box của đúng ô ảnh theo src, rồi hover vào giữa ảnh.
        box = page.evaluate(
            """(src) => {
                const im = [...document.querySelectorAll('img')]
                    .find(i => (i.currentSrc||i.src) === src);
                if (!im) return null;
                const r = im.getBoundingClientRect();
                return {x: r.x, y: r.y, w: r.width, h: r.height};
            }""",
            src,
        )
        if not box:
            raise FlowError("Không tìm thấy ô ảnh để mở menu tải xuống.")
        page.mouse.move(box["x"] + box["w"] / 2, box["y"] + box["h"] / 2)
        page.wait_for_timeout(1_200)

        # 2) Tìm nút ⋮ (more_vert) gần góc trên-phải của ô ảnh và click.
        tx, ty = box["x"] + box["w"], box["y"]
        idx = page.evaluate(
            """(t) => {
                const bs = [...document.querySelectorAll('button')];
                let best = -1, bd = 1e12;
                bs.forEach((b, i) => {
                    const s = (b.innerText||'') + (b.getAttribute('aria-label')||'');
                    if (!/more_vert|Tuỳ chọn|options/i.test(s)) return;
                    const r = b.getBoundingClientRect();
                    if (r.width === 0) return;
                    const d = (r.x - t.tx)**2 + (r.y - t.ty)**2;
                    if (d < bd) { bd = d; best = i; }
                });
                if (best >= 0) bs[best].setAttribute('data-dlmenu', '1');
                return best;
            }""",
            {"tx": tx, "ty": ty},
        )
        if idx is None or idx < 0:
            raise FlowError("Không thấy nút ⋮ của ô ảnh để tải xuống.")
        page.locator("button[data-dlmenu='1']").first.click()
        page.wait_for_timeout(1_000)

        # 3) Mở mục 'Tải xuống' (hover để hiện flyout 1K/2K/4K).
        dl = page.get_by_role(
            "menuitem", name=_label_re(S.IMAGE_DOWNLOAD_MENUITEM)).first
        dl.wait_for(state="visible", timeout=8_000)
        dl.hover()
        page.wait_for_timeout(1_000)

        # 4) Click mục chất lượng và BẮT sự kiện download.
        want = re.compile(r"^\s*" + re.escape(quality))  # "2K..." / "1K..."
        item = page.get_by_role("menuitem", name=want).first
        try:
            item.wait_for(state="visible", timeout=6_000)
        except Exception:
            dl.click()  # một số biến thể cần click mới mở flyout
            page.wait_for_timeout(800)
            item = page.get_by_role("menuitem", name=want).first
            item.wait_for(state="visible", timeout=6_000)

        return self._capture_download(page, item.click, 180_000)


# --------------------------------------------------------------------- helpers
def _on_google_login(url: str) -> bool:
    """True nếu URL hiện tại là trang đăng nhập/hết phiên của Google (chưa login)."""
    u = (url or "").lower()
    return (
        "accounts.google.com" in u
        or "sessionexpired" in u
        or "servicelogin" in u
        or "signin" in u
    )


def _is_flow_logged_in(url: str) -> bool:
    """Đã đăng nhập Flow nếu URL còn nằm trên tên miền của Flow (không bị đá sang
    trang đăng nhập Google).

    **Phải so với CẢ DANH SÁCH `S.FLOW_HOSTS`, đừng viết cứng một tên miền.**
    Ca thật 30/08/2026: Google dời Flow sang `flow.google.com`, hàm này vẫn tìm
    chuỗi "labs.google" nên trả False — người dùng đăng nhập rồi mà app một mực
    báo "chưa đăng nhập", bấm Kiểm tra bao nhiêu lần cũng vậy.

    **Ca ngược lại, 17/12/2026:** hết phiên thì Flow về `flow.google.com/about`
    (trang giới thiệu, CÙNG tên miền) thay vì accounts.google.com. Chỉ so tên miền
    thì hàm trả True → sidebar khoe "đã sẵn sàng" trong khi mọi lượt chết ở bước
    "Dự án mới" với câu đổ cho "Google đổi UI". Loại theo `S.FLOW_LOGGED_OUT_PATHS`.
    """
    from urllib.parse import urlparse
    u = (url or "").lower()
    if not any(h in u for h in S.FLOW_HOSTS) or _on_google_login(u):
        return False
    path = urlparse(u).path.rstrip("/")
    return not any(path == p or path.startswith(p + "/") for p in S.FLOW_LOGGED_OUT_PATHS)


def _close_agent_panel(page):
    """Đóng panel 'Tác nhân' bên phải (nếu đang mở) để lộ thanh prompt chính."""
    try:
        page.evaluate(
            """() => {
                document.querySelectorAll('button').forEach(b => {
                    const t = (b.textContent || '') + (b.getAttribute('aria-label') || '');
                    if (/close/i.test(t)) {
                        const r = b.getBoundingClientRect();
                        if (r.left > 1150 && r.top < 160) b.click();
                    }
                });
            }"""
        )
    except Exception:
        pass


def _picker_open(page) -> bool:
    """True nếu bảng chọn thành phần đang mở (thấy nút 'Thêm vào câu lệnh')."""
    try:
        return page.get_by_text(
            _label_re(S.FRAME_ADD_BUTTON)).first.is_visible()
    except Exception:
        return False


def _click_plus(page) -> bool:
    """Bấm nút '+' để mở picker 'Chọn thành phần'. Thử nhiều cách, xác nhận đã mở.

    Nút '+' nằm ngay bên TRÁI viên 'Tác nhân' trên thanh prompt chính. Ta neo theo
    'Tác nhân' để không phụ thuộc kích thước cửa sổ (engine chạy maximize).
    """
    # Cách 1: click ngay bên trái viên 'Tác nhân' (text CHÍNH XÁC = 'Tác nhân',
    # nằm ở đáy thanh prompt; tránh nhầm với 'Hướng dẫn cho tác nhân').
    try:
        pos = page.evaluate(
            """() => {
                const H = window.innerHeight; let cand = null;
                document.querySelectorAll('*').forEach(e => {
                    if ((e.textContent || '').trim() === 'Tác nhân') {
                        const r = e.getBoundingClientRect();
                        if (r.bottom > H - 170 && r.left < 900) {
                            if (!cand || r.left < cand.left)
                                cand = {left: r.left, cy: r.top + r.height/2};
                        }
                    }
                });
                return cand;
            }"""
        )
        if pos:
            page.mouse.click(pos["left"] - 20, pos["cy"])
            page.wait_for_timeout(1_500)
            if _picker_open(page):
                return True
    except Exception:
        pass

    # Cách 2: tìm phần tử text 'add' ở đáy trang, bên trái.
    try:
        pos = page.evaluate(
            """() => {
                const H = window.innerHeight; let best = null;
                document.querySelectorAll('*').forEach(e => {
                    if (e.children.length) return;
                    if ((e.textContent || '').trim() === 'add') {
                        const r = e.getBoundingClientRect();
                        if (r.bottom > H - 160 && r.left < H) {
                            if (!best || r.left < best.x)
                                best = {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
                        }
                    }
                });
                return best;
            }"""
        )
        if pos:
            page.mouse.click(pos["x"], pos["y"])
            page.wait_for_timeout(1_500)
            if _picker_open(page):
                return True
    except Exception:
        pass

    return _picker_open(page)


def _label_pat(labels, anchored: bool = False) -> str:
    """Gộp nhiều biến thể nhãn thành MỘT regex "cái nào cũng được".

    Nhận `str` (một nhãn) hoặc tuple/list nhiều biến thể — thường là
    (ligature icon, chữ tiếng Việt, chữ tiếng Anh), xem đầu `flow_selectors.py`.
    Mỗi biến thể được `re.escape`, nên cứ gõ NHÃN THẬT, đừng gõ regex.

    Vì sao phải có: giao diện Flow đổi theo ngôn ngữ tài khoản Google và app
    KHÔNG ép được (đo 15/08/2026: `?hl=` lẫn `/fx/en/` đều bị đá về `/fx/vi/`).
    Nhãn một-thứ-tiếng đã làm một người trong nhóm không dùng được app.
    """
    if isinstance(labels, str):
        labels = (labels,)
    body = "|".join(re.escape(str(x)) for x in labels)
    # `anchored` vẫn cho phép khoảng trắng hai đầu: Playwright TỰ TRIM khi khớp
    # bằng chuỗi, nhưng KHÔNG trim khi khớp bằng regex — neo cứng `^…$` thì chỉ
    # cần DOM có một dấu xuống dòng là trượt.
    return rf"^\s*(?:{body})\s*$" if anchored else f"(?:{body})"


def _label_re(labels, anchored: bool = False):
    """`_label_pat` đã biên dịch, KHÔNG PHÂN BIỆT HOA THƯỜNG.

    Vì sao phải bỏ phân biệt hoa thường: nhãn cùng một thứ nhưng khác kiểu viết
    giữa các ngôn ngữ — đo 10/09/2026 trên tài khoản tiếng Anh, tab ảnh tên
    "Image" trong khi tuple ghi "image"/"Images", nên `re.compile` mặc định
    trượt sạch và app chết ngay bước đầu ("Không tìm thấy tab Hình ảnh"). Nhãn
    giao diện không có hai mục chỉ khác nhau ở hoa thường, nên nới ở đây không
    làm tăng rủi ro bấm nhầm.

    Dùng hàm này ở MỌI chỗ khớp nhãn; đừng gọi `re.compile(_label_pat(...))` trần.
    """
    return re.compile(_label_pat(labels, anchored=anchored), re.I)


def _ui_changed_msg(what: str, shot: str) -> str:
    return (
        f"Không tìm thấy {what} trên giao diện Flow — nhiều khả năng Google đã đổi UI. "
        f"Hãy cập nhật selector trong flow_selectors.py. "
        f"Ảnh chụp màn hình: {shot or '(không chụp được)'}"
    )
