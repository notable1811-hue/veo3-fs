"""
Lõi tự động hoá đăng bài Facebook bằng Playwright.

Cùng nguyên lý với `flow_engine.py`: KHÔNG gọi API, mà mở một Chrome thật với
profile riêng cho từng tài khoản (`profiles/fb_<account>/`) rồi điều khiển giao
diện web. Phần hạ tầng (mở Chrome, hàng đợi lệnh một luồng, phát hiện browser
chết) nằm ở `browser_common.ThreadedBrowser`.

Hai đường đăng nhập, dùng cái nào cũng được:
  1. `open_login()` — mở facebook.com/login để người dùng tự nhập tài khoản.
     Phiên lưu trong profile, lần sau không phải nhập lại.
  2. `apply_cookies(raw)` — bơm cookie lấy từ nơi khác vào profile. Nhận cả
     chuỗi header `c_user=…; xs=…` lẫn JSON export của các tiện ích cookie.

CẢNH BÁO đã ghi trong CLAUDE.md và hiện cả trên UI: đăng bài Facebook bằng
automation rủi ro hơn hẳn Flow. Meta chủ động phát hiện và xử lý (checkpoint,
khoá tài khoản, mất Page). Bơm cookie từ máy khác càng dễ dính checkpoint vì đổi
thiết bị/IP. Engine vì vậy KHÔNG tự thử lại khi gặp checkpoint.

Mọi selector nằm ở fb_selectors.py — sửa ở đó khi Facebook đổi giao diện.
"""

from __future__ import annotations

import json
import random
import re
import time
from pathlib import Path

import fb_selectors as S
from browser_common import OUTPUTS_DIR, ThreadedBrowser
from browser_common import first_present as _first_present
from browser_common import first_visible as _first_visible
from browser_common import log as _log
from browser_common import safe_goto as _safe_goto
from browser_common import safe_name as _safe_name

# Thời gian chờ (mili-giây).
UPLOAD_TIMEOUT_MS = 600_000     # chờ Facebook xử lý video (tối đa 10 phút)
PUBLISH_TIMEOUT_MS = 180_000    # chờ đăng xong
POLL_INTERVAL_S = 2.0
CTA_UNLOCK_WAIT_MS = 20_000     # chờ nút 'Gửi tin nhắn' nhả `aria-disabled`
CTA_CLICK_TRIES = 3             # số lần bấm icon Messenger trước khi chịu thua
CTA_PREVIEW_WAIT_MS = 30_000    # chờ khung xem trước vẽ nút 'Gửi tin nhắn'

# Giới hạn của Reels — kiểm TRƯỚC khi mở trình duyệt để khỏi phí một lượt.
REELS_MIN_SEC = 3
REELS_MAX_SEC = 90

FORMATS = ("feed", "reels")

# Mỗi dòng Page trong Business Settings có span `data-surface` kết thúc bằng
# `table_cell_name_<ASSET_ID>`, innerText chính là tên Page. Lấy được asset_id
# của MỌI Page mà không phải bấm vào từng cái.
_GRAB_BIZ_PAGES = """() => {
    const out = [];
    document.querySelectorAll('[data-surface*="table_cell_name_"]').forEach(e => {
        const m = (e.getAttribute('data-surface') || '').match(/table_cell_name_(\\d+)/);
        if (!m) return;
        const name = (e.innerText || '').trim().split('\\n')[0];
        if (name) out.push({id: m[1], name});
    });
    return out;
}"""

# `facebook.com/pages/?category=your_pages` chặn cứng ở 20 Page — đã đo trên
# phiên có >60 Page: cuộn tới đáy (`scrollTop+innerHeight == scrollHeight`) mà số
# lượng không tăng, và `bookmarks/pages/` cho ra đúng cùng 20 mục. Nạp ra đúng số
# này là dấu hiệu danh sách BỊ CẮT, không phải tài khoản chỉ có 20 Page.
LEGACY_PAGE_CAP = 20


class FBError(Exception):
    """Lỗi có thông báo tiếng Việt thân thiện để hiển thị trên UI."""


class FBNeedLoginError(FBError):
    """Chưa đăng nhập Facebook (hoặc phiên đã hết hạn)."""


class FBCheckpointError(FBError):
    """Facebook chặn phiên và đòi xác minh.

    Ca này KHÁC "chưa đăng nhập": thử lại tự động chỉ làm tình hình xấu thêm.
    Người dùng phải tự xử lý trong cửa sổ Chrome đang mở.
    """


class FBBrowserGoneError(FBError):
    """Cửa sổ trình duyệt Facebook đã đóng — engine này không dùng lại được."""


class FBPublishUncertainError(FBError):
    """Đã BẤM ĐĂNG nhưng không đọc được xác nhận — bài CÓ THỂ đã lên.

    Tách khỏi `FBError` để chặn cơ chế dự phòng (`_feed_with_fallback`): thử tiếp
    đường đăng khác lúc này là nguy cơ ĐĂNG HAI LẦN, tệ hơn hẳn việc báo lỗi cho
    người dùng tự mở Page kiểm tra.
    """


_BROWSER_GONE_MSG = (
    "Cửa sổ trình duyệt Facebook đã đóng. Bấm 'Mở & đăng nhập Facebook' ở Tab 4 "
    "để mở lại, rồi chạy lại thao tác vừa rồi."
)

# Nút CTA CÓ THỂ bị khoá tạm (`aria-disabled="true"`) trong lúc Facebook còn xử
# lý media vừa upload. Một lần đo cũ thấy nút khoá suốt với bài có video và app
# từng khoá cứng ô CTA theo đó — nhưng phiên thật sau này gắn được nút cho bài
# Video Feed bình thường. Nên: KHÔNG đoán trước ở UI nữa, engine chờ nút nhả khoá
# rồi mới chịu thua (xem `CTA_UNLOCK_WAIT_MS`).
_CTA_VIDEO_MSG = (
    "Trình soạn bài đang KHOÁ nút 'Gửi tin nhắn' cho bài này — app đã chờ nút "
    "nhả khoá nhưng không được.\n\n"
    "Bài CHƯA được đăng (app không đăng ra bài thiếu nút). Ba cách đi tiếp:\n"
    "• Thử đăng lại sau ít phút — Facebook hay khoá tạm lúc còn xử lý video.\n"
    "• Bỏ tick nút hành động rồi đăng — app sẽ chèn link Messenger vào cuối "
    "caption thay thế (chỉ được khi Page có ID thật).\n"
    "• Đăng ảnh thay vì video, hoặc đăng dạng Reels."
)

_CHECKPOINT_MSG = (
    "Facebook đang chặn phiên này và yêu cầu xác minh (checkpoint). Hãy mở cửa sổ "
    "Chrome vừa bật lên, làm theo hướng dẫn của Facebook để mở khoá, rồi bấm "
    "'Kiểm tra đăng nhập' lại. App sẽ KHÔNG tự thử lại — thử lại lúc này dễ làm "
    "tài khoản bị khoá nặng hơn."
)


def _post_url(url: str) -> str:
    """Trả về URL nếu nó thật sự trỏ tới BÀI ĐĂNG, ngược lại chuỗi rỗng.

    Phải loại trang soạn bài: `/latest/reels_composer/` có chứa `/reel` nên kiểm
    hời hợt sẽ trả về link composer và UI hiện cho người dùng một link vô nghĩa.
    """
    u = (url or "").lower()
    if "composer" in u:
        return ""
    return url if ("/posts/" in u or "/videos/" in u or "/reel/" in u) else ""


def _is_dead(e: BaseException) -> bool:
    """Lỗi do trình duyệt chết — phải để nó bay lên, đừng bọc thành FBError.

    `ThreadedBrowser._run_loop` chỉ đổi được sang lỗi "đã đóng" nếu nhận ra đúng
    lỗi gốc của Playwright; bọc lại thành FBError là mất tín hiệu đó.
    """
    from browser_common import is_dead_browser_error
    return is_dead_browser_error(e)


def _ui_changed_msg(what: str, shot: str) -> str:
    return (
        f"Không tìm thấy {what} trên giao diện Facebook — nhiều khả năng Facebook "
        f"đã đổi UI. Hãy cập nhật selector trong fb_selectors.py. "
        f"Ảnh chụp màn hình: {shot or '(không chụp được)'}"
    )


