"""
Xoá watermark (sparkle Gemini/Veo) ở góc dưới bên phải ảnh & video của Flow.

CÁCH LÀM: KHỬ ALPHA (unblend), KHÔNG "bôi lại" cả một ô.
    Sparkle là một hình sao 4 cánh **bán trong suốt** ghép lên ảnh theo công thức
        obs = (1 - α)·bg + α·W          (W = trắng 255, α ≈ 0.32 ở lõi)
    Biết α thì tính NGƯỢC được nền thật:
        bg  = (obs − α·W) / (1 − α)
    Nhờ vậy **vân gỗ/vải bên dưới được giữ nguyên**. Trước đây ta che nguyên ô
    ~150px rồi cv2.inpaint -> trên nền có vân sẽ thành mảng mờ loang rất xấu.

Số liệu đo được từ ảnh thật (xem `calibrate_alpha_template`):
    - glyph sao ~48px, α lõi ≈ 0.30–0.32, overlay đúng là TRẮNG thuần.
    - vị trí thay đổi theo độ phân giải -> KHÔNG hardcode, mà DÒ bằng matched filter.

Bản đồ α chuẩn (template) nằm ở `wm_alpha.npy` cạnh file này. Nếu Google đổi hình
dạng/độ đậm watermark, chạy lại `calibrate_alpha_template()` để sinh template mới.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

_INSET_LOCK = threading.Lock()   # xem `_save_inset` — lô chạy song song

# --- Template alpha của sparkle ----------------------------------------------
ALPHA_TPL_PATH = Path(__file__).with_name("wm_alpha.npy")
TPL_WIN = 72             # cạnh cửa sổ template (chứa glyph 48px + quầng sáng)
TPL_GLYPH = 48           # cạnh glyph trong template
OVERLAY_WHITE = 255.0    # màu overlay (đã kiểm chứng: trắng thuần)

# --- Bảng vị trí đã học theo cỡ ảnh ------------------------------------------
# Vị trí watermark là TẤT ĐỊNH theo cỡ ảnh: đo trên 55 mẫu 768×1376 cho ra đúng
# (98, 98) với ĐỘ LỆCH CHUẨN 0.00. Chỗ *nào* không hề bất định — chỉ khâu xác
# thực bằng hình dạng α mới hỏng trên nền khó (xem `_find_watermark`). Vì vậy ta
# học vị trí từ những lần dò CHẮC CHẮN rồi dùng nó làm mỏ neo cho các ảnh mà xác
# thực không kết luận được.
INSET_TBL_PATH = Path(__file__).with_name("wm_inset.json")
LEARN_CORR_MIN = 0.60    # chỉ học vị trí từ lần dò có tương quan cao
LEARN_MIN_SAMPLES = 3    # cần ngần này mẫu đồng thuận mới tin
# Sai lệch (px) vẫn coi là CÙNG một vị trí khi đếm mẫu.
#
# VÌ SAO PHẢI CÓ (ca thật 17/08/2026): bản cũ đòi khớp ĐÚNG TỪNG PIXEL, lệch 1px là
# reset đếm về 1. Vị trí watermark tất định nhưng khâu dò có nhiễu ±1–2px, nên chỉ
# cần một mẫu lệch trong lô là bảng tụt xuống dưới ngưỡng và NHÁNH DỰ PHÒNG TẮT.
# Đo được: chạy `calibrate_insets()` chốt n=8, rồi chạy `audit_samples()` xong bảng
# tụt về n=2 — tự tay vô hiệu hoá thứ đáng lẽ cứu được 8 ảnh còn watermark.
LEARN_INSET_TOL = 2

# --- Ước lượng α chịu được nêm sáng -------------------------------------------
# `_alpha_field` dựng nền bằng cv2.inpaint; TELEA lan giá trị từ biên vào trong
# mặt nạ nên khi cạnh glyph có vệt cháy sáng (đèn neon), nền dựng ra SÁNG HƠN cả
# glyph -> α kẹp về ~0 -> tương quan sụp còn 0.19 (ảnh nền sạch được 0.86).
# Phép MỞ hình thái loại đốm nhỏ hơn kernel mà GIỮ NGUYÊN cấu trúc sáng lớn, nên
# không dính lỗi đó. Đo trên 4 ảnh thật: inpaint 0.19–0.23 -> opening+lọc cháy
# sáng 0.40–0.43.
OPEN_KSIZE = 65          # > glyph 48px để phép mở nuốt trọn ngôi sao
SAT_LEVEL = 246          # pixel từ mức này coi như cháy sáng -> loại khỏi phép so

# --- Dò vị trí sparkle --------------------------------------------------------
SEARCH_W_FRAC = 0.30     # ROI góc dưới-phải: 30% chiều rộng
SEARCH_H_FRAC = 0.22     # và 22% chiều cao
# Glyph gần như LUÔN 48px ở mọi độ phân giải (đã kiểm: 720p → 2400p đều khớp
# tỉ lệ 1.0). Cho phép vài tỉ lệ lân cận phòng khi Google đổi, KHÔNG mở rộng quá
# vì tỉ lệ lạ dễ khớp nhầm vào chi tiết cảnh -> tạo vệt sao giả rất xấu.
MATCH_SCALES = (1.0,)
# Ngưỡng điểm matched-filter chỉ để LỌC THÔ chỗ đáng chấm — cố tình để thấp, vì
# sparkle thật nhiều khi chỉ được 0.33 (đo trên ảnh thật) trong khi vệt sáng của
# cảnh ăn tới 0.70. LÁ CHẮN CHÍNH là tương quan hình α + dải α ở dưới.
MATCH_MIN_CANON = 0.20   # trong vùng kỳ vọng (ít thứ tranh chấp -> nới tay)
MATCH_MIN_WIDE = 0.30    # trên cả góc dưới-phải
# Điểm matched-filter (tophat) KHÔNG đủ tin để chọn: đo trên ảnh thật, một vệt sáng
# của cảnh cách sparkle ~40px vẫn ăn điểm cao hơn (0.70 so với 0.40) rồi qua luôn
# vòng xác thực -> khử nhầm chỗ, watermark còn nguyên. Nên lấy NHIỀU đỉnh rồi chấm
# lại tất cả bằng tương quan hình α (thật: 0.64–0.83, giả: 0.45–0.52 — tách rõ).
MATCH_TOPN = 8           # số đỉnh giữ lại mỗi vùng tìm
NMS_FRAC = 0.5           # bán kính triệt tiêu quanh mỗi đỉnh (× cạnh cửa sổ)
# Vị trí kỳ vọng: watermark cách mép phải/đáy ~105px ở MỌI độ phân giải đã đo
# (97–121px), vì glyph có kích thước cố định chứ không co giãn theo ảnh.
CANON_INSET = 105
# Sparkle thật rất ổn định ở α ≈ 0.28–0.34; siết dải này là cách phân biệt tốt
# nhất với chi tiết sáng của cảnh (thường cho α > 0.6) -> tránh "khử" nhầm.
ALPHA_CORE_MIN = 0.15
ALPHA_CORE_MAX = 0.45
# Trường α tại chỗ nghi ngờ phải GIỐNG HÌNH ngôi sao của template tới mức này.
# (Nền nhiều vân làm nhiễu ước lượng nên không đặt quá cao; dải α ở trên mới là
# tiêu chí siết chính.)
SHAPE_CORR_MIN = 0.40
# Ứng viên nằm XA vị trí kỳ vọng phải khớp CHẮC hơn mới được nhận — chi tiết cảnh
# đạt tới 0.52 nên 0.40 là quá lỏng khi ở xa.
SHAPE_CORR_FAR = 0.55
CANON_NEAR = 25          # bán kính (px) coi là "quanh vị trí kỳ vọng"
# Ngưỡng cho NHÁNH DỰ PHÒNG (chỉ chạy khi đã biết chính xác vị trí theo cỡ ảnh).
# Nới được vì rủi ro lớn nhất — khử nhầm chỗ rồi in ra vệt sao giả — đã bị loại
# bằng việc GHIM vị trí, không còn phải đoán. 0.30 nằm dưới mức đo được của các
# ảnh hỏng (0.40–0.43) nên có biên an toàn, mà nền trơn không watermark chỉ cho
# 0.03–0.10 nên vẫn chặn được.
FALLBACK_CORR_MIN = 0.30
FB_ALPHA_MIN, FB_ALPHA_MAX = 0.15, 0.75
# Rà vị trí: quét thô quanh mỗi ứng viên rồi tinh chỉnh từng pixel ở ứng viên thắng.
# Chỉ ±3px như trước là KHÔNG đủ: đỉnh matched-filter lệch tới 5–6px so với tâm thật.
REFINE_TOL, REFINE_STEP = 6, 2
FINE_TOL = 2

# --- Khử & làm sạch -----------------------------------------------------------
EDGE_GRAD_FRAC = 0.18    # ngưỡng gradient α -> vòng viền mảnh cần làm sạch
EDGE_INPAINT_RADIUS = 3
ALPHA_CLAMP = 0.92       # α tối đa cho phép khi chia (tránh chia ~0)

# --- Dự phòng hiếm gặp (cửa sổ khử bị lệch khỏi khung ảnh) --------------------
FALLBACK_INSET = 2.0     # tâm ô cách mép ≈ 2×glyph
FALLBACK_PAD = 8         # đệm quanh glyph
INPAINT_RADIUS = 3


# ============================================================ tiện ích chung
LOG_FILE = Path(__file__).with_name("logs") / "app.log"


def _log(msg: str):
    """Ghi log AN TOÀN ra CẢ console LẪN `logs/app.log`.

    Console: Windows mặc định dùng bảng mã cp1252 nên `print` chuỗi có dấu tiếng
    Việt sẽ ném UnicodeEncodeError ('charmap' codec...). Lỗi đó từng thoát ra tận
    giao diện và làm hỏng cả lượt tạo video, nên phải nuốt lỗi và hạ cấp ASCII.

    File: BẮT BUỘC. App chạy bằng `pythonw.exe` thì KHÔNG có console, nên trước
    đây mọi chẩn đoán watermark bay vào hư không — ca thật 17/08/2026: 5 ảnh giao
    cho khách còn nguyên watermark mà `logs/app.log` không có lấy một dòng, phải
    ngồi dò tay mới ra nguyên nhân.

    KHÔNG import `browser_common` để dùng lại `log()` của nó: module này cố ý độc
    lập, không kéo theo Playwright. Mọi lỗi ghi file đều bị nuốt — một lỗi trong
    LOG không bao giờ được phép làm hỏng lượt tạo ảnh.
    """
    try:
        print(msg)
    except Exception:
        try:
            print(msg.encode("ascii", "replace").decode("ascii"))
        except Exception:
            pass
    try:
        import time as _t
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{_t.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def _load_alpha_tpl():
    """Đọc template α (float32 0..1). Trả None nếu chưa hiệu chỉnh."""
    try:
        import numpy as np
        if not ALPHA_TPL_PATH.exists():
            return None
        A = np.load(str(ALPHA_TPL_PATH)).astype("float32")
        return A if A.ndim == 2 and A.size else None
    except Exception:
        return None


# ------------------------------------------------ bảng vị trí học theo cỡ ảnh
def _load_insets() -> dict:
    """Đọc `wm_inset.json`. Lỗi bất kỳ -> {} (mất bảng chỉ làm mất nhánh dự phòng,
    tuyệt đối không được làm hỏng luồng xoá watermark)."""
    try:
        import json
        if not INSET_TBL_PATH.exists():
            return {}
        data = json.loads(INSET_TBL_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_inset(w: int, h: int, ix: int, iy: int) -> None:
    """Ghi nhận một lần dò CHẮC CHẮN vào bảng vị trí.

    Chỉ chốt vị trí khi đã có `LEARN_MIN_SAMPLES` lần đồng thuận. Lệch trong
    `LEARN_INSET_TOL` px thì coi là CÙNG vị trí (nhiễu của khâu dò) — giữ nguyên vị
    trí đã chốt và tăng đếm. Lệch xa hơn mới reset: lúc đó nhiều khả năng Google
    thật sự đổi chỗ watermark, thà học lại từ đầu còn hơn chốt nhầm rồi khử sai chỗ
    ở mọi ảnh sau đó.
    """
    # KHOÁ + GHI NGUYÊN TỬ: lô chạy song song có nhiều luồng cùng xoá watermark.
    # Không khoá thì hai luồng đọc-sửa-ghi chồng nhau mất phiếu; ghi thẳng thì một
    # luồng đọc trúng file đang ghi dở → `_load_insets()` ra {} → ghi đè bảng
    # chỉ còn một bản ghi (mất cả nhánh dự phòng đã học).
    with _INSET_LOCK:
        _save_inset_locked(w, h, ix, iy)


def _save_inset_locked(w: int, h: int, ix: int, iy: int) -> None:
    try:
        import json
        tbl = _load_insets()
        key = f"{w}x{h}"
        rec = tbl.get(key) or {}

        # ĐẾM PHIẾU theo vị trí thay vì giữ đúng một vị trí + một bộ đếm.
        # Ca thật 17/08/2026: trong 8 mẫu 768×1376 thì 7 mẫu ra (98,98) còn MỘT mẫu
        # dò nhầm ra (119,122); bản cũ để mẫu lạc đó xoá sạch số đếm của đa số, kéo
        # bảng xuống dưới ngưỡng và tắt nhánh dự phòng. Đếm phiếu thì thiểu số
        # không phá được đa số.
        votes = rec.get("votes")
        if not isinstance(votes, dict):     # nâng cấp bản ghi kiểu cũ
            votes = {}
            cur = rec.get("inset")
            if isinstance(cur, list) and len(cur) == 2:
                votes[f"{int(cur[0])},{int(cur[1])}"] = int(rec.get("n", 1))

        # Gộp vào phiếu gần nhất trong dung sai (nhiễu dò ±1–2px là cùng một chỗ).
        target = None
        for k in votes:
            try:
                vx, vy = (int(t) for t in k.split(","))
            except Exception:
                continue
            if abs(vx - ix) <= LEARN_INSET_TOL and abs(vy - iy) <= LEARN_INSET_TOL:
                target = k
                break
        target = target or f"{ix},{iy}"
        votes[target] = int(votes.get(target, 0)) + 1

        top, n_top = max(votes.items(), key=lambda kv: kv[1])
        bx, by = (int(t) for t in top.split(","))
        rec = {"inset": [bx, by], "n": int(n_top), "votes": votes}
        tbl[key] = rec
        tmp = INSET_TBL_PATH.with_name(INSET_TBL_PATH.name + ".tmp")
        tmp.write_text(json.dumps(tbl, indent=1), encoding="utf-8")
        os.replace(tmp, INSET_TBL_PATH)
    except Exception:
        pass          # không ghi được thì thôi, không ảnh hưởng việc xoá watermark


def _known_inset(w: int, h: int):
    """Vị trí đã chốt cho cỡ ảnh này, hoặc None nếu chưa đủ mẫu."""
    rec = _load_insets().get(f"{w}x{h}")
    if not isinstance(rec, dict):
        return None
    ins = rec.get("inset")
    if not (isinstance(ins, list) and len(ins) == 2):
        return None
    if int(rec.get("n", 0)) < LEARN_MIN_SAMPLES:
        return None
    return int(ins[0]), int(ins[1])


def _search_roi(w: int, h: int):
    """Vùng tìm sparkle ở góc dưới-phải (x1, y1, x2, y2)."""
    rw = max(TPL_WIN * 2, int(w * SEARCH_W_FRAC))
    rh = max(TPL_WIN * 2, int(h * SEARCH_H_FRAC))
    return max(0, w - rw), max(0, h - rh), w, h


def _canon_roi(w: int, h: int, tol: int = 55):
    """ROI hẹp quanh vị trí kỳ vọng — dò ở đây TRƯỚC để vật sáng ở xa không tranh."""
    cx, cy = w - CANON_INSET, h - CANON_INSET
    half = TPL_WIN // 2 + tol
    return (max(0, int(cx - half)), max(0, int(cy - half)),
            min(w, int(cx + half)), min(h, int(cy + half)))


def _locate_candidates(img, A, roi=None, min_score: float | None = None,
                       topn: int = MATCH_TOPN):
    """Dò các ứng viên sparkle bằng matched filter trên đáp ứng white-tophat.

    Trả về LIST (cx, cy, win, score) theo toạ độ ẢNH GỐC, **chưa xác thực** — việc
    chấm điểm và chọn là của `_find_watermark`.

    Vì sao nhiều ứng viên: điểm tophat không phân biệt được sparkle với vệt sáng của
    cảnh (đo trên ảnh thật, vệt sáng ăn 0.70 còn sparkle chỉ 0.40). Trước đây hàm này
    chỉ trả đỉnh cao nhất nên sparkle thật KHÔNG BAO GIỜ được chấm tới.
    """
    import cv2
    import numpy as np

    h, w = img.shape[:2]
    x1, y1, x2, y2 = roi if roi else _search_roi(w, h)
    thr_score = MATCH_MIN_WIDE if min_score is None else min_score
    crop = img[y1:y2, x1:x2]
    if crop.size == 0:
        return []
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop

    shape = A / max(float(A.max()), 1e-6)          # chỉ lấy HÌNH DẠNG
    out = []
    for s in MATCH_SCALES:
        win = int(round(TPL_WIN * s))
        if win < 12 or win >= min(gray.shape):
            continue
        # tophat với kernel lớn hơn glyph -> làm nổi đốm sáng nhỏ
        ks = int(round(TPL_GLYPH * s * 1.8)) | 1
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ks, ks))
        top = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, k).astype(np.float32)
        tpl = cv2.resize(shape, (win, win), interpolation=cv2.INTER_AREA)
        try:
            res = cv2.matchTemplate(top, tpl, cv2.TM_CCOEFF_NORMED)
        except Exception:
            continue
        res = np.array(res, copy=True)
        rad = max(2, int(win * NMS_FRAC))
        for _ in range(topn):
            _, mx, _, loc = cv2.minMaxLoc(res)
            if mx < thr_score:
                break
            out.append((x1 + loc[0] + win / 2.0, y1 + loc[1] + win / 2.0,
                        win, float(mx)))
            # triệt tiêu vùng quanh đỉnh vừa lấy để lần sau ra đỉnh KHÁC
            res[max(0, loc[1] - rad):loc[1] + rad,
                max(0, loc[0] - rad):loc[0] + rad] = -1.0
    return out


def _alpha_field(win_bgr, As):
    """Ước lượng TRƯỜNG α trong cửa sổ, GIẢ ĐỊNH ngôi sao nằm đúng theo template.

    Dùng chính template làm mặt nạ để dựng nền (bg) từ các pixel xung quanh — đáng
    tin hơn nhiều so với dò mù bằng tophat (tophat dễ phủ kín ô ở nền sáng, khiến
    inpaint không còn nền để dựng và α ra 0).

        α = (obs − bg) / (255 − bg)

    Nếu ĐÚNG có watermark ở đây: α sẽ có hình ngôi sao giống template.
    Nếu KHÔNG có: nền dựng lại ≈ ảnh gốc -> α ≈ 0 -> tương quan thấp -> bị loại.
    """
    import cv2
    import numpy as np
    m = ((As > 0.04) * 255).astype(np.uint8)
    m = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    bg0 = cv2.inpaint(win_bgr, m, 7, cv2.INPAINT_TELEA).astype(np.float32)
    a = ((win_bgr.astype(np.float32) - bg0)
         / np.clip(OVERLAY_WHITE - bg0, 6, None)).mean(axis=2)
    return np.clip(a, 0, 1)


def _alpha_field_robust(win_bgr, As):
    """Như `_alpha_field` nhưng CHỊU ĐƯỢC vệt cháy sáng sát glyph.

    Trả về `(a, valid)`. Khác biệt cốt lõi: nền dựng bằng PHÉP MỞ hình thái thay
    vì `cv2.inpaint`. Phép mở xoá mọi cấu trúc sáng nhỏ hơn kernel (glyph 48px)
    nhưng giữ nguyên mảng sáng lớn (nêm đèn neon) — trong khi inpaint lại LAN
    chính cái nêm đó vào trong mặt nạ, làm nền sáng hơn glyph và α kẹp về 0.

    `valid` loại pixel cháy sáng: ở đó `obs ≈ 255` nên α không còn quan sát được
    (mọi α đều cho cùng một giá trị), giữ lại chỉ làm nhiễu tương quan.
    """
    import cv2
    import numpy as np
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (OPEN_KSIZE, OPEN_KSIZE))
    bg = cv2.morphologyEx(win_bgr, cv2.MORPH_OPEN, k).astype(np.float32)
    obs = win_bgr.astype(np.float32)
    a = ((obs - bg) / np.clip(OVERLAY_WHITE - bg, 6, None)).mean(axis=2)
    valid = (obs.max(axis=2) < SAT_LEVEL) & (bg.max(axis=2) < SAT_LEVEL)
    return np.clip(a, 0, 1), valid


def _verify_at_robust(img, cx: float, cy: float, win: int, As):
    """Chấm điểm bằng `_alpha_field_robust`. Trả (corr, peak) — KHÔNG xét dải α
    ở đây; ngưỡng do nhánh dự phòng trong `_find_watermark` áp."""
    import numpy as np
    h, w = img.shape[:2]
    x1 = int(round(cx - win / 2)); y1 = int(round(cy - win / 2))
    x1 = max(0, min(x1, w - win)); y1 = max(0, min(y1, h - win))
    patch = img[y1:y1 + win, x1:x1 + win]
    if patch.shape[0] != win or patch.shape[1] != win:
        return 0.0, 0.0
    a, valid = _alpha_field_robust(patch, As)
    m = (As > 0.06) & valid
    if m.sum() < 40:
        return 0.0, 0.0
    x = a[m].astype(np.float64)
    y = As[m].astype(np.float64)
    if x.std() < 1e-6 or y.std() < 1e-6:
        return 0.0, 0.0
    corr = float(np.corrcoef(x, y)[0, 1])
    core = (As > 0.15) & valid
    peak = float(np.percentile(a[core], 80)) if core.sum() > 10 else 0.0
    return corr, peak


def _find_by_known_inset(img, A):
    """Nhánh DỰ PHÒNG: dùng vị trí đã học cho cỡ ảnh này.

    Chỉ chạy khi đường dò chặt đã thất bại. Vì vị trí được GHIM (đo được lệch
    chuẩn 0.00 trên 55 mẫu cùng cỡ), rủi ro "khử nhầm chỗ" — thứ mà toàn bộ hệ
    thống ngưỡng chặt sinh ra để chống — không còn nữa, nên ở đây chỉ cần một dấu
    hiệu YẾU là đủ. Vẫn phải có dấu hiệu: ảnh không hề có watermark cho tương
    quan 0.03–0.10, thấp hơn hẳn ngưỡng 0.30.
    """
    h, w = img.shape[:2]
    ins = _known_inset(w, h)
    if ins is None:
        return None
    cx0, cy0 = w - ins[0], h - ins[1]
    As = _scaled_tpl(A, TPL_WIN)

    best = (-1.0, 0.0, cx0, cy0)
    for dy in range(-FINE_TOL, FINE_TOL + 1):
        for dx in range(-FINE_TOL, FINE_TOL + 1):
            corr, peak = _verify_at_robust(img, cx0 + dx, cy0 + dy, TPL_WIN, As)
            if corr > best[0]:
                best = (corr, peak, cx0 + dx, cy0 + dy)

    corr, peak, bx, by = best
    if corr < FALLBACK_CORR_MIN or not (FB_ALPHA_MIN <= peak <= FB_ALPHA_MAX):
        _log(f"[watermark] Vị trí đã học ({ins[0]},{ins[1]}) cho {w}x{h} nhưng "
             f"không thấy dấu hiệu (hình khớp {corr:.2f}, α={peak:.2f}) -> giữ nguyên.")
        return None
    _log(f"[watermark] Dùng VỊ TRÍ ĐÃ HỌC ({ins[0]},{ins[1]}) cho {w}x{h}: "
         f"sparkle @({int(bx)},{int(by)}), hình khớp {corr:.2f}, α={peak:.2f}.")
    return bx, by, TPL_WIN


def _verify_shape(img, cx: float, cy: float, win: int, A, tol: int = 3,
                  step: int = 1):
    """XÁC THỰC watermark: trường α tại đó phải GIỐNG HÌNH template (tương quan cao)
    và độ đậm hợp lệ. Đây là lá chắn chính chống 'khử' nhầm vào chi tiết của ảnh
    (vốn tạo ra vệt sao giả rất xấu).

    Phép so rất nhạy vị trí (lệch 2px là tương quan tụt mạnh) nên rà thêm ±tol px
    (bước `step`) và trả về offset tốt nhất để CĂN CHUẨN luôn cho bước khử.
    Trả về (ok_alpha, corr, peak, cx_tốt, cy_tốt) — `ok_alpha` CHỈ nói độ đậm α nằm
    trong dải hợp lệ; ngưỡng tương quan do `_find_watermark` áp (khác nhau tuỳ ứng
    viên ở gần hay xa vị trí kỳ vọng).
    """
    As = _scaled_tpl(A, win)          # phóng template MỘT LẦN cho cả vòng quét
    best = (False, -1.0, 0.0, cx, cy)
    for dy in range(-tol, tol + 1, step):
        for dx in range(-tol, tol + 1, step):
            r = _verify_at(img, cx + dx, cy + dy, win, As)
            if r[1] > best[1]:
                best = (r[0], r[1], r[2], cx + dx, cy + dy)
    return best


def _verify_at(img, cx: float, cy: float, win: int, As):
    """Tính (ok_alpha, corr, peak) tại đúng MỘT vị trí. `As` là template ĐÃ phóng."""
    import cv2
    import numpy as np
    h, w = img.shape[:2]
    x1 = int(round(cx - win / 2)); y1 = int(round(cy - win / 2))
    x1 = max(0, min(x1, w - win)); y1 = max(0, min(y1, h - win))
    patch = img[y1:y1 + win, x1:x1 + win]
    if patch.shape[0] != win or patch.shape[1] != win:
        return False, 0.0, 0.0
    a_est = _alpha_field(patch, As)
    # CHỈ so bên TRONG glyph. Vì a_est chỉ khác 0 trong vùng mặt nạ nên nếu so cả
    # cửa sổ thì tương quan luôn cao giả tạo (trùng "hình mặt nạ"). Bên trong glyph
    # template có cấu trúc thật (lõi đậm, cánh nhạt dần) -> vùng nền trơn sẽ KHÔNG
    # khớp, còn watermark thật thì khớp rất cao.
    inside = As > 0.06
    if inside.sum() < 40:
        return False, 0.0, 0.0
    x = a_est[inside].astype(np.float64)
    y = As[inside].astype(np.float64)
    if x.std() < 1e-6 or y.std() < 1e-6:
        return False, 0.0, 0.0
    corr = float(np.corrcoef(x, y)[0, 1])
    peak = float(np.percentile(a_est[As > 0.15], 80)) if (As > 0.15).any() else 0.0
    ok = ALPHA_CORE_MIN <= peak <= ALPHA_CORE_MAX
    return ok, corr, peak


def _find_watermark(img, A):
    """Tìm + XÁC THỰC watermark. Trả về (cx, cy, win) hoặc None.

    Luật quan trọng: **chấm MỌI ứng viên rồi chọn theo tương quan hình α cao nhất**,
    KHÔNG lấy ứng viên thắng ở bước matched-filter. Bước matched-filter chỉ để thu
    hẹp chỗ cần chấm — điểm của nó nói lên "đốm sáng nhỏ", còn tương quan α mới nói
    lên "đúng là ngôi sao bán trong suốt của Flow".

    Đây từng là bug: một vệt sáng của cảnh cách sparkle 40px thắng matched-filter,
    lại vừa đủ qua ngưỡng xác thực (corr 0.49, α 0.40) nên được nhận ngay; vòng căn
    chuẩn chỉ ±3px nên không bao giờ bò sang được sparkle thật (corr 0.81) -> khử vào
    chỗ trống, watermark còn nguyên trên ảnh giao cho khách.

    Ứng viên gồm: vị trí kỳ vọng + top đỉnh ở vùng kỳ vọng + top đỉnh ở cả góc
    dưới-phải. Không ứng viên nào đạt -> None (giữ nguyên ảnh, không bôi bừa).
    """
    h, w = img.shape[:2]
    canon = (w - CANON_INSET, h - CANON_INSET)
    cands = [(float(canon[0]), float(canon[1]), TPL_WIN, 1.0)]
    cands += _locate_candidates(img, A, roi=_canon_roi(w, h),
                                min_score=MATCH_MIN_CANON)
    cands += _locate_candidates(img, A, min_score=MATCH_MIN_WIDE)

    best = None                      # (corr, peak, cx, cy, win)
    seen: list[tuple[float, float]] = []
    for cx, cy, win, _score in cands:
        if any(abs(cx - sx) <= 8 and abs(cy - sy) <= 8 for sx, sy in seen):
            continue                 # trùng chỗ đã chấm
        seen.append((cx, cy))
        ok, corr, peak, bx, by = _verify_shape(
            img, cx, cy, win, A, tol=REFINE_TOL, step=REFINE_STEP)
        if not ok:                   # α ngoài dải -> chắc chắn không phải sparkle
            continue
        if best is None or corr > best[0]:
            best = (corr, peak, bx, by, win)

    if best is None:
        _log("[watermark] Không thấy ứng viên nào có độ đậm hợp lệ.")
        return _find_by_known_inset(img, A)

    # Tinh chỉnh từng pixel quanh ứng viên thắng (bước quét thô là 2px).
    _corr, _peak, bx, by, win = best
    ok, corr, peak, bx, by = _verify_shape(img, bx, by, win, A, tol=FINE_TOL)
    dist = max(abs(bx - canon[0]), abs(by - canon[1]))
    thr = SHAPE_CORR_MIN if dist <= CANON_NEAR else SHAPE_CORR_FAR
    if not ok or corr < thr:
        _log(f"[watermark] Không xác thực được watermark (hình khớp {corr:.2f} < "
              f"{thr:.2f} hoặc α={peak:.2f} ngoài dải).")
        return _find_by_known_inset(img, A)
    _log(f"[watermark] Sparkle @({int(bx)},{int(by)}) cỡ {win}px, "
          f"hình khớp {corr:.2f}, α={peak:.2f}.")
    # Dò chắc chắn -> ghi nhận vị trí cho cỡ ảnh này. Nhờ vậy ảnh ĐẦU TIÊN dò
    # được trong một lô sẽ mở khoá nhánh dự phòng cho các ảnh còn lại cùng lô.
    if corr >= LEARN_CORR_MIN:
        _save_inset(w, h, int(round(w - bx)), int(round(h - by)))
    return bx, by, win


def _scaled_tpl(A, win: int):
    """Phóng template α về cửa sổ 'win' px."""
    import cv2
    return cv2.resize(A, (win, win), interpolation=cv2.INTER_CUBIC).clip(0, 1)


def _edge_mask(As):
    """Vòng viền mảnh (nơi α biến thiên mạnh) — chỗ dễ còn sót contour sau khi khử."""
    import cv2
    import numpy as np
    gx = cv2.Sobel(As, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(As, cv2.CV_32F, 0, 1, ksize=3)
    gm = np.sqrt(gx * gx + gy * gy)
    if gm.max() <= 0:
        return None
    m = ((gm > gm.max() * EDGE_GRAD_FRAC) * 255).astype(np.uint8)
    return cv2.dilate(m, np.ones((3, 3), np.uint8))


def _unblend_window(win_bgr, As, edge, radius=EDGE_INPAINT_RADIUS):
    """Khử alpha trên MỘT cửa sổ ảnh (BGR/RGB đều được) rồi làm sạch viền.

    bg = (obs − α·W)/(1 − α)  -> giữ nguyên vân nền bên dưới.
    """
    import cv2
    import numpy as np
    obs = win_bgr.astype(np.float32)
    a3 = As[..., None]
    rec = (obs - a3 * OVERLAY_WHITE) / np.clip(1.0 - a3, 1.0 - ALPHA_CLAMP, None)
    rec = np.clip(rec, 0, 255)
    if edge is not None:
        rec = cv2.inpaint(rec.astype(np.uint8), edge, radius,
                          cv2.INPAINT_TELEA).astype(np.float32)
    return np.clip(rec, 0, 255).astype(np.uint8)


def _fallback_box(img, w, h, radius=INPAINT_RADIUS, center=None):
    """Dự phòng khi dò hụt: inpaint một ô NHỎ đúng cỡ glyph (không phải ô to như cũ)."""
    import cv2
    import numpy as np
    g = max(16, int(round(TPL_GLYPH * min(w, h) / 768.0)))
    if center is None:
        cx, cy = w - FALLBACK_INSET * g, h - FALLBACK_INSET * g
    else:
        cx, cy = center
    half = g / 2.0 + FALLBACK_PAD
    x1, y1 = max(0, int(cx - half)), max(0, int(cy - half))
    x2, y2 = min(w, int(cx + half)), min(h, int(cy + half))
    if x2 <= x1 or y2 <= y1:
        return img
    mask = np.zeros((h, w), dtype=np.uint8)
    mask[y1:y2, x1:x2] = 255
    return cv2.inpaint(img, mask, radius, cv2.INPAINT_TELEA)


# ================================================================ ẢNH TĨNH
def remove_watermark(src_path: str, dst_path: str | None = None,
                     radius: int = INPAINT_RADIUS) -> str:
    """Xoá sparkle ở góc dưới-phải ảnh bằng KHỬ ALPHA. Trả về đường dẫn ảnh đã xử lý.

    An toàn: thiếu OpenCV/template hoặc lỗi bất kỳ -> trả về src_path nguyên trạng.
    """
    if dst_path is None:
        dst_path = src_path
    try:
        import cv2

        img = cv2.imread(src_path, cv2.IMREAD_COLOR)
        if img is None:
            _log(f"[watermark] Không đọc được ảnh: {src_path}")
            return src_path
        h, w = img.shape[:2]

        A = _load_alpha_tpl()
        if A is None:
            _log("[watermark] Chưa có wm_alpha.npy -> chạy calibrate_alpha_template().")
            return src_path

        hit = _find_watermark(img, A)
        if hit is None:
            return src_path        # không chắc -> KHÔNG đụng vào ảnh
        cx, cy, win = hit
        As = _scaled_tpl(A, win)
        edge = _edge_mask(As)
        x1, y1 = int(round(cx - win / 2)), int(round(cy - win / 2))
        x1, y1 = max(0, min(x1, w - win)), max(0, min(y1, h - win))
        patch = img[y1:y1 + win, x1:x1 + win]
        if patch.shape[:2] != As.shape:
            out = _fallback_box(img, w, h, radius, center=(cx, cy))
            cv2.imwrite(dst_path, out)
            return dst_path

        out = img.copy()
        out[y1:y1 + win, x1:x1 + win] = _unblend_window(patch, As, edge, radius)
        cv2.imwrite(dst_path, out)
        return dst_path
    except Exception as e:
        _log(f"[watermark] Bỏ qua xoá watermark (lỗi: {e})")
        return src_path


# ==================================================================== VIDEO
VIDEO_BASE_SIDE = 720    # cạnh ngắn của video GỐC Flow (720p)


def _find_upscaled(img, A):
    """Dò sparkle trên video Flow đã PHÓNG TO lúc tải (1080p/4K).

    ĐO 09/11/2026 trên 4 video 1080×1920 thật: Flow phóng nguyên bản 720p lên 1.5×
    nên sparkle cũng to 1.5× (cửa sổ 108px) và cách mép ~182px — lệch hẳn khỏi giả
    định "glyph cố định 48px, cách mép ~105px" của ảnh tĩnh, nên `_find_watermark`
    bó tay (hình khớp 0.41). Thu khung về cỡ 720p thì dò lại khớp 0.83–0.91, rồi
    nhân toạ độ/cỡ cửa sổ theo tỉ lệ và căn tinh trên khung đầy đủ.
    """
    import cv2
    h, w = img.shape[:2]
    s = min(w, h) / VIDEO_BASE_SIDE
    if s <= 1.01:
        return None
    _log(f"[watermark] Video {w}x{h}: thử dò theo bản 720p phóng {s:.2f}x.")
    small = cv2.resize(img, (round(w / s), round(h / s)), interpolation=cv2.INTER_AREA)
    hit = _find_watermark(small, A)
    if hit is None:
        return None
    win = int(round(hit[2] * s))
    cx, cy = hit[0] * s, hit[1] * s
    ok, corr, peak, bx, by = _verify_shape(img, cx, cy, win, A, tol=3)
    if ok and corr >= SHAPE_CORR_MIN:
        cx, cy = bx, by
    _log(f"[watermark] Video {w}x{h}: sparkle @({int(cx)},{int(cy)}) cỡ {win}px "
         f"(căn tinh: hình khớp {corr:.2f}, α={peak:.2f}).")
    return cx, cy, win


def remove_watermark_video(src_path: str, dst_path: str | None = None,
                           radius: int = EDGE_INPAINT_RADIUS) -> str:
    """Xoá sparkle trên MỌI khung hình video bằng khử alpha, GIỮ NGUYÊN ÂM THANH.

    Sparkle đứng yên nên chỉ cần dò MỘT LẦN (trên khung trung vị theo thời gian —
    rất sạch vì nền chuyển động bị triệt tiêu), rồi áp cùng template cho mọi khung.
    An toàn: lỗi bất kỳ -> trả về src_path nguyên trạng.
    """
    import os
    import tempfile
    in_place = dst_path is None
    out_path = dst_path or (os.path.splitext(src_path)[0] + "_nowm.mp4")
    clip = new = None
    try:
        import cv2
        import numpy as np
        from moviepy import VideoFileClip

        clip = VideoFileClip(src_path)
        w, h = clip.size
        A = _load_alpha_tpl()

        # Khung trung vị theo thời gian: nền động bị triệt, sparkle tĩnh nổi rõ.
        dur = float(getattr(clip, "duration", 0) or 0)
        frames = []
        for i in range(9):
            t = dur * (i + 0.5) / 9 if dur > 0 else 0.0
            try:
                fr = clip.get_frame(min(t, max(0.0, dur - 1e-3)) if dur > 0 else 0.0)
                frames.append(np.ascontiguousarray(fr))
            except Exception:
                continue
            if dur <= 0:
                break
        if not frames:
            _log("[watermark] Không đọc được khung hình video.")
            return src_path
        med = np.median(np.stack(frames), axis=0).astype(np.uint8)
        med_bgr = cv2.cvtColor(med, cv2.COLOR_RGB2BGR)

        hit = _find_watermark(med_bgr, A) if A is not None else None
        if hit is None and A is not None:
            hit = _find_upscaled(med_bgr, A)
        if hit is None:
            # Không xác thực được -> GIỮ NGUYÊN video (đừng bôi bừa).
            _log("[watermark] Video: không xác thực được watermark -> giữ nguyên.")
            return src_path

        cx, cy, win = hit
        As = _scaled_tpl(A, win)
        edge = _edge_mask(As)
        x1 = max(0, min(int(round(cx - win / 2)), w - win))
        y1 = max(0, min(int(round(cy - win / 2)), h - win))
        _log(f"[watermark] Video: sparkle @({int(cx)},{int(cy)}) cỡ {win}px")

        def _scrub(frame):
            # moviepy trả khung hình CHỈ ĐỌC -> phải sao chép mới ghi đè được.
            out = np.array(frame, copy=True)
            patch = out[y1:y1 + win, x1:x1 + win]
            if patch.shape[:2] == As.shape:
                out[y1:y1 + win, x1:x1 + win] = _unblend_window(
                    patch, As, edge, radius)
            return out

        try:
            new = clip.image_transform(_scrub)          # moviepy 2.x
        except AttributeError:
            new = clip.fl_image(_scrub)                  # moviepy 1.x

        write_target = out_path
        if in_place:  # không ghi đè file đang đọc
            fd, tmp = tempfile.mkstemp(suffix=".mp4", dir=os.path.dirname(src_path) or None)
            os.close(fd)
            write_target = tmp

        new.write_videofile(
            write_target, codec="libx264", audio_codec="aac",
            logger=None, threads=os.cpu_count() or 2,
        )
        new.close(); clip.close(); new = clip = None

        if in_place:
            os.replace(write_target, src_path)
            return src_path
        return out_path
    except Exception as e:
        _log(f"[watermark] Bỏ qua xoá watermark video (lỗi: {e})")
        return src_path
    finally:
        for c in (new, clip):
            try:
                if c is not None:
                    c.close()
            except Exception:
                pass


# ==================================================== KIỂM CHỨNG NGOẠI TUYẾN
# Sparkle cách mép phải/đáy bao nhiêu thì HỢP LỆ. Không phải một con số cố định:
# đo được 98px ở 768×1376, 119px ở 1792×2400, 121px ở 720×1280 — glyph cỡ cố định
# nên khoảng cách này thay đổi chút ít theo độ phân giải (đừng siết về một số).
AUDIT_INSET_MIN, AUDIT_INSET_MAX = 90, 125
AUDIT_SQUARE_TOL = 12    # lệch phải/đáy chênh nhau quá ngần này là đáng ngờ


def audit_samples(sample_dir: str | None = None):
    """Chạy `_find_watermark` trên mọi `outputs/*_wm.png` và soi vị trí dò được.

    Đây là cách kiểm thử DUY NHẤT không tốn credit Flow — chạy lại mỗi khi đụng vào
    logic dò, và mỗi khi nghi Google đổi watermark:

        python -c "import watermark; watermark.audit_samples()"

    Hợp lệ = cách mép phải VÀ mép đáy trong khoảng 90–125px, hai khoảng đó xấp xỉ
    nhau. Trả về (số_đúng, số_đáng_ngờ, số_bỏ_sót).
    """
    import cv2

    base = Path(sample_dir) if sample_dir else Path(__file__).with_name("outputs")
    files = sorted(base.glob("*_wm.png"))
    if not files:
        _log(f"[watermark] Không thấy mẫu *_wm.png trong {base}")
        return 0, 0, 0

    A = _load_alpha_tpl()
    if A is None:
        _log("[watermark] Chưa có wm_alpha.npy.")
        return 0, 0, 0

    ok_n = bad_n = miss_n = 0
    for f in files:
        im = cv2.imread(str(f), cv2.IMREAD_COLOR)
        if im is None:
            continue
        h, w = im.shape[:2]
        hit = _find_watermark(im, A)
        if hit is None:
            miss_n += 1
            _log(f"  {f.name:38s} {w}x{h} -> {'-':16s} BO SOT")
            continue
        ix, iy = w - hit[0], h - hit[1]
        good = (AUDIT_INSET_MIN <= ix <= AUDIT_INSET_MAX
                and AUDIT_INSET_MIN <= iy <= AUDIT_INSET_MAX
                and abs(ix - iy) <= AUDIT_SQUARE_TOL)
        ok_n, bad_n = (ok_n + 1, bad_n) if good else (ok_n, bad_n + 1)
        _log(f"  {f.name:38s} {w}x{h} -> cach mep ({int(ix)},{int(iy)})px "
             f"{'OK' if good else 'DANG NGO'}")
    _log(f"[watermark] Tong ket: {ok_n} dung / {bad_n} dang ngo / {miss_n} bo sot "
          f"tren {ok_n + bad_n + miss_n} mau.")
    return ok_n, bad_n, miss_n


def calibrate_insets(sample_dir: str | None = None, save: bool = True):
    """Dựng `wm_inset.json` từ các mẫu `outputs/*_wm.png` — NGOẠI TUYẾN, không tốn credit.

    Chạy một lần để nạp sẵn bảng vị trí (sau đó app tự học thêm khi chạy thật):

        python -c "import watermark; watermark.calibrate_insets()"

    Chỉ lấy vị trí từ những lần dò CHẮC CHẮN, và với mỗi cỡ ảnh chỉ chốt khi có
    một vị trí chiếm đa số tuyệt đối — vị trí watermark là tất định theo cỡ ảnh
    nên bất kỳ sự phân tán nào cũng là dấu hiệu dò sai, không phải nhiễu.
    """
    import json
    from collections import Counter

    import cv2

    base = Path(sample_dir) if sample_dir else Path(__file__).with_name("outputs")
    files = sorted(base.glob("*_wm.png"))
    if not files:
        _log(f"[watermark] Không thấy mẫu *_wm.png trong {base}")
        return {}

    A = _load_alpha_tpl()
    if A is None:
        _log("[watermark] Chưa có wm_alpha.npy.")
        return {}

    votes: dict = {}
    for f in files:
        im = cv2.imread(str(f), cv2.IMREAD_COLOR)
        if im is None:
            continue
        h, w = im.shape[:2]
        As = _scaled_tpl(A, TPL_WIN)
        # Chấm ngay tại vùng kỳ vọng bằng đường CHẶT, chỉ nhận corr cao.
        cands = [(float(w - CANON_INSET), float(h - CANON_INSET), TPL_WIN, 1.0)]
        cands += _locate_candidates(im, A, roi=_canon_roi(w, h),
                                    min_score=MATCH_MIN_CANON)
        top = (-1.0, 0, 0)
        for cx, cy, win, _s in cands:
            ok, corr, _peak, bx, by = _verify_shape(im, cx, cy, win, A,
                                                    tol=REFINE_TOL, step=REFINE_STEP)
            if ok and corr > top[0]:
                top = (corr, bx, by)
        if top[0] >= LEARN_CORR_MIN:
            votes.setdefault(f"{w}x{h}", []).append(
                (int(round(w - top[1])), int(round(h - top[2]))))

    tbl = _load_insets()
    for key, vs in votes.items():
        cnt = Counter(vs)
        (ix, iy), n = cnt.most_common(1)[0]
        if n < LEARN_MIN_SAMPLES:
            _log(f"[watermark] {key}: chỉ {n} mẫu đồng thuận -> chưa chốt.")
            continue
        if n < 0.8 * len(vs):
            _log(f"[watermark] {key}: vị trí phân tán ({cnt.most_common(3)}) -> bỏ qua.")
            continue
        tbl[key] = {"inset": [ix, iy], "n": n}
        _log(f"[watermark] {key}: chốt vị trí cách mép ({ix},{iy}) "
             f"từ {n}/{len(vs)} mẫu đồng thuận.")

    if save and tbl:
        INSET_TBL_PATH.write_text(json.dumps(tbl, indent=1), encoding="utf-8")
        _log(f"[watermark] Đã lưu {INSET_TBL_PATH}")
    return tbl


# ======================================================= HIỆU CHỈNH TEMPLATE
def calibrate_alpha_template(sample_dir: str | None = None,
                             size: tuple[int, int] | None = None,
                             save: bool = True):
    """Dựng lại `wm_alpha.npy` từ các ảnh CÒN watermark (`outputs/*_wm.png`).

    Nguyên lý: với mỗi mẫu, ước lượng nền quanh glyph rồi tính α = (obs−bg)/(255−bg);
    lấy TRUNG VỊ qua nhiều mẫu (nền khác nhau) -> khử nhiễu, còn lại đúng hình sao.
    CHỈ dùng các mẫu CÙNG kích thước ảnh để glyph trùng vị trí.

    Chạy lại khi Google đổi watermark:
        python -c "import watermark; watermark.calibrate_alpha_template()"
    """
    import cv2
    import numpy as np

    base = Path(sample_dir) if sample_dir else Path(__file__).with_name("outputs")
    files = sorted(base.glob("*_wm.png"))
    if not files:
        _log(f"[watermark] Không thấy mẫu *_wm.png trong {base}")
        return None

    # Nhóm theo kích thước, lấy nhóm đông nhất (glyph cùng vị trí).
    groups: dict = {}
    for f in files:
        im = cv2.imread(str(f), cv2.IMREAD_COLOR)
        if im is None:
            continue
        groups.setdefault(im.shape[:2], []).append(im)
    if size:
        key = (size[1], size[0])
        imgs = groups.get(key, [])
    else:
        key, imgs = max(groups.items(), key=lambda kv: len(kv[1]))
    _log(f"[watermark] Hiệu chỉnh từ {len(imgs)} ảnh cỡ {key[1]}x{key[0]}")
    if len(imgs) < 3:
        _log("[watermark] Quá ít mẫu để hiệu chỉnh (cần >= 3).")
        return None

    # Dò sparkle trên từng ảnh bằng tophat đa-kernel + lọc hình dạng
    # (sao ~ vuông, độ đặc ~1/3). Trả về TẤT CẢ ứng viên của một ảnh.
    def _find(im):
        h, w = im.shape[:2]
        x1, y1, x2, y2 = _search_roi(w, h)
        g = cv2.cvtColor(im[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
        out = []
        for ks in (41, 61, 81, 101):
            k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ks, ks))
            top = cv2.morphologyEx(g, cv2.MORPH_TOPHAT, k)
            thr = max(8.0, float(top.mean() + 2.5 * top.std()))
            m = ((top >= thr) * 255).astype(np.uint8)
            m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
            n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
            for i in range(1, n):
                bx, by, bw, bh, a = st[i]
                if a < 100 or not (0.6 < bw / max(bh, 1) < 1.6):
                    continue
                if not (0.25 < a / float(bw * bh) < 0.65):
                    continue
                out.append((x1 + ce[i][0], y1 + ce[i][1]))
        return out

    # Sparkle nằm CÙNG MỘT CHỖ ở mọi ảnh, còn highlight của cảnh thì rải rác
    # -> gom cụm và lấy cụm ĐÔNG NHẤT (đáng tin hơn trung vị khi có nhiễu).
    cands = []
    for im in imgs:
        cands.extend(_find(im))
    if len(cands) < 3:
        _log("[watermark] Không dò đủ sparkle trong mẫu.")
        return None
    best_cluster = []
    for c0 in cands:
        near = [c for c in cands
                if abs(c[0] - c0[0]) <= 6 and abs(c[1] - c0[1]) <= 6]
        if len(near) > len(best_cluster):
            best_cluster = near
    if len(best_cluster) < 3:
        _log("[watermark] Không tìm được cụm sparkle ổn định.")
        return None
    cx = float(np.median([c[0] for c in best_cluster]))
    cy = float(np.median([c[1] for c in best_cluster]))
    _log(f"[watermark] Tâm sparkle = ({cx:.0f}, {cy:.0f}) "
          f"từ cụm {len(best_cluster)}/{len(cands)} ứng viên")

    alphas = []
    for im in imgs:
        h, w = im.shape[:2]
        x1, y1 = int(cx - TPL_WIN // 2), int(cy - TPL_WIN // 2)
        if x1 < 0 or y1 < 0 or x1 + TPL_WIN > w or y1 + TPL_WIN > h:
            continue
        win = im[y1:y1 + TPL_WIN, x1:x1 + TPL_WIN]
        g = cv2.cvtColor(win, cv2.COLOR_BGR2GRAY)
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (61, 61))
        top = cv2.morphologyEx(g, cv2.MORPH_TOPHAT, k)
        thr = max(5.0, float(top.mean() + 1.0 * top.std()))
        m = cv2.dilate(((top >= thr) * 255).astype(np.uint8), np.ones((9, 9), np.uint8))
        bg0 = cv2.inpaint(win, m, 7, cv2.INPAINT_TELEA).astype(np.float32)
        a = ((win.astype(np.float32) - bg0)
             / np.clip(OVERLAY_WHITE - bg0, 6, None)).mean(axis=2)
        a = np.clip(a, 0, 1)
        # chỉ nhận mẫu THỰC SỰ có sparkle (lõi đủ đậm)
        c = a[TPL_WIN // 2 - 10:TPL_WIN // 2 + 10,
              TPL_WIN // 2 - 10:TPL_WIN // 2 + 10].mean()
        if c > 0.15:
            alphas.append(a)
    if len(alphas) < 3:
        _log("[watermark] Quá ít mẫu có sparkle rõ.")
        return None

    A = np.median(np.stack(alphas), axis=0)
    A = cv2.GaussianBlur(A, (0, 0), 0.7)
    A[A < 0.04] = 0.0
    _log(f"[watermark] Template: {len(alphas)} mẫu, α max={A.max():.3f}, "
          f"trung bình(>0)={A[A > 0].mean():.3f}")
    if save:
        np.save(str(ALPHA_TPL_PATH), A.astype("float32"))
        _log(f"[watermark] Đã lưu {ALPHA_TPL_PATH}")
    return A
