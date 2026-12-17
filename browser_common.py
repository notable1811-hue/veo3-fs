"""Hạ tầng dùng chung cho mọi engine điều khiển trình duyệt (Flow, Facebook…).

Tách ra từ `flow_engine.py` khi thêm `fb_engine.py`: hai engine khác nhau hoàn
toàn ở phần "lái trang web", nhưng GIỐNG HỆT nhau ở phần khó nhất — cách mở
Chrome, cách nhốt Playwright vào một luồng, cách nhận ra trình duyệt đã chết.
Đây là mã đã chạy production nên copy-paste sang engine mới là tự chuốc lấy hai
bản phân kỳ dần theo thời gian.

Hai quyết định kiến trúc quan trọng (chi tiết xem docstring `flow_engine.py`):

1. TỰ chạy `chrome.exe` rồi KẾT NỐI qua CDP, KHÔNG để Playwright tự mở trình
   duyệt. Playwright mở thì Chrome mang cờ automation (`--enable-automation`,
   `navigator.webdriver=true`) và các trang đăng nhập lớn (Google, Facebook) sẽ
   chặn. Tự chạy như trình duyệt thường + `--remote-debugging-port` thì không lộ.

2. Toàn bộ vòng đời browser nằm trong ĐÚNG MỘT luồng nền. Streamlit chạy lại
   script mỗi tương tác và có thể đổi luồng; Playwright bản sync không cho dùng
   một đối tượng browser từ nhiều luồng.
"""

from __future__ import annotations

import os
import queue
import socket
import subprocess
import threading
import time
import urllib.request
from concurrent.futures import Future
from pathlib import Path

# Thư mục gốc dự án (nơi đặt file này) — dùng chung cho mọi engine.
BASE_DIR = Path(__file__).resolve().parent
PROFILES_DIR = BASE_DIR / "profiles"
OUTPUTS_DIR = BASE_DIR / "outputs"
DEBUG_DIR = OUTPUTS_DIR / "debug"

NAV_TIMEOUT_MS = 60_000     # chờ tải trang
# Nhịp "bơm" kết nối Playwright khi engine rảnh mà đang có luồng phụ. ĐO THẬT
# (16/11/2026, `scratchpad/diag_flow3/4.py`): hai kết nối CDP cùng một Chrome,
# kết nối A đứng im (Python chặn ở `queue.get()`) và đang mở Flow → mọi trang Flow
# mở ở kết nối B treo `goto` tới hết giờ (12/12 lượt). Cho A gọi
# `wait_for_timeout` đều đặn → 12/12 lượt vào được trong < 0,5 giây.
IDLE_PUMP_S = 0.25


class LaunchError(Exception):
    """Không mở được trình duyệt. Engine cụ thể sẽ bọc lại thành lỗi của nó.

    Cố tình KHÔNG kế thừa `FlowError`/`FBError`: module này không được biết gì về
    các engine dùng nó. Cả hai engine đều bắt mọi lỗi ở bước khởi động rồi bọc
    qua `wrap_launch_error()` nên thông báo tới người dùng vẫn như cũ.
    """


# Tên lớp lỗi của Playwright khi kết nối CDP đứt. Bắt theo TÊN chứ không import:
# lỗi nằm trong `playwright._impl._errors` (module nội bộ, đường dẫn đổi theo
# phiên bản), import trực tiếp là tự chuốc lấy lỗi vỡ khi nâng cấp.
_DEAD_BROWSER_MARKERS = ("TargetClosed", "Disconnected", "BrowserClosed")


def is_dead_browser_error(e: BaseException) -> bool:
    name = type(e).__name__
    if any(m in name for m in _DEAD_BROWSER_MARKERS):
        return True
    msg = str(e)
    return "has been closed" in msg or "Target page, context or browser" in msg


LOG_FILE = BASE_DIR / "logs" / "app.log"