# ------------------------------------------------------------------ cookie
def parse_cookies(raw: str) -> list:
    """Đổi chuỗi cookie người dùng dán vào thành list dict cho Playwright.

    Nhận HAI dạng, tự nhận diện:
      - chuỗi header:  "c_user=100…; xs=32%3A…; datr=…"
      - JSON export:   [{"name":"c_user","value":"100…","domain":".facebook.com"}, …]
        (định dạng của J2TEAM Cookies / EditThisCookie / Cookie-Editor)

    Ném `FBError` nếu thiếu `c_user` hoặc `xs` — hai cookie này là phiên đăng
    nhập. Kiểm ở đây để người dùng biết ngay, thay vì chờ mở browser rồi mới
    thất bại ở tận bước đăng bài.
    """
    raw = (raw or "").strip()
    if not raw:
        raise FBError("Chưa dán cookie.")

    items = []

    # Dạng JSON — có thể là list, hoặc dict bọc ngoài kiểu {"cookies": [...]}.
    if raw.lstrip().startswith(("[", "{")):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise FBError(f"Cookie dạng JSON nhưng không đọc được: {e}") from e
        if isinstance(data, dict):
            data = data.get("cookies") or data.get("data") or []
        if not isinstance(data, list):
            raise FBError("Cookie JSON phải là một danh sách.")
        for c in data:
            if not isinstance(c, dict):
                continue
            name, value = c.get("name"), c.get("value")
            if not name or value is None:
                continue
            items.append({
                "name": str(name),
                "value": str(value),
                # Ép về .facebook.com: nhiều bản export ghi domain rỗng hoặc
                # "www.facebook.com" — cookie khi đó không dùng được cho
                # business.facebook.com.
                "domain": ".facebook.com",
                "path": "/",
                "secure": True,
                "httpOnly": bool(c.get("httpOnly", False)),
            })
    else:
        # Dạng header "k=v; k=v". Value của `xs` có dấu '=' và '%3A' bên trong
        # nên chỉ tách ở dấu '=' ĐẦU TIÊN.
        for part in raw.replace("\n", ";").split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            name, value = part.split("=", 1)
            name, value = name.strip(), value.strip()
            if not name:
                continue
            items.append({
                "name": name,
                "value": value,
                "domain": ".facebook.com",
                "path": "/",
                "secure": True,
            })

    names = {c["name"] for c in items}
    missing = [c for c in S.REQUIRED_COOKIES if c not in names]
    if missing:
        raise FBError(
            f"Cookie thiếu {', '.join(missing)} — đây là phần giữ phiên đăng nhập. "
            "Hãy copy lại TOÀN BỘ cookie của facebook.com."
        )
    return items


def _url_state(url: str) -> str:
    """Đọc trạng thái phiên từ URL: 'ok' | 'login' | 'checkpoint'."""
    u = (url or "").lower()
    if any(m in u for m in S.CHECKPOINT_URL_MARKERS):
        return "checkpoint"
    if any(m in u for m in S.LOGIN_URL_MARKERS):
        return "login"
    return "ok"


