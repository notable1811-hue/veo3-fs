"""Khoi chay VEO3 FS nhu mot ung dung Windows thay vi mot tab trinh duyet.

Chay bang `runtime\\pythonw.exe launcher.py` (khong sinh cua so console). Trinh tu:

    1. Neu app da chay san -> chi mo them mot cua so, khong dung server thu hai.
    2. Chon cong trong, chay Streamlit o che do headless (khong tu mo tab).
    3. Cho `/_stcore/health` tra "ok".
    4. Mo Chrome voi `--app=<url>` -> cua so rieng, KHONG thanh dia chi, KHONG tab.
    5. Nguoi dung dong cua so -> tat sach Streamlit va cac tien trinh con.

Vi khong con console de nhin, MOI loi deu hien ra bang hop thoai Windows va duoc
ghi vao `logs\\app.log`.

LUU Y quan trong: cua so giao dien PHAI dung `--user-data-dir` rieng
(`runtime\\ui-profile`), khong dung chung voi Chrome ca nhan cua nguoi dung, cung
khong dung chung voi `profiles/<user>` ma flow_engine dang chiem:

  - Dung chung ho so voi mot Chrome dang mo thi `chrome.exe` tra ve NGAY LAP TUC
    (no chi nho tien trinh cu mo cua so ho) -> buoc 5 khong con biet luc nao
    nguoi dung dong cua so.
  - Dung chung `profiles/` thi dung do truc tiep voi engine dieu khien Flow.
"""

from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent

# BAT BUOC cho ban portable: Python embeddable dung file `python*._pth`, ma file
# do THAY THE hoan toan sys.path va KHONG them thu muc cua script dang chay (da
# do: chay mot script nam ngay trong thu muc app van khong import duoc module
# ben canh no). Dau '.' trong ._pth tro vao `runtime\`, khong phai thu muc app.
# Khong co dong duoi day thi `import licensing` trong check_license() luon that
# bai o ban dong goi -> cong ban quyen bi bo qua trong im lang.
# `app.py` khong dinh loi nay vi Streamlit tu them thu muc cua no vao sys.path.
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

LOG_DIR = APP_DIR / "logs"
LOG_FILE = LOG_DIR / "app.log"
PORT_FILE = LOG_DIR / "port.txt"
UI_PROFILE = APP_DIR / "runtime" / "ui-profile"

PORT_RANGE = range(8501, 8531)
STARTUP_TIMEOUT = 90          # giay - lan chay dau Streamlit nap kha nhieu thu vien
CREATE_NO_WINDOW = 0x08000000

CHROME_LOCATIONS = (
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
)


# ------------------------------------------------------------------ tien ich

def log(msg: str) -> None:
    """Ghi mot dong vao logs\\app.log. Khong bao gio duoc nem loi."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%H:%M:%S")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {msg}\n")
    except OSError:
        pass


def error_box(msg: str, title: str = "VEO3 FS") -> None:
    """Hop thoai loi - kenh bao loi DUY NHAT khi chay bang pythonw."""
    log("LOI: " + msg.replace("\n", " | "))
    try:
        ctypes.windll.user32.MessageBoxW(0, msg, title, 0x10)   # MB_ICONERROR
    except Exception:
        pass


def log_tail(n: int = 15) -> str:
    """Vai dong cuoi cua log, de nhet thang vao hop thoai loi."""
    try:
        lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-n:])


# ------------------------------------------------------------------ cong / suc khoe

def health_ok(port: int, timeout: float = 1.0) -> bool:
    url = f"http://127.0.0.1:{port}/_stcore/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200 and resp.read(8).strip() == b"ok"
    except (urllib.error.URLError, OSError, ValueError):
        return False


def running_port() -> int | None:
    """Cong cua ban app dang chay san, hoac None."""
    try:
        port = int(PORT_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return port if health_ok(port) else None


def port_in_use(port: int) -> bool:
    """Cong da co ai dung chua.

    Phai thu CA HAI cach. Chi thu bind 127.0.0.1 la khong du: mot server dang
    nghe tren `::` (IPv6 any, chinh la cach Streamlit nghe) VAN cho bind
    127.0.0.1 thanh cong tren Windows -> hai app cung nhan cong 8501 va khong
    biet request roi vao ai. Thu connect thi bat duoc truong hop do.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        if s.connect_ex(("127.0.0.1", port)) == 0:
            return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("", port))
        except OSError:
            return True
    return False


def free_port() -> int | None:
    for port in PORT_RANGE:
        if not port_in_use(port):
            return port
    return None


# ------------------------------------------------------------------ Chrome

def find_chrome() -> Path | None:
    for pattern in CHROME_LOCATIONS:
        path = Path(os.path.expandvars(pattern))
        if path.exists():
            return path
    return None


def open_app_window(chrome: Path, port: int) -> subprocess.Popen:
    UI_PROFILE.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(chrome),
        f"--app=http://127.0.0.1:{port}",
        f"--user-data-dir={UI_PROFILE}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1500,950",
    ]
    log("Mo cua so app: " + " ".join(cmd[1:]))
    return subprocess.Popen(cmd)


# ------------------------------------------------------------------ ban quyen

