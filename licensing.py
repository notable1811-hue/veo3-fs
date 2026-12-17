"""Cổng bản quyền theo hạn thuê — xác thực NGOẠI TUYẾN, không cần máy chủ.

File `license.key` nằm cạnh `app.py` chứa một chuỗi:

    VEO3.<payload base64url>.<chữ ký base64url>

`payload` là JSON `{"customer", "expires", "issued"}`; chữ ký là **Ed25519** ký
trên đúng chuỗi payload đã mã hoá. Khoá công khai nhúng ở `PUBLIC_KEY_HEX` bên
dưới; khoá riêng chỉ nằm ở máy người bán (xem `tools/make_license.py`).

Dùng `cryptography` — thư viện này đã có sẵn trong bản đóng gói
(`build/requirements.lock.txt`), không phải thêm phụ thuộc mới.

BẬT / TẮT
---------
`PUBLIC_KEY_HEX` để RỖNG nghĩa là **chưa bật** cổng bản quyền: `check()` luôn
trả về hợp lệ. Nhờ vậy chạy từ mã nguồn khi phát triển không cần license. Muốn
bật cho bản bán ra: chạy `tools/make_license.py keygen` rồi dán khoá công khai
in ra vào đây.

GIỚI HẠN — nói thẳng
--------------------
Bản đóng gói ship file `.py` đọc được, nên người dùng biết lập trình HOÀN TOÀN
có thể sửa file này để bỏ qua kiểm tra. Cơ chế này chặn việc chia sẻ tuỳ tiện và
tự hết hạn đúng chu kỳ thuê — nó KHÔNG chống được người cố tình bẻ khoá. Muốn
cứng hơn phải biên dịch mã (Nuitka/Cython) hoặc kiểm tra trực tuyến.
"""

from __future__ import annotations

import base64
import json
from datetime import date, datetime
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
LICENSE_FILE = APP_DIR / "license.key"

# Dán khoá công khai (hex, 64 ký tự) do `tools/make_license.py keygen` in ra.
# Để rỗng = KHÔNG kiểm tra bản quyền.
PUBLIC_KEY_HEX = ""

PREFIX = "VEO3"


class LicenseError(Exception):
    """Không dùng để chặn luồng — `check()` bắt hết và trả về kết quả."""


# ------------------------------------------------------------------ mã hoá
def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(txt: str) -> bytes:
    return base64.urlsafe_b64decode(txt + "=" * (-len(txt) % 4))


def encode(payload: dict, sign) -> str:
    """Ghép chuỗi license. `sign` là hàm bytes -> bytes (chữ ký Ed25519).

    Chữ ký ký trên CHUỖI ĐÃ MÃ HOÁ chứ không phải trên dict: hai lần
    `json.dumps` có thể ra thứ tự khoá khác nhau và làm chữ ký hết khớp.
    """
    body = _b64e(json.dumps(payload, sort_keys=True,
                            separators=(",", ":")).encode("utf-8"))
    return f"{PREFIX}.{body}.{_b64e(sign(body.encode('ascii')))}"


# ------------------------------------------------------------------ kiểm tra
def _verify(text: str) -> dict:
    """Trả về payload nếu chữ ký đúng; ném LicenseError nếu không."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PublicKey,
    )

    parts = text.strip().split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        raise LicenseError("Mã bản quyền sai định dạng.")
    _, body, sig = parts

    try:
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC_KEY_HEX))
    except ValueError as e:
        raise LicenseError(f"Khoá công khai trong app bị hỏng: {e}") from e

    try:
        pub.verify(_b64d(sig), body.encode("ascii"))
    except (InvalidSignature, ValueError) as e:
        raise LicenseError("Mã bản quyền không hợp lệ (chữ ký sai).") from e

    try:
        return json.loads(_b64d(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise LicenseError("Không đọc được nội dung mã bản quyền.") from e


def check(path: Path | None = None) -> dict:
    """Kết quả kiểm tra bản quyền. KHÔNG bao giờ ném lỗi.

    Trả về dict:
      `ok`        — được phép chạy hay không
      `enforced`  — cổng bản quyền có đang bật không
      `customer`  — tên khách hàng trên giấy phép ("" nếu chưa bật)
      `expires`   — ngày hết hạn dạng YYYY-MM-DD ("" nếu chưa bật)
      `days_left` — số ngày còn lại (âm nếu đã hết hạn, None nếu chưa bật)
      `reason`    — lý do bị từ chối, chuỗi rỗng nếu hợp lệ
    """
    base = {"ok": True, "enforced": False, "customer": "", "expires": "",
            "days_left": None, "reason": ""}
    if not PUBLIC_KEY_HEX:
        return base                      # chưa bật -> chạy tự do

    base["enforced"] = True
    path = path or LICENSE_FILE

    def deny(reason: str) -> dict:
        return {**base, "ok": False, "reason": reason}

    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return deny(f"Không tìm thấy file bản quyền:\n{path}")

    try:
        payload = _verify(text)
    except LicenseError as e:
        return deny(str(e))
    except Exception as e:               # noqa: BLE001 - lưới an toàn cuối
        return deny(f"Lỗi khi đọc bản quyền: {e}")

    try:
        expires = datetime.strptime(str(payload.get("expires", "")),
                                    "%Y-%m-%d").date()
    except ValueError:
        return deny("Ngày hết hạn trên bản quyền không hợp lệ.")

    left = (expires - date.today()).days
    out = {**base, "customer": str(payload.get("customer", "")),
           "expires": expires.isoformat(), "days_left": left}
    if left < 0:
        return {**out, "ok": False,
                "reason": f"Bản quyền đã hết hạn ngày {expires:%d/%m/%Y}."}
    return out