# ------------------------------------------------------------------- engine
class FBEngine(ThreadedBrowser):
    """Một instance điều khiển Facebook cho MỘT tài khoản."""

    HOME_URL = S.FB_HOME
    GONE_MSG = _BROWSER_GONE_MSG

    def __init__(self, account: str, headless: bool = False):
        self.account = account
        # Danh sách Page lần nạp gần nhất có bị Facebook cắt ở 20 không.
        self._pages_truncated = False
        # Đường đăng đã dùng ở lượt gần nhất ("biz" | "www") — UI hiện lên bảng.
        self.last_route = ""
        # Hồ sơ facebook.com trước khi đường dự phòng chuyển sang Page; dùng để
        # chuyển trả về sau khi đăng xong.
        self._www_home = ""
        # Profile TÁCH HẲN khỏi profile Google của Flow: trộn hai phiên vào một
        # thư mục là tự chuốc lấy cảnh đăng nhập Google hỏng khi cookie Facebook
        # bị bơm đè, và ngược lại.
        super().__init__(f"fb_{account}", headless=headless)

    def _gone_error(self, msg: str) -> Exception:
        return FBBrowserGoneError(msg)

    def _launch_error(self, msg: str) -> Exception:
        return FBError(msg)

    # -------------------------------------------------------- tiện ích nội bộ
    def _dismiss_popups(self, page) -> None:
        """Đóng các popup hay chen ngang ('Lưu bản nháp?', 'Bật thông báo?'…).

        Chạy trước mỗi bước quan trọng. Không thấy popup nào cũng không sao —
        đây là best effort, tuyệt đối không được ném lỗi.
        """
        for sel in S.DISMISS_BUTTONS:
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    loc.click(timeout=2_000)
                    page.wait_for_timeout(500)
            except Exception:
                continue

    def _check_session(self, page) -> None:
        """Ném lỗi đúng loại nếu phiên hỏng. Gọi sau mỗi lần điều hướng."""
        state = _url_state(page.url)
        if state == "checkpoint":
            raise FBCheckpointError(_CHECKPOINT_MSG)
        if state == "login":
            raise FBNeedLoginError(
                "Phiên Facebook đã hết hạn hoặc chưa đăng nhập. Đăng nhập lại ở "
                "Tab 4 (mở cửa sổ đăng nhập, hoặc dán cookie mới)."
            )

    def _verify_gate(self, page) -> bool:
        """True nếu Business Suite đang chặn vì tài khoản chưa xác minh.

        Đã kiểm trên phiên thật: khi còn hàng rào này, bộ chuyển Page bị VÔ HIỆU
        HOÁ (click/Enter/Space/ArrowDown/pointer event đều không mở), và gỡ hộp
        thoại khỏi DOM cũng không mở được. Không có cách lập trình nào vòng qua —
        chỉ báo cho người dùng tự xác minh.
        """
        try:
            txt = page.evaluate("() => document.body ? document.body.innerText : ''")
        except Exception:
            return False
        return any(m.lower() in (txt or "").lower() for m in S.VERIFY_GATE_MARKERS)

    def _current_composer_page(self, page) -> str:
        """Tên Page mà composer đang nhắm tới (đọc từ combobox 'Post to')."""
        loc = _first_visible(page, S.COMPOSER_POST_TO, timeout_ms=10_000)
        if loc is None:
            return ""
        try:
            # ​ (zero-width space) nằm rải rác trong nhãn của Facebook.
            return (loc.inner_text() or "").replace("​", "").strip()
        except Exception:
            return ""

    def _open_composer(self, url_tpl: str, target: dict) -> None:
        """Mở composer và ĐỐI CHIẾU Page — không khớp thì TỪ CHỐI đăng.

        Vì sao bắt buộc: đã đo trên phiên thật, gửi `?page_id=<id>` thì Facebook
        lẳng lặng bỏ qua và đổi URL thành `?asset_id=<asset đang active>`. Không
        đối chiếu thì bài sẽ lên NHẦM PAGE mà không ai biết — hỏng âm thầm, tệ
        hơn nhiều so với báo lỗi.
        """
        page = self._page
        asset_id = target.get("asset_id") or ""
        url = url_tpl.format(asset_id=asset_id) if asset_id else url_tpl.split("?")[0]
        _safe_goto(page, url)
        page.wait_for_timeout(6_000)
        self._check_session(page)
        self._dismiss_popups(page)

        # Lớp 1 — đối chiếu asset_id trên URL. Đây là kiểm tra chắc nhất vì không
        # phụ thuộc chữ hiển thị: Facebook luôn ghi asset đang mở vào URL, kể cả
        # khi nó bỏ qua tham số ta gửi.
        if asset_id:
            actual = re.search(r"asset_id=(\d+)", page.url)
            if actual and actual.group(1) != str(asset_id):
                raise FBError(
                    f"Yêu cầu mở Page có asset_id {asset_id} nhưng Facebook mở "
                    f"{actual.group(1)}. App KHÔNG đăng để tránh lên nhầm Page."
                )

        # Lớp 2 — đối chiếu tên hiển thị. Reels composer có thể không có ô
        # "Post to"; khi đó chỉ chấp nhận nếu lớp 1 đã xác nhận bằng asset_id.
        want = (target.get("name") or "").strip()
        got = self._current_composer_page(page)
        if not got:
            if asset_id:
                return          # lớp 1 đã bảo đảm đúng Page
            raise FBError(
                "Không đọc được composer đang nhắm tới Page nào — không dám đăng "
                "vì có thể lên nhầm Page. "
                f"Ảnh chụp màn hình: {self._screenshot('composer_no_page')}"
            )
        if want and want.lower() not in got.lower() and got.lower() not in want.lower():
            raise FBError(
                f"Composer đang mở Page '{got}' chứ không phải '{want}', nên app "
                "KHÔNG đăng để tránh lên nhầm Page.\n\n"
                "Nguyên nhân: Meta Business Suite chỉ đổi Page qua bộ chuyển ở "
                "góc trên trái, mà bộ chuyển đó đang bị khoá vì tài khoản chưa "
                "xác minh. Hãy hoàn tất xác minh trong cửa sổ Chrome rồi thử lại."
            )

    def _type_text(self, page, selectors, text: str, what: str) -> None:
        """Gõ nội dung vào ô contenteditable.

        Dùng `type()` chứ không `fill()`: ô soạn bài của Facebook là một editor
        có xử lý sự kiện bàn phím (gợi ý hashtag, tự nhận link). `fill()` ghi
        thẳng vào DOM nên editor không nhận, nội dung biến mất lúc bấm Đăng.
        """
        loc = _first_visible(page, selectors, timeout_ms=15_000)
        if loc is None:
            raise FBError(_ui_changed_msg(what, self._screenshot("compose_input")))
        loc.click()
        page.wait_for_timeout(300)
        # delay nhỏ cho editor kịp xử lý từng phím; caption vài trăm ký tự vẫn
        # chỉ mất vài giây.
        loc.type(text, delay=8)
        page.wait_for_timeout(500)

    def _upload_media(self, page, paths: list, selectors, what: str,
                      triggers=None, ready=None) -> None:
        """Đưa file vào composer rồi chờ Facebook xử lý xong.

        Business Suite KHÔNG để sẵn `input[type=file]` trong DOM — đã kiểm: trước
        và sau khi bấm "Add photo/video" đều không có input, không dialog, không
        iframe. Nó mở thẳng hộp chọn file của hệ điều hành. Vì vậy đường CHÍNH là
        bắt sự kiện `file_chooser` của Playwright quanh cú bấm; `set_input_files`
        vào input ẩn chỉ còn là đường dự phòng cho giao diện cũ.

        `ready` cho phép người gọi đổi dấu hiệu "media đã vào". Đường facebook.com
        BẮT BUỘC phải truyền dấu hiệu riêng: bảng tin phía sau đầy thẻ <video> và
        ảnh scontent nên bộ dấu hiệu mặc định lúc nào cũng khớp.
        """
        # Dự phòng: giao diện nào còn input ẩn thì dùng luôn, nhanh hơn. Danh sách
        # rỗng = người gọi cố ý cấm đường này (facebook.com có input ẩn của thứ
        # khác, bơm file vào đó là gắn nhầm chỗ).
        inp = _first_present(page, selectors, timeout_ms=3_000) if selectors else None
        if inp is not None:
            inp.set_input_files(paths)
            self._wait_media_ready(page, ready)
            return

        btn = _first_visible(page, triggers or S.COMPOSER_ADD_MEDIA, timeout_ms=10_000)
        if btn is None:
            raise FBError(_ui_changed_msg(what, self._screenshot("upload_trigger")))

        try:
            with page.expect_file_chooser(timeout=30_000) as fc:
                btn.click()
            fc.value.set_files(paths)
        except Exception as e:
            if _is_dead(e):
                raise
            raise FBError(
                f"Bấm '{what}' nhưng Facebook không mở hộp chọn file ({e}). "
                f"Ảnh chụp màn hình: {self._screenshot('upload_no_chooser')}"
            ) from e

        self._wait_media_ready(page, ready)

    def _wait_media_ready(self, page, ready=None) -> None:
        """Chờ thumbnail/preview hiện ra — dấu hiệu Facebook đã nhận file.

        Video dài có thể mất vài phút xử lý; đăng lúc chưa xong thì Facebook
        lặng lẽ bỏ media và đăng ra bài chỉ có chữ.
        """
        markers = ready or S.COMPOSER_MEDIA_READY
        deadline = time.time() + UPLOAD_TIMEOUT_MS / 1000
        while time.time() < deadline:
            if _first_visible(page, markers, timeout_ms=2_000) is not None:
                page.wait_for_timeout(2_000)   # để tiến trình xử lý ổn định
                return
            time.sleep(POLL_INTERVAL_S)
        raise FBError(
            "Facebook xử lý media quá lâu (hơn 10 phút). Thử lại với video nhẹ hơn. "
            f"Ảnh chụp màn hình: {self._screenshot('upload_timeout')}"
        )

    def _click(self, page, selectors, what: str, timeout_ms: int = 10_000):
        loc = _first_visible(page, selectors, timeout_ms=timeout_ms)
        if loc is None:
            raise FBError(_ui_changed_msg(what, self._screenshot(_safe_name(what))))
        loc.click()
        page.wait_for_timeout(1_000)
        return loc

    # ------------------------------------------------------------- đăng nhập
    def is_logged_in(self) -> bool:
        """True nếu phiên còn dùng được.

        Kiểm HAI tín hiệu, phải đạt cả hai: URL không rơi về /login|/checkpoint,
        VÀ context có cookie `c_user`. Chỉ nhìn URL là chưa đủ — facebook.com khi
        chưa đăng nhập vẫn trả về trang chủ có form đăng nhập, URL không đổi.
        """
        def _check():
            _safe_goto(self._page, S.FB_HOME)
            self._page.wait_for_timeout(2_000)
            if _url_state(self._page.url) != "ok":
                return False
            try:
                names = {c["name"] for c in self._ctx.cookies()}
            except Exception:
                return False
            return "c_user" in names
        return self._submit(_check)

    def open_login(self):
        """Đưa cửa sổ về trang đăng nhập Facebook để user tự nhập tài khoản."""
        def _open():
            _safe_goto(self._page, S.FB_LOGIN)
            try:
                self._page.bring_to_front()
            except Exception:
                pass
            return True
        return self._submit(_open)

    def apply_cookies(self, raw: str) -> bool:
        """Bơm cookie vào context rồi mở facebook.com để xác thực.

        `parse_cookies` chạy NGOÀI luồng nền (thuần Python, không đụng
        Playwright) nên lỗi định dạng báo về UI ngay lập tức.
        """
        cookies = parse_cookies(raw)

        def _apply():
            # Xoá cookie cũ trước: trộn hai phiên trong cùng profile làm Facebook
            # đá về màn hình chọn tài khoản.
            try:
                self._ctx.clear_cookies()
            except Exception:
                pass
            self._ctx.add_cookies(cookies)
            _safe_goto(self._page, S.FB_HOME)
            self._page.wait_for_timeout(2_500)
            self._check_session(self._page)
            names = {c["name"] for c in self._ctx.cookies()}
            if "c_user" not in names:
                raise FBNeedLoginError(
                    "Cookie đã bơm nhưng Facebook không nhận phiên. Cookie có thể "
                    "đã hết hạn, hoặc bị khoá theo thiết bị. Hãy lấy cookie mới, "
                    "hoặc đăng nhập tay."
                )
            return True

        return self._submit(_apply)

    # ------------------------------------------------------------ danh sách Page
    def list_pages(self) -> list:
        """Mọi Page dùng được, gộp từ HAI nguồn. Trả về `{"id","name","asset_id"}`.

        Vì sao phải gộp:
          - `facebook.com/pages/?category=your_pages` bị chặn cứng ở 20 Page,
            nhưng cho `id` thật của Page (dùng cho link `m.me`).
          - Business Settings cho ĐỦ Page (đo được 50 ở portfolio thật) và cho
            `asset_id` — thứ DUY NHẤT mở đúng Page trong composer.

        Hai nguồn dùng HAI HỆ ID KHÁC NHAU (page id `61550569793599` vs asset id
        `100387983022791`) nên **gộp theo TÊN**, không gộp theo id.

        Chỉ Page có `asset_id` mới đăng được; Page thiếu asset_id vẫn trả về để
        người dùng thấy, nhưng UI sẽ chặn chọn.
        """
        biz = self._submit(self._scrape_biz_pages)
        legacy = self._submit(self._scrape_legacy_pages)

        merged, by_name = [], {}
        for p in biz:                     # ưu tiên: có asset_id
            key = p["name"].strip().lower()
            by_name[key] = p
            merged.append(p)
        for p in legacy:
            key = p["name"].strip().lower()
            if key in by_name:
                by_name[key].setdefault("id", p.get("id"))
                by_name[key]["id"] = by_name[key].get("id") or p.get("id")
            else:
                merged.append(p)

        merged.sort(key=lambda x: x["name"].lower())
        _log(f"[FB] {self.account}: {len(biz)} Page từ Business Settings + "
             f"{len(legacy)} từ trang cũ -> {len(merged)} sau khi gộp theo tên.")
        return merged

    def _scrape_biz_pages(self) -> list:
        """Đọc Business Settings → Pages cho MỌI business portfolio."""
        page = self._page
        found, seen_ids = [], set()

        for biz_id in self._business_ids(page):
            _safe_goto(page, S.BIZ_SETTINGS_PAGES.format(business_id=biz_id))
            page.wait_for_timeout(9_000)
            self._check_session(page)
            self._dismiss_popups(page)

            # Danh sách ảo hoá: cuộn tới khi số lượng không tăng nữa. Dừng theo
            # "hết tăng" chứ không theo số vòng cố định — số Page mỗi tài khoản
            # mỗi khác.
            stagnant = 0
            for _ in range(200):
                before = len(seen_ids)
                for r in page.evaluate(_GRAB_BIZ_PAGES):
                    if r["id"] not in seen_ids:
                        seen_ids.add(r["id"])
                        found.append({"id": None, "name": r["name"],
                                      "asset_id": r["id"]})
                stagnant = stagnant + 1 if len(seen_ids) == before else 0
                if stagnant >= 8:
                    break
                page.mouse.wheel(0, 3_000)
                page.wait_for_timeout(600)

        if not found:
            _log(f"[FB] Không đọc được Page nào từ Business Settings; "
                 f"ảnh chụp: {self._screenshot('biz_pages_empty')}")
        return found

    def _business_ids(self, page) -> list:
        """Các business portfolio tài khoản này có quyền."""
        _safe_goto(page, S.BIZ_HOME)
        page.wait_for_timeout(7_000)
        self._check_session(page)
        ids = page.evaluate(
            """() => {
                const s = new Set();
                document.querySelectorAll('a[href*="business_id="]').forEach(a => {
                    const m = a.href.match(/business_id=(\\d+)/);
                    if (m) s.add(m[1]);
                });
                const u = location.href.match(/business_id=(\\d+)/);
                if (u) s.add(u[1]);
                return [...s];
            }"""
        )
        _log(f"[FB] {self.account}: thấy {len(ids)} business portfolio: {ids}")
        return ids

    def _scrape_legacy_pages(self) -> list:
        """Trang 'Trang bạn quản lý' của facebook.com — cho PAGE ID thật.

        Bị chặn cứng ở 20 mục nên KHÔNG đủ dùng một mình, nhưng `asset_id` của
        Business Settings không dùng được cho link `m.me` nên vẫn phải lấy nguồn
        này để bù id thật.
        """
        _safe_goto(self._page, S.FB_PAGES_LIST)
        self._page.wait_for_timeout(3_000)
        self._check_session(self._page)
        self._dismiss_popups(self._page)

        pages = self._page.evaluate(
                """() => {
                    const root = document.querySelector('[role=main]') || document.body;
                    const seen = new Map();
                    // Đoạn đầu đường dẫn KHÔNG BAO GIỜ là Page. `latest` là thủ
                    // phạm đã gặp: link business.facebook.com/latest/... từng bị
                    // nhận nhầm thành Page id "latest", đẻ ra hàng loạt mục rác
                    // kiểu "latest | 16 Notifications".
                    const BAD = /^(pages|profile|home|me|login|latest|business|bookmarks|notifications|settings|help|policies|privacy|watch|groups|marketplace|events|gaming|ads)$/i;
                    root.querySelectorAll('a[href]').forEach(a => {
                        const href = a.href || '';
                        if (/\\/(posts|photo|video|groups|marketplace|watch|settings|bookmarks)\\b/.test(href)) return;
                        // CHỈ nhận www.facebook.com — business.facebook.com là
                        // giao diện quản trị, mọi link ở đó đều không phải Page.
                        if (!/^https?:\\/\\/(www\\.)?facebook\\.com\\//.test(href)) return;

                        let id = null;
                        const m = href.match(/profile\\.php\\?id=(\\d+)/);
                        if (m) { id = m[1]; }
                        else {
                            const m2 = href.match(/facebook\\.com\\/([^/?#]+)/);
                            if (m2 && !BAD.test(m2[1])) id = m2[1];
                        }
                        if (!id) return;

                        const name = (a.innerText || '').trim().split('\\n')[0];
                        // Bỏ mục mà "tên" thực chất là nhãn điều hướng.
                        if (!name || /^\\d+\\s+(Notifications?|Messages?|Thông báo|Tin nhắn)$/i.test(name)) return;
                        if (!seen.has(id)) seen.set(id, {id, name, url: href});
                    });
                    return [...seen.values()];
                }"""
        )
        for p in pages:
            p["asset_id"] = None
        # Trang này bị Facebook chặn cứng ở 20 Page (đã đo: cuộn chạm đáy, không
        # nạp thêm) — nay chỉ dùng để bù id thật, nên không còn là vấn đề.
        self._pages_truncated = len(pages) >= LEGACY_PAGE_CAP
        return pages

    # ---------------------------------------------------------------- đăng bài
    def post(self, target, caption: str, media: list = None,
             fmt: str = "feed", cta: bool = False) -> str:
        """Đăng một bài lên Page. Trả về URL bài đăng (rỗng nếu không đọc được).

        `target` là dict Page `{"id","name","asset_id"?}` — nhận cả chuỗi id cho
        tương thích ngược, nhưng khi đó KHÔNG đối chiếu được tên Page nên rủi ro
        đăng nhầm cao; luôn truyền dict nếu có.

        `fmt`:
          - "feed"  — bài thường (video / ảnh / chỉ chữ).
          - "reels" — Reels dọc 9:16.

        `cta` (gắn nút "Gửi tin nhắn") áp dụng cho CẢ HAI định dạng — kể cả bài
        có video. Gắn không được thì engine ném lỗi và KHÔNG đăng, thay vì lặng
        lẽ đăng ra bài thiếu nút.

        Bài Feed còn có ĐƯỜNG DỰ PHÒNG: Business Suite hỏng ở giai đoạn chưa bấm
        Đăng thì engine tự đăng lại bằng giao diện thường của facebook.com — xem
        `_feed_with_fallback`. Đọc `self.last_route` để biết đường nào đã chạy.
        """
        if isinstance(target, str):
            target = {"id": target, "name": ""}
        if fmt not in FORMATS:
            raise FBError(f"Định dạng không hỗ trợ: {fmt}")
        media = [str(p) for p in (media or [])]
        caption = (caption or "").strip()
        if not media and not caption:
            raise FBError("Bài đăng phải có ít nhất nội dung chữ hoặc media.")
        if fmt == "reels" and not media:
            raise FBError("Reels bắt buộc phải có video.")

        for p in media:
            if not Path(p).exists():
                raise FBError(f"Không tìm thấy file: {p}")

        if fmt == "reels":
            self.last_route = "biz"
            return self._submit(lambda: self._post_reels(target, caption, media, cta))
        return self._submit(
            lambda: self._feed_with_fallback(target, caption, media, cta))

    def _feed_with_fallback(self, target: dict, caption: str, media: list,
                            cta: bool) -> str:
        """Đăng bài Feed: thử Business Suite trước, hỏng thì đăng thẳng facebook.com.

        Cả hai lần thử nằm TRONG CÙNG một lệnh của luồng nền (`_submit` ở `post`)
        — tách ra hai lệnh là mất ngữ cảnh trình duyệt giữa chừng.

        BA LOẠI LỖI KHÔNG ĐƯỢC DỰ PHÒNG, đừng gộp chúng vào nhánh dưới:
          • `FBPublishUncertainError` — đã bấm Đăng rồi, đi tiếp là ĐĂNG HAI LẦN.
          • hết phiên / checkpoint — đường nào cũng hỏng như nhau.
          • trình duyệt đã đóng — không còn gì để lái.
        Reels KHÔNG đi qua đây: hộp thoại facebook.com là luồng khác hẳn.
        """
        name = (target.get("name") or "").strip()
        # Không có mã asset thì Business Suite KHÔNG mở được composer (URL của nó
        # dựng từ asset_id). Thử cho có chỉ tổ chờ hết giờ rồi mới rơi xuống dưới,
        # nên đi thẳng đường dự phòng — đây chính là ca "Page không có trong danh
        # sách, người dùng tự nhập tên".
        if not (target.get("asset_id") or "").strip():
            if not name:
                raise FBError(
                    "Page này không có cả mã lẫn tên nên không đăng được. Hãy nạp "
                    "lại danh sách Page, hoặc nhập TÊN Page đúng như trên Facebook.")
            _log(f"[FB] Page '{name}' không có mã asset — đăng thẳng trên "
                 "facebook.com (bỏ qua Business Suite).")
            self.last_route = "www"
            return self._post_www(target, caption, media, cta)

        self.last_route = "biz"
        try:
            return self._post_feed(target, caption, media, cta)
        except (FBNeedLoginError, FBCheckpointError, FBBrowserGoneError,
                FBPublishUncertainError):
            raise
        except FBError as e:
            if not name:
                raise           # không biết tên Page thì không chuyển hồ sơ được
            _log(f"[FB] Business Suite hỏng ({e}) — chuyển sang đăng thẳng "
                 "trên facebook.com.")
            self.last_route = "www"
            return self._post_www(target, caption, media, cta)

    def _post_feed(self, target: dict, caption: str, media: list, cta: bool) -> str:
        page = self._page
        self._open_composer(S.BIZ_COMPOSER, target)

        # THỨ TỰ CỐ Ý, bám đúng thao tác tay đã kiểm chứng cho ra bài có nút:
        #   ① media -> ② caption -> ③ bấm nút Messenger -> ④ khung xem trước vẽ
        #   nút "Gửi tin nhắn" (bước ④ do `_attach_cta` kiểm).
        # Đừng đảo `_attach_cta` lên trước `_type_text`: hàng nút CTA nằm ngay
        # dưới ô soạn và composer dựng lại vùng đó khi nội dung bài đổi.
        if media:
            self._upload_media(page, media, S.COMPOSER_FILE_INPUT, "ô tải ảnh/video")
        if caption:
            self._type_text(page, S.COMPOSER_TEXT_INPUT, caption, "ô nhập nội dung")

        if cta:
            self._attach_cta(page)

        self._dismiss_popups(page)

        # BUSINESS SUITE ĐỔI COMPOSER THÀNH TRÌNH TẠO REEL khi bài có video dọc
        # (đo 07/09/2026 trên ảnh chụp lỗi thật): tiêu đề thành "Create reel",
        # có ba bước Create → Edit → Share và KHÔNG còn nút "Publish" nào — nên
        # engine chết ở đây với thông báo "Facebook đã đổi UI" dù mọi thứ trước
        # đó (video, caption, nút CTA) đều đã vào đúng chỗ. Đi nốt các bước của
        # trình đó thay vì vứt cả bài: đường dự phòng facebook.com cũng bị
        # Facebook xếp thành Reel với video 9:16, nên không có gì để đổi lấy.
        pub = _first_visible(page, S.COMPOSER_PUBLISH, timeout_ms=15_000)
        if pub is None:
            if _first_visible(page, S.REELS_NEXT, timeout_ms=3_000) is not None:
                _log("[FB] Composer đã chuyển thành trình tạo Reel — đi tiếp "
                     "các bước Next → Share.")
                self.last_route = "biz_reel"
                return self._finish_reel_wizard(page)
            raise FBError(_ui_changed_msg(
                "nút Đăng", self._screenshot(_safe_name("nút Đăng"))))

        pub.click()
        page.wait_for_timeout(1_000)
        return self._wait_published(page)

    def _attach_cta(self, page) -> None:
        """Bật nút hành động 'Gửi tin nhắn' (bài Feed và Reels).

        Composer có sẵn hàng nút CTA trong mục "Post details" (`aria-label="Get
        messages"`) — bấm là bật ngay, KHÔNG có hộp thoại xác nhận. Không bật
        được thì DỪNG và báo lỗi: người dùng đã chọn "bắt buộc nút thật", đăng
        lặng lẽ một bài thiếu nút là làm sai yêu cầu.
        """
        loc = _first_visible(page, S.CTA_SEND_MESSAGE, timeout_ms=15_000)
        if loc is None:
            raise FBError(_ui_changed_msg("nút 'Gửi tin nhắn' trong composer",
                                          self._screenshot("cta_missing")))

        # Đã bật sẵn thì ĐỪNG bấm — bấm là TẮT đi, và cách xác nhận bên dưới
        # (diện mạo nút đổi) vẫn báo thành công vì nó chỉ so "có đổi hay không".
        if self._cta_chip_on(page):
            _log("[FB] Nút 'Gửi tin nhắn' đã bật sẵn — bỏ qua bước bấm.")
            return

        # Chờ nút nhả khoá thay vì đọc `aria-disabled` đúng một lần: Facebook hay
        # khoá TẠM cả hàng nút CTA trong lúc còn xử lý media vừa upload. Kiểm ở
        # đây (không để Playwright tự chờ) để báo đúng lý do thay vì TimeoutError.
        deadline = time.time() + CTA_UNLOCK_WAIT_MS / 1000
        while True:
            try:
                disabled = loc.get_attribute("aria-disabled") == "true"
            except Exception:
                disabled = False
            if not disabled:
                break
            if time.time() >= deadline:
                _log(f"[FB] Nút CTA vẫn khoá sau {CTA_UNLOCK_WAIT_MS // 1000}s.")
                raise FBError(_CTA_VIDEO_MSG)
            page.wait_for_timeout(int(POLL_INTERVAL_S * 1000))

        # BẤM CHO TỚI KHI CÓ CHIP. Cú bấm đầu rất hay chỉ dừng ở mức HOVER: nút
        # đổi nền sang xanh NHẠT rgb(225,237,247) và bung tooltip mô tả, nhưng
        # tính năng KHÔNG được gắn. Bật thật thì icon thành hình tròn XANH ĐẶC và
        # có chip "Get messages ✕" dưới hàng icon.
        #
        # ĐÂY LÀ BUG ĐÃ SỬA, ĐỪNG LÙI LẠI: bản trước xác nhận bằng cách so diện
        # mạo nút trước/sau, mà hover cũng đổi diện mạo → engine báo "đã gắn" rồi
        # đăng ra bài KHÔNG CÓ NÚT. Chỉ chip mới là bằng chứng.
        for attempt in range(1, CTA_CLICK_TRIES + 1):
            try:
                # Lần đầu bấm thường; các lần sau bỏ qua kiểm actionability của
                # Playwright — đo được cú `click(force=True)` mới ăn khi cú bấm
                # thường bị tooltip/lớp phủ nuốt mất.
                loc.click(force=attempt > 1)
            except Exception as e:      # noqa: BLE001
                _log(f"[FB] Bấm CTA lần {attempt} lỗi: {e}")
            page.wait_for_timeout(2_500)

            if self._cta_chip_on(page):
                _log(f"[FB] CTA đã gắn (chip hiện ra sau {attempt} lần bấm).")
                break
            _log(f"[FB] Bấm CTA lần {attempt} chưa ăn — chưa thấy chip.")
        else:
            raise FBError(
                "Đã bấm nút 'Gửi tin nhắn' nhưng tính năng không được gắn vào bài "
                "(không thấy chip xác nhận trong trình soạn bài). Bài CHƯA được "
                f"đăng. Ảnh chụp màn hình: {self._screenshot('cta_failed')}"
            )

        # Bước ④ của thao tác tay: khung xem trước vẽ nút "Gửi tin nhắn". Đây là
        # thứ sát nhất với bài đăng thật, nhưng nó nạp lại (hiện "Loading preview")
        # mỗi lần nội dung bài đổi nên phải chờ. Thiếu nó thì CẢNH BÁO chứ không
        # chặn — chip đã là bằng chứng đủ chắc, và selector khung xem trước hỏng
        # không đáng để tắc toàn bộ việc đăng bài.
        if self._wait_cta_preview(page, CTA_PREVIEW_WAIT_MS):
            _log("[FB] Khung xem trước đã vẽ nút 'Gửi tin nhắn'.")
        else:
            _log("[FB] CẢNH BÁO: có chip nhưng khung xem trước chưa vẽ nút "
                 "'Gửi tin nhắn'. Vẫn đăng tiếp.")

    def _wait_cta_preview(self, page, wait_ms: int) -> bool:
        """Chờ khung xem trước vẽ xong nút CTA. True nếu thấy nút."""
        deadline = time.time() + wait_ms / 1000
        while True:
            loading = False
            try:
                loading = page.evaluate(
                    "() => /Loading preview|Đang tải bản xem trước/i"
                    ".test(document.body.innerText)")
            except Exception:
                pass
            if not loading and self._cta_preview_on(page):
                return True
            if time.time() >= deadline:
                return False
            page.wait_for_timeout(2_000)

    @staticmethod
    def _cta_chip_on(page) -> bool:
        """Có chip 'Get messages ✕' dưới hàng nút không?

        ĐÂY LÀ BẰNG CHỨNG DUY NHẤT đáng tin cho việc CTA đã được gắn. Diện mạo
        nút KHÔNG dùng được: chỉ rê chuột qua là nền đã đổi sang xanh nhạt.
        """
        return _first_visible(page, S.CTA_ACTIVE_CHIP, timeout_ms=2_000) is not None

    @staticmethod
    def _cta_preview_on(page) -> bool:
        """Khung xem trước đã vẽ nút 'Gửi tin nhắn' chưa (bước ④ của thao tác tay)?

        Timeout ngắn vì hàm này nằm trong vòng chờ của `_wait_cta_preview` — vòng
        đó mới là chỗ quyết định chờ bao lâu.
        """
        return _first_visible(page, S.CTA_PREVIEW_BUTTON, timeout_ms=1_500) is not None

    # ĐÃ XOÁ `_cta_state()` — hàm so diện mạo nút CTA trước/sau khi bấm. Nó là
    # nguồn của một bug thật: chỉ RÊ CHUỘT qua nút là nền đã đổi sang xanh nhạt
    # rgb(225,237,247), nên phép so báo "đã đổi" kể cả khi cú bấm không gắn được
    # gì. Engine vì thế đăng ra bài KHÔNG CÓ NÚT mà vẫn báo thành công. Xác nhận
    # bằng chip (`_cta_chip_on`) và khung xem trước (`_cta_preview_on`) — đừng
    # quay lại dùng màu nền của nút.

    # ------------------------------------------- đường dự phòng: facebook.com
    # Cả nhóm hàm dưới đây lái GIAO DIỆN THƯỜNG của facebook.com, không phải
    # Business Suite. Dùng khi Business Suite hỏng — xem `_feed_with_fallback`.
    # Toàn bộ selector và các bẫy đã đo ghi ở mục "Đăng thẳng trên facebook.com"
    # trong `fb_selectors.py`.

    def _www_owner(self, page) -> str:
        """Đang thao tác dưới danh nghĩa ai? Đọc chữ trong ô soạn bài trang chủ.

        Chữ của nút có kèm tên: "What's on your mind, Giraffe Menswear?". Đây là
        cách đọc danh tính rẻ nhất — không phải mở menu, không phải điều hướng.
        """
        loc = _first_visible(page, S.WWW_HOME_COMPOSER_ENTRY, timeout_ms=10_000)
        if loc is None:
            return ""
        try:
            return (loc.inner_text() or "").replace("​", "").strip()
        except Exception:
            return ""

    @staticmethod
    def _owner_name(blob: str) -> str:
        """Rút tên hồ sơ ra khỏi chữ của ô soạn bài.

        "What's on your mind, Giraffe Menswear?" -> "Giraffe Menswear".
        Không có dấu phẩy thì chịu, trả về rỗng — thà không biết còn hơn đoán bừa
        một cái tên rồi bấm chuyển sang hồ sơ lạ.
        """
        blob = (blob or "").replace("​", "").strip()
        if "," not in blob:
            return ""
        return blob.split(",")[-1].strip().strip("?").strip()

    @staticmethod
    def _name_matches(want: str, blob: str) -> bool:
        """Tên Page có nằm trong chuỗi đọc được không (so nới lỏng, không dấu ​)."""
        want = (want or "").strip().lower()
        blob = (blob or "").replace("​", "").strip().lower()
        return bool(want) and want in blob

    # Bấm "See more profiles" tối đa ngần này lần khi hộp thoại không có ô tìm.
    PROFILE_MORE_CLICKS = 5

    @staticmethod
    def _profile_row_selectors(name: str) -> list:
        """Mọi cách bấm được vào một hồ sơ, gộp cả hai nơi Facebook liệt kê nó.

        HAI NƠI, HAI KIỂU NHÃN KHÁC HẲN NHAU (đo 07/09/2026):
          • menu avatar — `aria-label="Switch to <tên>"`;
          • hộp thoại "Your profiles & Pages" — `aria-label="<tên>"`, có thể kèm
            hậu tố `, 68 notifications` / `, currently selected`.
        Chỉ dùng kiểu đầu là engine tìm ra Page trong hộp thoại rồi đứng im.
        """
        # Tên Page có thể chứa dấu nháy kép (hiếm) — thoát trước khi nhét vào
        # bộ chọn CSS, không thì selector vỡ và ném lỗi khó hiểu.
        esc = name.replace("\\", "\\\\").replace('"', '\\"')
        return ([tpl.format(name=esc) for tpl in S.WWW_SWITCH_ROW_TPL]
                + [tpl.format(name=esc) for tpl in S.WWW_DIALOG_ROW_TPL])

    def _find_profile_row(self, page, name: str):
        """Tìm nút "Switch to <name>" trong bộ chuyển hồ sơ. Trả locator hoặc None.

        Ba tầng, dừng ngay khi thấy:
      ① menu avatar (vài hồ sơ gần đây) → ② hộp thoại "See all profiles" →
      ③ **gõ tên vào ô tìm của hộp thoại**.

        Tầng ③ là thứ trước đây thiếu và làm hỏng cả đường dự phòng: hộp thoại chỉ
        liệt kê ~10 hồ sơ đầu, tài khoản quản lý hàng chục Page thì Page thứ 11 trở
        đi không bao giờ hiện ra, và app báo "không tìm thấy hồ sơ" dù Page vẫn ở đó.

        Khớp tên vẫn là khớp CHÍNH XÁC (`aria-label="Switch to <tên>"`) — nới thành
        khớp một phần là mở đường đăng nhầm sang Page có tên là tiền tố của Page khác.
        """
        rows = self._profile_row_selectors(name)

        row = _first_visible(page, rows, timeout_ms=6_000)
        if row is not None:
            return row

        # ② Menu chỉ hiện vài hồ sơ gần đây; phần còn lại nằm sau nút này.
        more = _first_visible(page, S.WWW_SEE_ALL_PROFILES, timeout_ms=4_000)
        if more is not None:
            more.click()
            page.wait_for_timeout(4_000)
            row = _first_visible(page, rows, timeout_ms=8_000)
            if row is not None:
                return row

        # ③ Ô tìm trong hộp thoại — đường DUY NHẤT tới các hồ sơ nằm ngoài 10 mục đầu.
        box = _first_visible(page, S.WWW_PROFILE_SEARCH, timeout_ms=6_000)
        if box is not None:
            for term in self._search_terms(name):
                try:
                    box.click()
                    box.fill("")
                    # `type()` chứ không `fill()`: hộp thoại lọc theo sự kiện bàn
                    # phím, ghi thẳng vào DOM thì danh sách không đổi.
                    box.type(term, delay=25)
                except Exception as e:      # noqa: BLE001
                    _log(f"[FB] Không gõ được vào ô tìm hồ sơ: {e}")
                    break
                page.wait_for_timeout(2_500)
                row = _first_visible(page, rows, timeout_ms=6_000)
                if row is not None:
                    _log(f"[FB] Tìm thấy hồ sơ '{name}' qua ô tìm (từ khoá: {term!r}).")
                    return row
            return None

        # ④ Không có ô tìm thì bung dần danh sách.
        for _ in range(self.PROFILE_MORE_CLICKS):
            btn = _first_visible(page, S.WWW_SEE_MORE_PROFILES, timeout_ms=2_500)
            if btn is None:
                break
            try:
                btn.click()
            except Exception:
                break
            page.wait_for_timeout(2_000)
            row = _first_visible(page, rows, timeout_ms=3_000)
            if row is not None:
                return row
        return None

    @staticmethod
    def _search_terms(name: str) -> list:
        """Từ khoá gõ vào ô tìm: tên đầy đủ trước, rồi vài từ đầu.

        Tên rút gọn để phòng ca Facebook hiện tên có hậu tố lạ (dấu ​, emoji) làm
        bộ lọc không khớp chuỗi đầy đủ. Việc CHỌN vẫn khớp tên chính xác nên rút
        gọn từ khoá không làm tăng rủi ro bấm nhầm.
        """
        name = (name or "").strip()
        terms = [name]
        words = name.split()
        for n in (3, 2, 1):
            short = " ".join(words[:n]).strip(" -–—·,|")
            if short and short not in terms and len(short) >= 3:
                terms.append(short)
        return terms

    @staticmethod
    def _visible_profiles_hint(page) -> str:
        """Liệt kê tên hồ sơ Facebook ĐANG hiện, để người dùng thấy sai tên chỗ nào.

        Không có phần này thì câu báo lỗi chỉ nói "không tìm thấy", người dùng
        không biết tên thật viết khác ở đâu (thừa dấu cách, khác hoa thường, tên
        Page đã đổi...).
        """
        try:
            # HAI nguồn tên: menu avatar ("Switch to <tên>") và hàng trong hộp
            # thoại (aria-label là chính TÊN, kèm hậu tố ", 68 notifications").
            # Chỉ đọc nguồn đầu thì lúc hộp thoại đang mở sẽ ra danh sách RỖNG —
            # đúng lúc người dùng cần nhìn tên nhất.
            names = page.evaluate(
                """() => {
                    const out = [];
                    for (const e of document.querySelectorAll('[aria-label^="Switch to "]'))
                        out.push(e.getAttribute('aria-label').slice(10).trim());
                    for (const e of document.querySelectorAll('[role=dialog] [role=listitem] [role=button][aria-label]'))
                        out.push(e.getAttribute('aria-label').split(',')[0].trim());
                    return [...new Set(out.filter(Boolean))].slice(0, 12);
                }"""
            )
        except Exception:
            return ""
        if not names:
            return ""
        return (" Facebook đang hiện các hồ sơ: "
                + ", ".join(f"'{n}'" for n in names) + ".")

    def _switch_profile(self, page, name: str) -> None:
        """Chuyển sang hồ sơ Page tên `name` bằng menu avatar góc phải."""
        _safe_goto(page, S.FB_HOME)
        page.wait_for_timeout(5_000)
        self._check_session(page)

        current = self._www_owner(page)
        if self._name_matches(name, current):
            _log(f"[FB] Đang ở sẵn hồ sơ '{name}' — khỏi chuyển.")
            return
        # Nhớ hồ sơ ban đầu để trả về sau khi đăng xong. Chỉ ghi LẦN ĐẦU: các lượt
        # sau `current` đã là Page vừa đăng, ghi đè là mất đường về.
        if not getattr(self, "_www_home", ""):
            self._www_home = current

        self._click(page, S.WWW_AVATAR_BUTTON, "nút avatar (menu hồ sơ)")
        page.wait_for_timeout(2_500)

        row = self._find_profile_row(page, name)
        if row is None:
            raise FBError(
                f"Không tìm thấy hồ sơ '{name}' trong menu chuyển tài khoản của "
                "Facebook. Tài khoản này có thể không quản lý Page đó, hoặc tên "
                "Page trong app khác với tên hiển thị trên Facebook."
                f"{self._visible_profiles_hint(page)} "
                f"Ảnh chụp màn hình: {self._screenshot('www_switch_missing')}"
            )

        row.click()
        page.wait_for_timeout(8_000)
        self._check_session(page)

        got = self._www_owner(page)
        if not self._name_matches(name, got):
            raise FBError(
                f"Đã bấm chuyển sang '{name}' nhưng Facebook vẫn đang ở "
                f"'{got or 'không rõ'}'. App KHÔNG đăng để tránh lên nhầm Page. "
                f"Ảnh chụp màn hình: {self._screenshot('www_switch_failed')}"
            )
        _log(f"[FB] Đã chuyển sang hồ sơ '{name}'.")

    def _restore_profile(self, page) -> None:
        """Trả hồ sơ về tài khoản ban đầu. Best-effort, KHÔNG được ném lỗi.

        Bỏ qua bước này thì mọi việc sau đó đều lệch: `list_pages()` đọc theo tài
        khoản đang thao tác, và lượt đăng kế tiếp bắt đầu từ một hồ sơ lạ.
        """
        home = self._owner_name(getattr(self, "_www_home", ""))
        if not home:
            self._www_home = ""
            return
        try:
            self._switch_profile(page, home)
        except Exception as e:      # noqa: BLE001
            _log(f"[FB] Không trả được hồ sơ về '{home}': {e}")
        finally:
            self._www_home = ""

    def _open_www_composer(self, page, media: list) -> None:
        """Mở hộp thoại 'Create post' trên trang chủ facebook.com.

        Có media thì bấm thẳng "Photo/video" — nút này vừa mở hộp thoại vừa bung
        hộp chọn file, nên `_upload_media` bắt luôn được `file_chooser` trong cùng
        cú bấm. Bài chỉ có chữ thì bấm ô soạn bài.
        """
        self._dismiss_popups(page)
        if media:
            self._upload_media(
                page, media,
                [],                       # cấm đường input ẩn, xem _upload_media
                "nút 'Photo/video' trên trang chủ Facebook",
                triggers=S.WWW_HOME_PHOTO_VIDEO,
                ready=S.WWW_DIALOG_MEDIA_READY)
        else:
            self._click(page, S.WWW_HOME_COMPOSER_ENTRY, "ô soạn bài trên trang chủ")
            page.wait_for_timeout(3_000)

        if _first_visible(page, S.WWW_DIALOG, timeout_ms=15_000) is None:
            raise FBError(_ui_changed_msg("hộp thoại 'Create post' của Facebook",
                                          self._screenshot("www_no_dialog")))

    def _verify_www_owner(self, page, want: str) -> None:
        """Đối chiếu Page ngay TRONG hộp thoại trước khi gõ chữ.

        Cùng lý do với `_open_composer`: đăng nhầm Page là kiểu hỏng âm thầm tệ
        nhất của luồng này. Hộp thoại cho hai tín hiệu độc lập — link
        `aria-label="<Tên>'s Timeline"` và chữ mờ "What's on your mind, <Tên>?".
        """
        blob = ""
        loc = _first_visible(page, S.WWW_DIALOG_OWNER, timeout_ms=8_000)
        if loc is not None:
            try:
                blob += (loc.get_attribute("aria-label") or "") + " "
            except Exception:
                pass
        try:
            blob += page.locator(S.WWW_DLG).first.inner_text() or ""
        except Exception:
            pass

        if not blob.strip():
            raise FBError(
                "Không đọc được hộp thoại soạn bài đang đăng dưới tên Page nào — "
                "app KHÔNG đăng vì có thể lên nhầm Page. "
                f"Ảnh chụp màn hình: {self._screenshot('www_owner_unknown')}")
        if not self._name_matches(want, blob):
            raise FBError(
                f"Hộp thoại soạn bài không phải của Page '{want}'. App KHÔNG đăng "
                "để tránh lên nhầm Page. "
                f"Ảnh chụp màn hình: {self._screenshot('www_owner_mismatch')}")

    @staticmethod
    def _www_cta_on(page) -> bool:
        """Hộp thoại đã mọc nút 'Send message' chưa?

        Dùng `count()` chứ KHÔNG dùng `is_visible()`: đo được nút này nằm dưới
        vùng cuộn của hộp thoại (y≈1171 trên màn 1080) nên Playwright coi là
        không nhìn thấy dù CTA đã gắn đủ.
        """
        for sel in S.WWW_CTA_CHIP:
            try:
                if page.locator(sel).count() > 0:
                    return True
            except Exception:
                continue
        return False

    def _attach_cta_www(self, page) -> None:
        """Bật 'Get messages' qua menu '...' của hộp thoại facebook.com.

        Fail-closed y như `_attach_cta`: không thấy nút 'Send message' mọc ra thì
        ném lỗi, KHÔNG đăng ra bài thiếu nút.
        """
        if self._www_cta_on(page):
            _log("[FB] Nút 'Gửi tin nhắn' đã bật sẵn trong hộp thoại — bỏ qua.")
            return

        for attempt in range(1, CTA_CLICK_TRIES + 1):
            try:
                self._click(page, S.WWW_DIALOG_MORE, "nút '...' của hộp thoại")
                page.wait_for_timeout(2_500)
                self._click(page, S.WWW_MENU_GET_MESSAGES, "mục 'Get messages'")
            except FBError as e:
                _log(f"[FB] Bật CTA (facebook.com) lần {attempt} lỗi: {e}")
            page.wait_for_timeout(4_000)

            if self._www_cta_on(page):
                _log(f"[FB] CTA đã gắn (nút 'Send message' hiện sau {attempt} lần).")
                return
            _log(f"[FB] Bật CTA (facebook.com) lần {attempt} chưa ăn.")

        raise FBError(
            "Đã chọn 'Get messages' trong hộp thoại của Facebook nhưng nút 'Gửi "
            "tin nhắn' không được gắn vào bài. Bài CHƯA được đăng. "
            f"Ảnh chụp màn hình: {self._screenshot('www_cta_failed')}")

    def _click_in_view(self, page, selectors, what: str, timeout_ms: int = 15_000):
        """Bấm nút NẰM TRỌN TRONG KHUNG NHÌN.

        Hộp thoại facebook.com KHÔNG gỡ bước trước khỏi DOM khi sang bước sau — nó
        đẩy bước cũ ra ngoài màn hình (toạ độ x âm). Vì thế lúc nào cũng có hai
        nút "Next", và `_click_lowest` sẽ chọn đúng cái đã chết. Lọc theo khung
        nhìn là cách phân biệt duy nhất đo được.
        """
        deadline = time.time() + timeout_ms / 1000
        while True:
            try:
                vw, vh = page.evaluate("() => [innerWidth, innerHeight]")
            except Exception:
                vw, vh = 1920, 1080
            for sel in selectors:
                loc = page.locator(sel)
                try:
                    n = loc.count()
                except Exception:
                    continue
                for i in range(n):
                    el = loc.nth(i)
                    try:
                        box = el.bounding_box()
                    except Exception:
                        continue
                    if not box or box["width"] == 0:
                        continue
                    if (box["x"] >= 0 and box["y"] >= 0
                            and box["x"] + box["width"] <= vw
                            and box["y"] + box["height"] <= vh):
                        el.click()
                        page.wait_for_timeout(1_500)
                        return el
            if time.time() >= deadline:
                raise FBError(_ui_changed_msg(what, self._screenshot(_safe_name(what))))
            page.wait_for_timeout(1_000)

    def _turn_off_boost(self, page) -> None:
        """Tắt công tắc 'Boost this post…' ở bước cuối (Facebook BẬT SẴN).

        App tuyệt đối không được tự mở luồng quảng cáo mất tiền cho người dùng.
        Tắt không được thì ghi CẢNH BÁO và đăng tiếp — bài đăng vẫn là thứ người
        dùng yêu cầu, còn công tắc này chỉ dẫn sang luồng quảng cáo (còn phải qua
        bước thanh toán riêng).
        """
        js = """(pattern) => {
            const re = new RegExp(pattern, 'i');
            const dlg = document.querySelector('[role=dialog]');
            if (!dlg) return 'no-dialog';
            const row = [...dlg.querySelectorAll('[role=button]')]
                .find(e => re.test((e.innerText || '').trim()));
            if (!row) return 'no-boost-row';
            const rb = row.getBoundingClientRect();
            const sw = [...dlg.querySelectorAll('[role=switch]')].find(s => {
                const r = s.getBoundingClientRect();
                return r.width > 0 && r.top > rb.top - 20 && r.top < rb.bottom + 100;
            });
            if (!sw) return 'no-switch';
            if (/off|tắt/i.test(sw.getAttribute('aria-label') || '')) return 'already-off';
            sw.click();
            return 'clicked';
        }"""
        try:
            result = page.evaluate(js, S.WWW_BOOST_ROW_TEXT)
        except Exception as e:      # noqa: BLE001
            result = f"loi: {e}"
        page.wait_for_timeout(1_500)
        if result == "clicked":
            _log("[FB] Đã TẮT công tắc quảng cáo 'Boost this post'.")
        elif result in ("no-boost-row", "already-off", "no-switch"):
            _log(f"[FB] Không cần tắt quảng cáo ({result}).")
        else:
            _log(f"[FB] CẢNH BÁO: không tắt được công tắc quảng cáo ({result}). "
                 "Kiểm tra lại trong Trình quản lý quảng cáo sau khi đăng.")

    def _finish_www(self, page) -> None:
        """Đi hết các bước 'Next' rồi bấm 'Post'.

        Số bước KHÔNG cố định — video dọc đi qua màn 'Reel settings', ảnh thì ít
        bước hơn. Nên bấm Next tới khi thấy nút đăng, giống cách `_post_reels` dò
        bước Chia sẻ.
        """
        for _ in range(6):
            self._dismiss_popups(page)
            try:
                self._click_in_view(page, S.WWW_PUBLISH, "nút Đăng", 4_000)
                return
            except FBError:
                pass                    # chưa tới bước cuối, bấm Next đi tiếp
            self._click_in_view(page, S.WWW_NEXT, "nút 'Next' của hộp thoại")
            page.wait_for_timeout(6_000)
            self._turn_off_boost(page)
        raise FBError(
            "Đi qua các bước của hộp thoại Facebook nhưng không tới được nút Đăng. "
            f"Ảnh chụp màn hình: {self._screenshot('www_stuck')}")

    def _post_www(self, target: dict, caption: str, media: list, cta: bool) -> str:
        """Đăng bài bằng giao diện thường của facebook.com (đường dự phòng)."""
        page = self._page
        want = (target.get("name") or "").strip()
        if not want:
            raise FBError(
                "Đường dự phòng cần TÊN Page để chuyển hồ sơ, mà Page này chỉ có "
                "mã asset. Hãy nạp lại danh sách Page thay vì nhập mã tay.")

        try:
            self._switch_profile(page, want)
            self._open_www_composer(page, media)
            self._verify_www_owner(page, want)

            # Cùng thứ tự với `_post_feed`: media -> caption -> CTA. Hàng nút của
            # hộp thoại dựng lại khi nội dung đổi, gắn CTA trước là mất.
            if caption:
                self._type_text(page, S.WWW_DIALOG_TEXT_INPUT, caption,
                                "ô nhập nội dung của hộp thoại Facebook")
            if cta:
                self._attach_cta_www(page)

            self._finish_www(page)
            return self._wait_published_www(page)
        finally:
            self._restore_profile(page)

    def _wait_published_www(self, page) -> str:
        """Chờ hộp thoại soạn bài đóng lại — dấu hiệu đã đăng trên facebook.com.

        KHÔNG dùng `_wait_published` ở đây: nó dò chuỗi xác nhận của Business
        Suite và coi việc quay về `business.facebook.com` là xong. Trên
        facebook.com thì không có cả hai thứ đó, nên nó sẽ chờ hết 3 phút rồi báo
        "không chắc đã đăng" trong khi bài đã lên.
        """
        deadline = time.time() + PUBLISH_TIMEOUT_MS / 1000
        while time.time() < deadline:
            if _first_visible(page, S.WWW_DIALOG, timeout_ms=2_000) is None:
                page.wait_for_timeout(3_000)
                return _post_url(page.url)
            time.sleep(POLL_INTERVAL_S)

        raise FBPublishUncertainError(
            "Đã bấm Đăng trên facebook.com nhưng hộp thoại soạn bài không đóng sau "
            "3 phút. Hãy mở Page kiểm tra xem bài đã lên chưa TRƯỚC KHI đăng lại, "
            f"tránh đăng trùng. Ảnh chụp màn hình: {self._screenshot('www_publish_timeout')}"
        )

    def _click_lowest(self, page, selectors, what: str, timeout_ms: int = 12_000):
        """Bấm nút NẰM THẤP NHẤT trong số các nút cùng tên.

        Cần thiết ở Reels: mũi tên ">" của bộ chọn thumbnail cũng mang accessible
        name "Next", còn nút đi tiếp thật thì nằm ở thanh dưới cùng. Chọn theo
        toạ độ y lớn nhất là cách phân biệt bền nhất — không phụ thuộc thứ tự DOM
        hay class băm.
        """
        if _first_visible(page, selectors, timeout_ms=timeout_ms) is None:
            raise FBError(_ui_changed_msg(what, self._screenshot(_safe_name(what))))

        best, best_y = None, -1.0
        for sel in selectors:
            loc = page.locator(sel)
            try:
                n = loc.count()
            except Exception:
                continue
            for i in range(n):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    box = el.bounding_box()
                except Exception:
                    continue
                if box and box["y"] > best_y:
                    best, best_y = el, box["y"]

        if best is None:
            raise FBError(_ui_changed_msg(what, self._screenshot(_safe_name(what))))
        best.click()
        page.wait_for_timeout(1_500)
        return best

    def _post_reels(self, target: dict, caption: str, media: list,
                    cta: bool = False) -> str:
        page = self._page
        self._open_composer(S.BIZ_REELS_COMPOSER, target)

        self._upload_media(page, media[:1], S.REELS_FILE_INPUT,
                           "nút 'Add Video' của Reels", triggers=S.REELS_ADD_VIDEO)

        # Chờ Facebook quét bản quyền xong ("Your video is safe to publish!").
        # Bấm Next sớm hơn thì nó lặng lẽ không chuyển bước.
        if _first_visible(page, S.REELS_READY_MARKERS, timeout_ms=120_000) is None:
            _log("[FB] Không thấy thông báo 'safe to publish' — vẫn đi tiếp.")

        if caption:
            self._type_text(page, S.REELS_TEXT_INPUT, caption, "ô mô tả Reels")

        # KHÁC bài Feed: Reels VẪN bật được nút CTA khi có video (đã đo:
        # aria-disabled="false" sau khi upload). Bài Feed thì ngược lại.
        if cta:
            self._attach_cta(page)

        return self._finish_reel_wizard(page)

    def _finish_reel_wizard(self, page) -> str:
        """Đi hết Create → Edit → Share của trình tạo Reel rồi bấm Chia sẻ.

        Dùng chung cho `_post_reels` VÀ cho bài Feed mà Business Suite tự đổi
        thành Reel — hai chỗ đó tới đây với cùng một màn hình.
        """
        # Chờ Facebook quét bản quyền xong. `_post_reels` đã chờ từ trước nên ở
        # đó câu này về ngay; đường Feed-bị-đổi-thành-Reel thì đây là chỗ chờ DUY
        # NHẤT — bấm Next sớm hơn là nó lặng lẽ không chuyển bước.
        if _first_visible(page, S.REELS_READY_MARKERS, timeout_ms=120_000) is None:
            _log("[FB] Không thấy thông báo 'safe to publish' — vẫn đi tiếp.")

        # Bấm Next tới khi thấy mục chọn lịch đăng, thay vì đếm số lần bấm cố
        # định — số bước đổi theo biến thể giao diện.
        for _ in range(6):
            if _first_visible(page, S.REELS_SHARE_STEP_MARKERS, timeout_ms=3_000) is not None:
                break
            self._dismiss_popups(page)
            self._click_lowest(page, S.REELS_NEXT, "nút 'Next' của Reels")
            page.wait_for_timeout(6_000)
        else:
            raise FBError(
                "Đi qua các bước của Reels nhưng không tới được bước Chia sẻ. "
                f"Ảnh chụp màn hình: {self._screenshot('reels_stuck')}"
            )

        self._click_lowest(page, S.REELS_PUBLISH, "nút 'Share' của Reels",
                           timeout_ms=15_000)
        return self._wait_published(page)

    def _wait_published(self, page) -> str:
        """Chờ xác nhận đăng xong, trả về URL bài (rỗng nếu không đọc được).

        Không coi việc thiếu URL là lỗi: nhiều biến thể chỉ hiện toast rồi quay
        về danh sách bài, không điều hướng tới bài mới.
        """
        deadline = time.time() + PUBLISH_TIMEOUT_MS / 1000
        while time.time() < deadline:
            if _first_visible(page, S.PUBLISH_SUCCESS_MARKERS, timeout_ms=2_000) is not None:
                # Reels hiện hộp thoại "Reel processing" kèm nút Done — đóng lại,
                # không thì lượt đăng Page kế tiếp bị modal này chắn ngang.
                done = _first_visible(page, S.PUBLISH_DONE_BUTTON, timeout_ms=4_000)
                if done is not None:
                    try:
                        done.click()
                        page.wait_for_timeout(1_500)
                    except Exception:
                        pass
                return _post_url(page.url)
            url = _post_url(page.url)
            if url:
                return url
            # Composer đóng lại và quay về Business Suite cũng là dấu hiệu xong.
            if "composer" not in url and "business.facebook.com" in url:
                return ""
            time.sleep(POLL_INTERVAL_S)

        raise FBPublishUncertainError(
            "Đã bấm Đăng nhưng không thấy xác nhận sau 3 phút. Hãy mở Page kiểm tra "
            "xem bài đã lên chưa TRƯỚC KHI đăng lại, tránh đăng trùng. "
            f"Ảnh chụp màn hình: {self._screenshot('publish_timeout')}"
        )