def check_license() -> bool:
    """True neu duoc phep chay. Hien hop thoai va ghi log khi bi tu choi.

    Cong ban quyen TAT khi `licensing.PUBLIC_KEY_HEX` rong (chay tu ma nguon
    luc phat trien). Loi khi nap module licensing thi CHO CHAY - mot loi lap
    trinh o day khong nen khoa cung app cua khach da tra tien.
    """
    try:
        import licensing
        res = licensing.check()
    except Exception as exc:                       # noqa: BLE001
        log(f"Bo qua kiem tra ban quyen (loi noi bo): {exc}")
        return True

    if not res["enforced"]:
        log("Ban quyen: chua bat")
        return True
    if res["ok"]:
        log(f"Ban quyen: {res['customer']}, con {res['days_left']} ngay")
        return True

    # Dung tieng Viet CO DAU o rieng hop thoai nay: `res["reason"]` von co dau
    # (den tu licensing.py) nen tron voi chu khong dau se rat chap va. MessageBoxW
    # la ham wide-char nen hien dung.
    error_box(
        res["reason"] + "\n\n"
        "Hãy liên hệ nơi cung cấp VEO3 FS để được cấp file license.key mới,\n"
        "rồi đặt file đó cạnh VEO3.bat.",
        title="VEO3 FS — Bản quyền",
    )
    return False


# ------------------------------------------------------------------ Streamlit

def start_streamlit(port: int) -> subprocess.Popen:
    """Chay Streamlit an, ghi toan bo output vao logs\\app.log.

    Dung python.exe chu KHONG dung sys.executable: launcher chay bang pythonw.exe,
    ma pythonw khong co stdout that -> thu vien nao lo print ra la nem loi.
    CREATE_NO_WINDOW van dam bao khong co cua so den nao hien len.
    """
    py = Path(sys.executable).with_name("python.exe")
    if not py.exists():
        py = Path(sys.executable)

    cmd = [
        str(py), "-m", "streamlit", "run", "app.py",
        "--server.port", str(port),
        # headless=true la thu chan Streamlit tu mo tab trinh duyet - chinh la
        # cai ta muon bo. Cung tat luon man hinh hoi email lan dau.
        "--server.headless=true",
    ]
    log("Chay: " + " ".join(cmd))
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    out = open(LOG_FILE, "a", encoding="utf-8", errors="replace")
    return subprocess.Popen(
        cmd, cwd=str(APP_DIR), stdout=out, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
    )


def wait_ready(proc: subprocess.Popen, port: int) -> bool:
    deadline = time.time() + STARTUP_TIMEOUT
    while time.time() < deadline:
        if health_ok(port, timeout=0.7):
            return True
        if proc.poll() is not None:      # Streamlit chet giua chung
            return False
        time.sleep(0.5)
    return False


def kill_tree(proc: subprocess.Popen) -> None:
    """Tat Streamlit va MOI tien trinh con.

    Bat buoc dung /T: Streamlit de tien trinh con, `proc.terminate()` chi giet
    tien trinh cha va de lai server con giu cong.
    """
    if proc.poll() is not None:
        return
    try:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       creationflags=CREATE_NO_WINDOW,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=15)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


# ------------------------------------------------------------------ main

def main() -> int:
    os.chdir(APP_DIR)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log("=" * 60)
    log(f"Khoi chay VEO3 FS tu {APP_DIR}")

    if not (APP_DIR / "app.py").exists():
        error_box("Khong tim thay app.py.\n\nThu muc app co ve bi thieu file.\n"
                  "Hay xoa thu muc nay va giai nen lai file ZIP.")
        return 1

    chrome = find_chrome()
    if chrome is None:
        error_box(
            "Khong tim thay Google Chrome tren may nay.\n\n"
            "VEO3 FS bat buoc phai co Chrome that de dang nhap va dieu khien\n"
            "Google Flow. Hay cai Chrome roi mo lai app:\n\n"
            "    https://www.google.com/chrome/"
        )
        return 1
    log(f"Chrome: {chrome}")

    # --- ban quyen: chan TRUOC khi ton cong suc khoi dong Streamlit.
    if not check_license():
        return 1

    # --- app da chay san? Chi mo them cua so, dung dung server thu hai.
    port = running_port()
    if port is not None:
        log(f"App da chay o cong {port} - chi mo them cua so")
        open_app_window(chrome, port)
        return 0

    port = free_port()
    if port is None:
        error_box(f"Khong con cong trong nao trong khoang "
                  f"{PORT_RANGE.start}-{PORT_RANGE.stop - 1}.\n\n"
                  "Hay khoi dong lai may roi thu lai.")
        return 1
    log(f"Cong: {port}")

    proc = start_streamlit(port)

    if not wait_ready(proc, port):
        kill_tree(proc)
        error_box(
            "App khong khoi dong duoc.\n\n"
            f"Xem chi tiet trong:\n{LOG_FILE}\n\n"
            "Vai dong cuoi cua log:\n" + (log_tail() or "(log trong)") + "\n\n"
            "Gui file log nay cho nguoi quan tri nhom."
        )
        return 1

    try:
        PORT_FILE.write_text(str(port), encoding="utf-8")
    except OSError:
        pass
    log("App san sang")

    try:
        window = open_app_window(chrome, port)
        # Cua so app dung ho so rieng nen day la tien trinh Chrome that:
        # no song den luc nguoi dung dong cua so.
        window.wait()
        log("Nguoi dung da dong cua so app")
    finally:
        kill_tree(proc)
        try:
            PORT_FILE.unlink()
        except OSError:
            pass
        log("Da tat app")

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:                       # luoi an toan cuoi cung
        error_box(f"Loi khong mong doi khi khoi chay app:\n\n"
                  f"{type(exc).__name__}: {exc}\n\nXem them: {LOG_FILE}")
        sys.exit(1)