def log(msg: str):
    """Ghi log AN TOÀN ra CẢ console LẪN `logs/app.log`.

    Console: Windows dùng cp1252 nên `print` chuỗi có dấu tiếng Việt sẽ ném
    UnicodeEncodeError và có thể làm hỏng cả tác vụ đang chạy.

    File: BẮT BUỘC phải có. Trước đây hàm này CHỈ `print`, mà stdout thì chạy
    `run.bat` mới vào được `logs/app.log`; chạy `streamlit run` trực tiếp là log
    bay ra console rồi mất. Hậu quả thật (15/08/2026): một lỗi ghép ảnh không để
    lại dấu vết nào, phải đi đọc ảnh chụp màn hình mới lần ra nguyên nhân.

    Mọi lỗi ghi file đều bị nuốt: một lỗi trong LOG không bao giờ được phép làm
    hỏng tác vụ đang chạy.
    """
    try:
        print(msg)
    except Exception:
        try:
            print(msg.encode("ascii", "replace").decode("ascii"))
        except Exception:
            pass
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {msg}\n")
    except Exception:
        pass


# ------------------------------------------------------------------ selector
def first_visible(page, selectors, timeout_ms=4_000):
    """Thử lần lượt danh sách selector dự phòng, trả về locator đầu tiên nhìn thấy.

    Trả về None nếu không selector nào xuất hiện trong thời gian chờ.
    """
    deadline = time.time() + timeout_ms / 1000
    while time.time() < deadline:
        for sel in selectors:
            loc = page.locator(sel).first
            try:
                if loc.is_visible():
                    return loc
            except Exception:
                continue
        time.sleep(0.25)
    return None


def first_present(page, selectors, timeout_ms=4_000):
    """Như first_visible nhưng chỉ cần phần tử TỒN TẠI (dùng cho input file ẩn)."""
    deadline = time.time() + timeout_ms / 1000
    while time.time() < deadline:
        for sel in selectors:
            loc = page.locator(sel).first
            try:
                if loc.count() > 0:
                    return loc
            except Exception:
                continue
        time.sleep(0.25)
    return None


def safe_name(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in name).strip("_") or "user"


def safe_goto(page, url):
    """goto chịu được redirect giữa chừng.

    Cả Flow lẫn Facebook đều hay đá qua trang đăng nhập rồi quay lại; Playwright
    coi việc điều hướng bị cắt ngang là lỗi, còn ở đây thì không phải.
    """
    try:
        page.goto(url, wait_until="domcontentloaded")
    except Exception as e:
        msg = str(e)
        if ("interrupted by another navigation" in msg
                or "ERR_ABORTED" in msg
                or "net::ERR_ABORTED" in msg):
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15_000)
            except Exception:
                pass
        else:
            raise


# ------------------------------------------------------------------- Chrome
def find_chrome():
    """Tìm đường dẫn chrome.exe trên máy Windows."""
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                     "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
                     "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""),
                     "Google", "Chrome", "Application", "chrome.exe"),
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