# ----------------------------------------------------------- kiểm tra Reels
def check_reels_ready(path: str) -> str:
    """Kiểm video có hợp lệ cho Reels không. Trả về lý do KHÔNG hợp lệ, hoặc "".

    Chạy TRƯỚC khi mở trình duyệt: Facebook chỉ báo lỗi sau khi đã tải xong cả
    video, mất vài phút cho một thứ đo được ngay tại máy.
    """
    try:
        import video_export
        dur = video_export.total_duration([path])
    except Exception as e:      # noqa: BLE001 - đọc được thì tốt, không thì bỏ qua
        _log(f"[FB] Không đọc được thời lượng {path}: {e}")
        return ""

    if dur < REELS_MIN_SEC:
        return f"Reels cần tối thiểu {REELS_MIN_SEC}s, video này chỉ {dur:.1f}s."
    if dur > REELS_MAX_SEC:
        return f"Reels cho tối đa {REELS_MAX_SEC}s, video này dài {dur:.1f}s."

    try:
        from moviepy import VideoFileClip
    except ImportError:
        try:
            from moviepy.editor import VideoFileClip   # moviepy 1.x
        except ImportError:
            return ""
    try:
        with VideoFileClip(path) as clip:
            w, h = clip.size
    except Exception:
        return ""
    if h <= w:
        return f"Reels cần video DỌC (9:16), video này là {w}×{h}."
    return ""


def human_pause(lo: float = 20.0, hi: float = 60.0) -> None:
    """Nghỉ ngẫu nhiên giữa hai lần đăng.

    Đăng liên tiếp lên nhiều Page trong vài giây là mẫu hành vi Facebook đánh dấu
    là bot. Ngẫu nhiên hoá để nhịp không đều đặn như máy.
    """
    time.sleep(random.uniform(lo, hi))