def free_port() -> int:
    """Lấy một cổng TCP còn trống."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_cdp(port: int, timeout_s: int = 30):
    """Chờ tới khi endpoint gỡ lỗi của Chrome trả lời."""
    deadline = time.time() + timeout_s
    url = f"http://127.0.0.1:{port}/json/version"
    last = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return
        except Exception as e:
            last = e
            time.sleep(0.4)
    raise LaunchError(f"Chrome không mở cổng gỡ lỗi kịp thời. Chi tiết: {last}")


def kill_proc(proc):
    """Tắt Chrome đã tự chạy (kèm cây tiến trình con) — best effort."""
    if proc is None:
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True, check=False,
        )
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass


def wrap_launch_error(e: Exception) -> str:
    msg = str(e)
    if "Executable doesn't exist" in msg or "channel" in msg.lower():
        return (
            "Không mở được Chrome. Hãy chắc chắn đã cài Google Chrome, hoặc chạy "
            "`playwright install chromium` rồi bỏ channel='chrome'. Chi tiết: " + msg
        )
    if "ProcessSingleton" in msg or "in use" in msg.lower():
        return (
            "Profile Chrome của user này đang bị một cửa sổ khác chiếm. Hãy đóng hết "
            "cửa sổ Chrome đang dùng profile đó rồi thử lại. Chi tiết: " + msg
        )
    return "Mở trình duyệt thất bại: " + msg


def launch_chrome(user_dir: Path, headless: bool = False):
    """Chạy chrome.exe với profile riêng + cổng CDP, chờ cổng sẵn sàng.

    Trả về `(proc, port)`. Ném `LaunchError` nếu máy không có Chrome.
    """
    chrome = find_chrome()
    if not chrome:
        raise LaunchError(
            "Không tìm thấy Google Chrome trên máy. Hãy cài Chrome rồi thử lại."
        )

    # KHÔNG thêm cờ automation — xem lý do ở docstring đầu file.
    port = free_port()
    args = [
        chrome,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--start-maximized",
        # Cờ HIỆU NĂNG (không phải cờ automation): chạy song song nhiều luồng thì
        # chỉ một cửa sổ được ở trên cùng — không có 3 cờ này Chrome hãm timer /
        # vẽ của các cửa sổ bị che, Flow chậm cập nhật kết quả.
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
    ]
    if headless:
        args.append("--headless=new")
    proc = subprocess.Popen(args)
    try:
        wait_cdp(port, timeout_s=30)
    except Exception:
        kill_proc(proc)
        raise
    return proc, port


class ThreadedBrowser:
    """Vòng đời Chrome + CDP nhốt trong một luồng nền, kèm hàng đợi lệnh.

    Lớp con phải đặt:
      - `GONE_MSG`  : thông báo tiếng Việt khi trình duyệt đã đóng
      - `HOME_URL`  : trang mở sẵn lúc khởi động
    và cài đè `_gone_error(msg)` / `_launch_error(msg)` để trả về đúng lớp lỗi
    của engine đó (UI phân nhánh theo lớp lỗi nên không thể dùng lỗi chung).
    """

    GONE_MSG = "Cửa sổ trình duyệt đã đóng."
    HOME_URL = "about:blank"

    # Số luồng phụ đang mở trên TOÀN tiến trình — xem `_serve`.
    _lanes_active = 0
    _LANES_LOCK = threading.Lock()

    def __init__(self, profile_name: str, headless: bool = False, attach_to=None):
        """`attach_to` = engine CHÍNH đang chạy → engine này là LUỒNG PHỤ: nối CDP
        vào chính Chrome đó (cùng profile, cùng phiên đăng nhập) và mở một CỬA SỔ
        riêng, thay vì chạy Chrome thứ hai (profile đang bị chiếm, không mở được).
        """
        self.profile_name = profile_name
        self.headless = headless
        self._attach_to = attach_to
        self._tasks: "queue.Queue[tuple]" = queue.Queue()
        self._ready = Future()
        self._closed = False
        self._cdp_port = None
        # Cờ huỷ hợp tác — xem `request_cancel()`. Luồng phụ DÙNG CHUNG cờ của
        # engine chính: nút Dừng cắt mọi luồng của lô cùng lúc.
        self._cancel = attach_to._cancel if attach_to is not None else threading.Event()
        # Gán TRƯỚC khi luồng chạy: `_run_loop` mới là chỗ đặt giá trị thật, nhưng
        # `alive()` phải đọc được thuộc tính này ở mọi thời điểm.
        self._chrome_proc = None
        suffix = "-lane" if attach_to is not None else ""
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"{type(self).__name__}-{profile_name}{suffix}",
            daemon=True,
        )
        self._thread.start()
        # Chặn tới khi browser mở xong (hoặc mở lỗi thì raise ngay).
        self._ready.result()

    # -------------------------------------------------------- lỗi của engine
    def _gone_error(self, msg: str) -> Exception:
        raise NotImplementedError

    def _launch_error(self, msg: str) -> Exception:
        raise NotImplementedError

    def _profile_dir(self) -> Path:
        return PROFILES_DIR / safe_name(self.profile_name)

    # ------------------------------------------------------------- vòng đời
    def _run_loop(self):
        """Mở browser rồi xử lý lệnh tuần tự cho tới khi nhận tín hiệu đóng.

        Luồng phụ được ĐẾM ngay từ đầu (trước cả lúc nối CDP): chính lượt `goto`
        đầu tiên của nó đã cần các engine khác đang bơm kết nối (xem IDLE_PUMP_S).
        """
        lane = self._attach_to is not None
        if lane:
            with ThreadedBrowser._LANES_LOCK:
                ThreadedBrowser._lanes_active += 1
        try:
            self._run_loop_inner()
        finally:
            if lane:
                with ThreadedBrowser._LANES_LOCK:
                    ThreadedBrowser._lanes_active -= 1

    def _run_loop_inner(self):
        from playwright.sync_api import sync_playwright

        self._chrome_proc = None
        self._pw = None
        lane = self._attach_to is not None
        try:
            PROFILES_DIR.mkdir(parents=True, exist_ok=True)
            DEBUG_DIR.mkdir(parents=True, exist_ok=True)

            if lane:
                # LUỒNG PHỤ: không chạy Chrome, nối vào Chrome của engine chính.
                port = self._attach_to._cdp_port
                if not port or not self._attach_to.alive():
                    raise RuntimeError("Trình duyệt chính chưa mở hoặc đã đóng.")
            else:
                self._chrome_proc, port = launch_chrome(self._profile_dir(), self.headless)
            self._cdp_port = port

            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            ctx = (self._browser.contexts[0] if self._browser.contexts
                   else self._browser.new_context())
            self._ctx = ctx
            if lane:
                self._page = self._open_window(ctx)
            else:
                self._page = ctx.pages[0] if ctx.pages else ctx.new_page()
            self._page.set_default_timeout(NAV_TIMEOUT_MS)
            safe_goto(self._page, self.HOME_URL)
            self._ready.set_result(True)
        except Exception as e:   # mở browser thất bại
            if lane:
                # TUYỆT ĐỐI không kill: `_chrome_proc` của luồng phụ là None, nhưng
                # cứ để rõ ràng — Chrome này thuộc engine chính.
                try:
                    if self._pw is not None:
                        self._pw.stop()
                except Exception:
                    pass
            else:
                kill_proc(self._chrome_proc)
            self._ready.set_exception(self._launch_error(wrap_launch_error(e)))
            return

        self._serve(lane)

    def _serve(self, lane: bool):
        while True:
            try:
                fn, fut = self._tasks.get(timeout=IDLE_PUMP_S)
            except queue.Empty:
                # Đang có luồng phụ: engine RẢNH vẫn phải "bơm" kết nối Playwright
                # của mình, không thì trang mở ở kết nối KHÁC treo điều hướng (xem
                # IDLE_PUMP_S). Không có luồng phụ thì giữ nguyên như cũ: ngủ chờ.
                if ThreadedBrowser._lanes_active > 0:
                    self._pause(0.001)
                continue
            if fn is None:      # tín hiệu đóng
                try:
                    if lane:
                        # Luồng phụ CHỈ đóng cửa sổ của mình rồi ngắt kết nối.
                        # KHÔNG `browser.close()`, KHÔNG `kill_proc` — làm thế là
                        # giết luôn Chrome của engine chính (đã dính khi dò UI:
                        # đóng nhầm tab và Chrome của User1 thoát hẳn).
                        try:
                            self._page.close()
                        except Exception:
                            pass
                        self._pw.stop()
                    else:
                        try:
                            self._browser.close()
                        except Exception:
                            pass
                        self._pw.stop()
                        kill_proc(self._chrome_proc)
                finally:
                    fut.set_result(True)
                return
            try:
                fut.set_result(fn())
            except Exception as e:
                # Chrome chết GIỮA CHỪNG một tác vụ dài. Đổi sang lỗi "đã đóng"
                # của engine để UI báo được việc cần làm, thay vì đẩy nguyên
                # TargetClosedError của Playwright ra màn hình.
                if is_dead_browser_error(e) or not self.alive():
                    e = self._gone_error(self.GONE_MSG)
                fut.set_exception(e)

    def _pause(self, seconds: float) -> None:
        """Chờ BẰNG Playwright (`wait_for_timeout`) thay cho `time.sleep`.

        CHỈ gọi trong luồng nền của engine. `wait_for_timeout` chạy vòng sự kiện của
        kết nối nên các thông điệp CDP vẫn được xử lý trong lúc chờ; `time.sleep`
        thì đứng im hoàn toàn — và khi chạy song song nhiều luồng, một kết nối đứng
        im làm trang của kết nối khác treo điều hướng (đo 16/11/2026). Trang lỗi /
        đã đóng thì lùi về `time.sleep`.
        """
        try:
            self._page.wait_for_timeout(max(1, int(seconds * 1000)))
        except Exception:
            time.sleep(seconds)

    def _open_window(self, ctx):
        """Mở trang của luồng phụ trong một CỬA SỔ MỚI (không phải tab).

        Tab nền bị Chrome coi là ẩn (`visibilityState=hidden`, rAF dừng) và Flow
        có thể ngừng cập nhật kết quả; cửa sổ riêng thì vẫn "hiện". Không tạo được
        cửa sổ (bản Chrome lạ) thì lùi về tab thường.
        """
        try:
            cdp = self._browser.new_browser_cdp_session()
            with ctx.expect_page(timeout=15_000) as info:
                cdp.send("Target.createTarget",
                         {"url": "about:blank", "newWindow": True})
            return info.value
        except Exception as e:
            log(f"[browser] Không mở được cửa sổ riêng cho luồng phụ ({e}); dùng tab.")
            return ctx.new_page()

    def alive(self) -> bool:
        """Trình duyệt của engine này còn sống không.

        CHỈ hỏi `subprocess` — KHÔNG đụng tới Playwright — nên gọi được từ luồng
        Streamlit mà không phạm quy tắc "mọi lời gọi Playwright nằm trong luồng nền".
        Luồng phụ không có tiến trình riêng: hỏi Chrome của engine chính.
        """
        if self._attach_to is not None:
            return not self._closed and self._attach_to.alive()
        if self._closed or self._chrome_proc is None:
            return False
        return self._chrome_proc.poll() is None

    # ------------------------------------------------------------- huỷ tác vụ
    # Ba hàm dưới CHỈ đụng `threading.Event` — KHÔNG đụng Playwright — nên gọi
    # được từ luồng Streamlit, y hệt lý do của `alive()`.
    #
    # Huỷ ở đây là HỢP TÁC: engine tự kiểm cờ tại các vòng chờ kết quả (nhịp 2s)
    # rồi ném lỗi huỷ. KHÔNG cắt ngang được một lời gọi Playwright đang chạy dở
    # (vd `click(timeout=8_000)`), nên lúc đang ở giai đoạn setup, huỷ có thể mất
    # tới ~8–16 giây; ở giai đoạn chờ kết quả — chiếm gần hết thời gian của một
    # lượt tạo — thì ≤ 2 giây.
    def request_cancel(self) -> None:
        """Yêu cầu dừng tác vụ đang chạy trong luồng nền."""
        self._cancel.set()

    def clear_cancel(self) -> None:
        """Xoá cờ huỷ. Gọi MỘT LẦN trước cả lô, đừng gọi trước từng mục — cờ đặt
        vào lúc giữa hai mục sẽ bị xoá mất và lô vẫn chạy tiếp."""
        self._cancel.clear()

    def cancel_requested(self) -> bool:
        return self._cancel.is_set()

    def mark_dead(self) -> None:
        """Đánh dấu engine hỏng mà KHÔNG dọn dẹp.

        Khác `close()`: hàm này trả về ngay. `close()` chờ luồng nền tới 30 giây
        (`self._pw.stop()` trên kết nối đã chết có thể treo), gọi nó đồng bộ ở
        đường phục hồi sẽ làm đứng hình giao diện.
        """
        self._closed = True

    def _submit(self, fn):
        """Gửi một callable sang luồng nền và chờ kết quả (đồng bộ)."""
        if self._closed:
            raise self._gone_error(self.GONE_MSG)
        # Chặn TRƯỚC khi xếp hàng: trình duyệt chết rồi thì luồng nền sẽ không
        # bao giờ trả kết quả, `fut.result()` bên dưới sẽ treo vô hạn.
        if not self.alive():
            raise self._gone_error(self.GONE_MSG)
        fut: Future = Future()
        self._tasks.put((fn, fut))
        return fut.result()

    def _screenshot(self, tag: str) -> str:
        """Chụp màn hình hiện tại để chẩn đoán khi lỗi. Trả về đường dẫn file."""
        path = DEBUG_DIR / f"{safe_name(self.profile_name)}_{tag}_{int(time.time())}.png"
        try:
            self._page.screenshot(path=str(path), full_page=True)
        except Exception:
            return ""
        return str(path)

    def close(self):
        """Đóng browser và dừng luồng nền. Chờ tối đa 30 giây."""
        if self._closed:
            return
        self._closed = True
        fut: Future = Future()
        self._tasks.put((None, fut))
        try:
            fut.result(timeout=30)
        except Exception:
            kill_proc(self._chrome_proc)
