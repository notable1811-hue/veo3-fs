"""
Viết kịch bản quảng cáo tiếng Thái (Gemini) + đọc thành giọng (TTS) + KHỚP THỜI LƯỢNG.

Bài toán: video ghép từ Tab 2 dài N giây; cần một đoạn voice tiếng Thái dài ĐÚNG N
giây để lồng vào. Không tin ước lượng độ dài của LLM — luôn **đọc thử rồi ĐO thực
tế và lặp** (xem `fit_to_duration`):
    1. Đọc ở tốc độ 1.0 -> đo.
    2. Lệch ít  -> chỉnh tốc độ trong ±15%.
    3. Lệch nhiều -> nhờ Gemini viết lại ngắn/dài hơn theo đúng tỉ lệ rồi lặp.
    4. Còn thiếu vài trăm ms -> chèn khoảng lặng cho khớp chính xác.

Kịch bản LUÔN đi kèm **bản dịch tiếng Việt** để người dùng đọc và duyệt; bản dịch
chỉ để xem, KHÔNG đưa vào TTS.

Engine TTS: **Gemini TTS** (dùng chung GEMINI_API_KEY, chỉ đạo phong cách đọc bằng
lời), `edge-tts` (miễn phí, không cần key) và Google Cloud TTS (cần credentials).
"""

from __future__ import annotations

import json
import os
import re
import struct
import subprocess
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
OUTPUTS_DIR = BASE_DIR / "outputs"
VOICE_DIR = OUTPUTS_DIR / "voice"

# --- Gemini -------------------------------------------------------------------
# Thứ tự thử khi viết text. `gemini-2.0-flash` ĐÃ BỊ GOOGLE KHAI TỬ (gọi vào trả
# 404 "no longer available") nên đã bỏ — để lại chỉ tổ tốn một lượt gọi vô ích
# rồi che mất lỗi thật của model đứng trước.
GEMINI_MODELS = ["gemini-3.5-flash", "gemini-2.5-flash", "gemini-flash-latest"]

# Thử lại khi Google quá tải: 503 "high demand" là nghẽn NHẤT THỜI, gọi lại sau
# vài giây là qua. Bản cũ bắn 3 model liên tiếp trong ~16s nên cả ba cùng đâm vào
# lúc nghẽn rồi báo lỗi ngay trước mặt người dùng.
RETRY_WAITS = (0, 2, 5)   # giây nghỉ trước mỗi vòng thử
# Ước lượng thô để ra bản nháp đầu (chỉ là điểm khởi đầu — vòng lặp sẽ tự chỉnh).
THAI_CHARS_PER_SEC = 12.0

# --- TTS ----------------------------------------------------------------------
ENGINE_GEMINI = "Gemini TTS (dùng GEMINI_API_KEY)"
ENGINE_EDGE = "edge-tts (miễn phí)"
ENGINE_GCLOUD = "Google Cloud TTS"
ENGINES = [ENGINE_GEMINI, ENGINE_EDGE, ENGINE_GCLOUD]
# VoiceStudio (github.com/debpalash/VoiceStudio): app RIÊNG chạy trên máy, gọi qua
# HTTP ở cổng 3900. Hai ràng buộc giấy phép quyết định cách làm:
#  - Code VoiceStudio là AGPL-3.0 -> KHÔNG copy code sang đây, chỉ gọi HTTP tới
#    tiến trình riêng (không liên kết thì app không bị dính AGPL).
#  - Trọng số OmniVoice (model đọc tiếng Thái) là CC BY-NC = CHỈ PHI THƯƠNG MẠI ->
#    engine mặc định TẮT, chỉ hiện khi .env có VOICESTUDIO_ENABLED=true (dùng nội bộ).
ENGINE_VSTUDIO = "VoiceStudio (nội bộ, clone giọng)"
VSTUDIO_DEFAULT_URL = "http://127.0.0.1:3900"
# ĐO 16/11/2026 trên CPU (máy dev, OmniVoice PyTorch): ~6x CHẬM HƠN thời gian thực
# (22s cho 3,8s âm thanh; lượt đầu 59s vì nạp model) -> video 60s ≈ 6 phút/lượt.
VSTUDIO_TIMEOUT_S = 900

# Model TTS của Gemini (chọn lại 12/12/2026). Người dùng chọn một model ở Tab 3;
# model đó chạy TRƯỚC, hỏng/hết quota thì lùi lần lượt sang các model còn lại
# (quota free tính RIÊNG từng model nên có thêm model là thêm lượt mỗi ngày).
# Đã bỏ 3.1-flash-tts-preview (đắt, 3.8 Lite thay thế) và 2.5-pro-preview-tts (đắt nhất).
GEMINI_TTS_MODELS = [
    "gemini-3.8-flash-tts",              # chất lượng cao nhất, mặc định
    "gemini-3.8-flash-lite-tts",         # nhanh/rẻ — hợp vòng khớp thời lượng
    "gemini-2.5-flash-preview-tts",      # dự phòng cuối
]
GEMINI_TTS_MODEL_LABELS = {
    "gemini-3.8-flash-tts": "Gemini 3.8 Flash — chất lượng cao nhất",
    "gemini-3.8-flash-lite-tts": "Gemini 3.8 Flash Lite — nhanh, rẻ",
    "gemini-2.5-flash-preview-tts": "Gemini 2.5 Flash — bản cũ, dự phòng",
}
# Model nhận phong cách đọc qua `types.SpeechMetadata(style=...)` gắn vào Part, lời
# thoại sau tiêu đề "## Transcript:" (cần google-genai >= 3.0). Model cũ vẫn nhận
# phong cách viết lẫn trong prompt như trước. Lite: đã gọi thật 12/12/2026, nhận được.
MODELS_WITH_SPEECH_METADATA = ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts")


# Giọng "nhân vật" mới của bảng Speaker settings trong AI Studio (chép từ ảnh chụp
# 12/12/2026 — mỗi nhóm AI Studio chỉ hiện 3 giọng đầu, phần "View all" chưa chép).
# CHỈ hai model 3.8 nhận các giọng này; 2.5 trả 400 "Voice name Koda is not
# supported" (đã gọi thật: Koda OK trên 3.8 + 3.8 Lite, Fola OK trên 3.8 Lite).
# Bộ: (tên, nhóm, đặc tính, cao độ) — AI Studio KHÔNG ghi giới tính, đừng đoán.
GEMINI_CHARACTER_VOICES = [
    ("Koda", "Quảng cáo", "thẳng thắn, nhiệt tình", "trầm vừa"),
    ("Nika", "Quảng cáo", "ấm, dễ gần", "trung bình"),
    ("Tavi", "Quảng cáo", "nhỏ nhẹ, gần gũi", "cao vừa"),
    ("Bodi", "Gia sư", "nhỏ nhẹ, gần gũi", "trầm"),
    ("Lumi", "Gia sư", "ấm, dễ gần", "trầm"),
    ("Sola", "Gia sư", "dịu dàng, thư thái", "rất cao"),
    ("Kira", "Hướng dẫn", "điềm tĩnh, tự tin", "trung bình"),
    ("Ludo", "Hướng dẫn", "tự tin, rõ ràng", "trầm"),
    ("Mako", "Hướng dẫn", "sôi nổi, nhiều màu sắc", "trầm"),
    ("Brio", "Podcast", "nhỏ nhẹ, gần gũi", "trầm vừa"),
    ("Jori", "Podcast", "ấm, dễ gần", "trầm vừa"),
    ("Rami", "Podcast", "ấm, dễ gần", "trầm"),
    ("Enzo", "Kể chuyện", "dứt khoát, hăng hái", "trầm"),
    ("Riko", "Kể chuyện", "tự tin, rõ ràng", "rất trầm"),
    ("Sami", "Kể chuyện", "điềm tĩnh, tự tin", "trầm"),
    ("Gero", "Trợ lý ảo", "rõ ràng, thân thiện", "trầm"),
    ("Fola", "Trợ lý ảo", "rõ ràng, thân thiện", "trung bình"),
    ("Hali", "Trợ lý ảo", "bình tĩnh, vỗ về", "cao vừa"),
    ("Arlo", "Lễ tân", "tự tin, rõ ràng", "rất trầm"),
    ("Cleo", "Lễ tân", "ấm, cuốn hút", "cao vừa"),
    ("Finn", "Lễ tân", "ấm, dễ gần", "trầm"),
    ("Enya", "Hỗ trợ kỹ thuật", "thẳng thắn, chuyên nghiệp", "trung bình"),
    ("Jett", "Hỗ trợ kỹ thuật", "ấm, đồng cảm", "rất trầm"),
    ("Knox", "Hỗ trợ kỹ thuật", "ấm, như trò chuyện", "trầm"),
    ("Cruz", "Chuyên nghiệp", "chững chạc, chuyên nghiệp", "rất trầm"),
    ("Elio", "Chuyên nghiệp", "bình tĩnh, vỗ về", "trung bình"),
    ("Tova", "Chuyên nghiệp", "vang, êm dịu", "trầm vừa"),
]
CHARACTER_VOICE_IDS = frozenset(v[0] for v in GEMINI_CHARACTER_VOICES)
MODELS_WITH_CHARACTER_VOICES = ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts")


def _gemini_model_order(first: str | None, voice: str | None = None) -> list[str]:
    """Model người dùng chọn đứng đầu, các model còn lại làm dự phòng.

    Giọng nhân vật (Koda, Tavi…) chỉ có ở 3.8 -> bỏ các model không nhận giọng đó,
    nếu không lượt dự phòng chỉ đẻ thêm lỗi 400 che mất lỗi thật."""
    order = list(GEMINI_TTS_MODELS)
    if first in order:
        order = [first] + [m for m in order if m != first]
    if voice in CHARACTER_VOICE_IDS:
        order = [m for m in order if m in MODELS_WITH_CHARACTER_VOICES]
    return order
# Đủ 30 giọng dựng sẵn của Gemini TTS. Gemini TỰ nhận diện ngôn ngữ từ text —
# không có tham số language_code, nên cùng bộ giọng này đọc được tiếng Thái.
# LƯU Ý VỀ NHÃN: phần đặc tính (sáng/khàn/ấm…) lấy từ tài liệu Google, còn GIỚI TÍNH
# là PHỎNG ĐOÁN (đánh dấu "≈") — Google không công bố. Bấm "Nghe thử giọng" trong app
# để tự kiểm chứng; nghe thấy sai thì sửa thẳng nhãn ở đây.
GEMINI_VOICES = {
    "Zephyr (≈Nữ) — sáng": "Zephyr",
    "Puck (≈Nam) — vui tươi": "Puck",
    "Charon (≈Nam) — đưa tin": "Charon",
    "Kore (≈Nữ) — dứt khoát": "Kore",
    "Fenrir (≈Nam) — hào hứng": "Fenrir",
    "Leda (≈Nữ) — trẻ trung": "Leda",
    "Orus (≈Nam) — chắc": "Orus",
    "Aoede (≈Nữ) — nhẹ nhàng": "Aoede",
    "Callirrhoe (≈Nữ) — dễ chịu": "Callirrhoe",
    "Autonoe (≈Nữ) — tươi sáng": "Autonoe",
    "Enceladus (≈Nam) — thì thầm": "Enceladus",
    "Iapetus (≈Nam) — trong trẻo": "Iapetus",
    "Umbriel (≈Nam) — thong thả": "Umbriel",
    "Algieba (≈Nam) — mượt": "Algieba",
    "Despina (≈Nữ) — mượt": "Despina",
    "Erinome (≈Nữ) — trong trẻo": "Erinome",
    "Algenib (≈Nam) — khàn": "Algenib",
    "Rasalgethi (≈Nam) — đưa tin": "Rasalgethi",
    "Laomedeia (≈Nữ) — vui tươi": "Laomedeia",
    "Achernar (≈Nữ) — êm": "Achernar",
    "Alnilam (≈Nam) — chắc": "Alnilam",
    "Schedar (≈Nam) — đều": "Schedar",
    "Gacrux (≈Nữ) — trưởng thành": "Gacrux",
    "Pulcherrima (≈Nữ) — hướng ngoại": "Pulcherrima",
    "Achird (≈Nam) — thân thiện": "Achird",
    "Zubenelgenubi (≈Nam) — đời thường": "Zubenelgenubi",
    "Vindemiatrix (≈Nữ) — dịu dàng": "Vindemiatrix",
    "Sadachbia (≈Nam) — sống động": "Sadachbia",
    "Sadaltager (≈Nam) — hiểu biết": "Sadaltager",
    "Sulafat (≈Nữ) — ấm": "Sulafat",
}
# Danh sách giọng LỌC THEO MODEL (12/12/2026, theo yêu cầu): 3.8 / 3.8 Lite chỉ hiện
# giọng nhân vật (nhóm Quảng cáo đầu tiên), 2.5 giữ nguyên 30 giọng cũ làm bản backup.
GEMINI_CLASSIC_VOICES = GEMINI_VOICES
GEMINI_CHARACTER_VOICE_LABELS = {
    f"{n} — [{grp}] {desc}, giọng {pitch}": n
    for n, grp, desc, pitch in GEMINI_CHARACTER_VOICES
}


def gemini_voices(model: str | None) -> dict:
    """{nhãn: mã giọng} hợp với `model`: 3.8 -> giọng nhân vật, 2.5 -> giọng cũ."""
    if model in MODELS_WITH_CHARACTER_VOICES:
        return dict(GEMINI_CHARACTER_VOICE_LABELS)
    return dict(GEMINI_CLASSIC_VOICES)
# Câu tiếng Thái ngắn (~3s) để nghe thử giọng — để ngắn cho đỡ tốn quota.
PREVIEW_TEXT_TH = "สวัสดีค่ะ วันนี้มีสินค้าคุณภาพดี ราคาพิเศษ ทักแชทได้เลยค่ะ"

# Câu chỉ đạo phong cách đọc mặc định (người dùng sửa được ở giao diện).
DEFAULT_TTS_STYLE = (
    "Giọng quảng cáo thương mại cao cấp, đọc bằng tiếng Thái giọng bản xứ. "
    "Nhịp năng động: mở đầu cuốn hút, kết dứt khoát. "
    "Tông chuyên nghiệp, thuyết phục, thân thiện."
)

# Giọng Thái của edge-tts (đã kiểm chứng bằng list_voices).
EDGE_TH_VOICES = {
    "Premwadee (Nữ)": "th-TH-PremwadeeNeural",
    "Niwat (Nam)": "th-TH-NiwatNeural",
}
# Giọng Thái phổ biến của Google Cloud TTS (danh sách tĩnh; nếu có credentials thì
# `list_gcloud_voices()` sẽ lấy danh sách thật từ API).
GCLOUD_TH_VOICES = {
    "Neural2-C (Nữ)": "th-TH-Neural2-C",
    "Standard-A (Nữ)": "th-TH-Standard-A",
}

# --- Khớp thời lượng ----------------------------------------------------------
FIT_TOLERANCE_S = 0.35      # sai lệch chấp nhận được (giây)
RATE_MIN, RATE_MAX = 0.85, 1.15   # giới hạn chỉnh tốc độ (±15%) cho tự nhiên
FIT_MAX_ROUNDS = 3
RATIO_RATE_ONLY = (0.88, 1.12)    # trong dải này thì chỉ cần chỉnh tốc độ


def _log(msg: str):
    """In log AN TOÀN (console Windows cp1252 không encode được tiếng Việt)."""
    try:
        print(msg)
    except Exception:
        try:
            print(msg.encode("ascii", "replace").decode("ascii"))
        except Exception:
            pass


class VoiceError(Exception):
    """Lỗi có thông báo tiếng Việt để hiện thẳng lên giao diện."""


# ============================================================ Gemini: viết text
def gemini_keys(api_key: str | None = None) -> list:
    """Danh sách key Gemini theo THỨ TỰ dùng, đã bỏ trùng.

    `GEMINI_API_KEY` là key chính; `GEMINI_API_KEYS` (ngăn bằng dấu phẩy) là các key
    DỰ PHÒNG. Quota free của Gemini tính theo TỪNG key, nên hết lượt ở key này thì
    xoay sang key khác là chạy tiếp được — đặc biệt với TTS (~10 lượt/ngày/model).
    """
    raw = [api_key, os.getenv("GEMINI_API_KEY"), os.getenv("GOOGLE_API_KEY")]
    raw += (os.getenv("GEMINI_API_KEYS") or "").replace(";", ",").split(",")
    out, seen = [], set()
    for k in raw:
        k = (k or "").strip()
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _err_kind(e) -> str:
    """Phân loại lỗi Gemini: 'dead' (model bỏ rồi), 'key' (quota/quyền), 'busy'
    (quá tải nhất thời), 'other'. Quyết định nên đổi MODEL hay đổi KEY."""
    m = str(e)
    if "404" in m or "NOT_FOUND" in m or "no longer available" in m:
        return "dead"
    if ("429" in m or "RESOURCE_EXHAUSTED" in m or "quota" in m.lower()
            or "403" in m or "PERMISSION_DENIED" in m or "API_KEY_INVALID" in m):
        return "key"
    if ("503" in m or "UNAVAILABLE" in m or "500" in m or "INTERNAL" in m
            or "504" in m or "overload" in m.lower() or "high demand" in m.lower()):
        return "busy"
    return "other"


def _clients(api_key: str | None = None) -> list:
    """Tạo sẵn client cho mọi key. Lỗi tạo client thì bỏ qua key đó."""
    out = []
    for k in gemini_keys(api_key):
        try:
            out.append((k, _client_for(k)))
        except Exception:
            continue
    if not out:
        raise VoiceError(_NO_KEY_MSG)
    return out


def _client_for(key: str):
    """google-genai >= 3.0 mặc định gọi API `v1`, mà TTS (`speechConfig`) và
    `speech_metadata` CHỈ có ở `v1beta` (bản 2.x vốn dùng v1beta) -> ép v1beta,
    nếu không mọi model TTS đều trả 400 'Unknown name speechConfig'."""
    from google import genai
    from google.genai import types
    return genai.Client(api_key=key, http_options=types.HttpOptions(api_version="v1beta"))


_NO_KEY_MSG = (
    "Chưa có GEMINI_API_KEY. Hãy thêm dòng `GEMINI_API_KEY=...` vào file .env "
    "(lấy key miễn phí tại aistudio.google.com) rồi khởi động lại app. "
    "Hoặc tự nhập kịch bản tiếng Thái vào ô bên dưới."
)


def _gemini_client(api_key: str | None):
    keys = gemini_keys(api_key)
    if not keys:
        raise VoiceError(_NO_KEY_MSG)
    key = keys[0]
    try:
        from google import genai
    except Exception as e:
        raise VoiceError(f"Thiếu thư viện google-genai ({e}). Chạy: pip install google-genai")
    return _client_for(key)


def _gen_json(client, parts, want_keys, api_key: str | None = None):
    """Gọi Gemini, ép trả JSON. Xoay vòng MODEL × KEY và thử lại có nghỉ.

    Vì sao phải xoay hai chiều — hai loại hỏng hoàn toàn khác nhau:
    - **Quá tải (503)** là của MODEL, mọi key đều dính như nhau -> đổi key vô ích,
      phải đổi model hoặc CHỜ rồi thử lại.
    - **Hết quota / sai quyền (429, 403)** là của KEY -> đổi sang key dự phòng.

    `client` là client của key chính (giữ nguyên chữ ký để 4 chỗ gọi không phải sửa);
    các key dự phòng trong `GEMINI_API_KEYS` được tạo client thêm ở đây.
    """
    from google.genai import types
    cfg = types.GenerateContentConfig(response_mime_type="application/json")

    keys = gemini_keys(api_key)
    clients = [(keys[0] if keys else "?", client)]
    for k in keys[1:]:
        try:
            clients.append((k, _client_for(k)))
        except Exception:
            continue

    dead, last, kind = set(), None, "other"
    t0 = time.time()
    for wait in RETRY_WAITS:
        if wait:
            time.sleep(wait)
        for model in GEMINI_MODELS:
            if model in dead:
                continue
            for key, cli in clients:
                try:
                    resp = cli.models.generate_content(
                        model=model, contents=parts, config=cfg)
                    raw = (resp.text or "").strip()
                    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
                    data = json.loads(raw)
                    if all(k in data for k in want_keys):
                        return {k: str(data[k]).strip() for k in want_keys}
                    last, kind = f"thiếu khoá {want_keys} trong kết quả", "other"
                except Exception as e:
                    last, kind = e, _err_kind(e)
                    _log(f"[gemini] {model} / key ...{key[-6:]}: {kind} - "
                         f"{str(e)[:90]}")
                    if kind == "dead":
                        dead.add(model)     # model bỏ rồi: đừng thử key khác
                        break
                    if kind == "busy":
                        break               # nghẽn theo model: đổi key vô ích
                    # 'key'/'other': thử key kế tiếp
    raise VoiceError(_gen_fail_msg(kind, last, len(clients), time.time() - t0))


def _gen_fail_msg(kind: str, last, n_keys: int, secs: float) -> str:
    """Câu báo lỗi NÓI ĐƯỢC VIỆC CẦN LÀM, thay vì dán nguyên cục JSON của Google."""
    if kind == "busy":
        return (f"Gemini đang quá tải (lỗi 503 của Google, không phải lỗi key). "
                f"App đã thử {len(GEMINI_MODELS)} model × {n_keys} key trong "
                f"{secs:.0f}s mà vẫn nghẽn. Chờ khoảng một phút rồi bấm lại.")
    if kind == "key":
        return (f"Tất cả {n_keys} key Gemini đều bị từ chối (hết quota hoặc key "
                f"không hợp lệ). Quota free tính theo NGÀY cho từng key — đợi sang "
                f"ngày mai hoặc thêm key mới vào GEMINI_API_KEYS trong .env. "
                f"Chi tiết: {last}")
    return f"Gemini không trả về kết quả hợp lệ: {last}"


def _clean_for_tts(text: str) -> str:
    """Bỏ markdown/emoji/ký tự thừa để TTS đọc sạch."""
    text = re.sub(r"[*_#`>\[\]]", " ", text or "")
    text = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def write_ad_script(image_paths, seconds: float, notes: str = "",
                    api_key: str | None = None) -> tuple[str, str]:
    """Xem ảnh sản phẩm rồi viết kịch bản quảng cáo TIẾNG THÁI dài ~`seconds` giây.

    Trả về (kịch_bản_thái, bản_dịch_tiếng_việt). Lấy cả hai trong MỘT lần gọi để
    bản dịch luôn khớp với lời đọc và tiết kiệm quota.
    """
    from google.genai import types
    client = _gemini_client(api_key)

    budget = int(seconds * THAI_CHARS_PER_SEC)
    prompt = (
        "Bạn là copywriter quảng cáo Facebook Ads tại Thái Lan.\n"
        f"Hãy viết LỜI ĐỌC (voice-over) bằng TIẾNG THÁI cho video dài {seconds:.1f} giây.\n"
        "Yêu cầu:\n"
        "- Văn phong quảng cáo Facebook: mở đầu gây chú ý, nêu lợi ích nổi bật, "
        "kết bằng lời kêu gọi hành động (đặt mua/nhắn tin ngay).\n"
        "- Nói tự nhiên như người thật, ngắn gọn, dễ nghe.\n"
        f"- Độ dài khoảng {budget} ký tự tiếng Thái (đọc vừa đúng {seconds:.1f} giây).\n"
        "- CHỈ viết lời đọc: KHÔNG emoji, KHÔNG hashtag, KHÔNG markdown, "
        "KHÔNG ghi chú cảnh quay.\n"
        f"{('Thông tin sản phẩm: ' + notes) if notes.strip() else ''}\n"
        'Trả về JSON: {"th": "<lời đọc tiếng Thái>", '
        '"vi": "<bản dịch tiếng Việt sát nghĩa để người Việt duyệt>"}'
    )

    parts = []
    for p in (image_paths or [])[:4]:
        try:
            data = Path(p).read_bytes()
            mime = "image/png" if str(p).lower().endswith(".png") else "image/jpeg"
            parts.append(types.Part.from_bytes(data=data, mime_type=mime))
        except Exception:
            continue
    parts.append(prompt)

    out = _gen_json(client, parts, ("th", "vi"))
    return _clean_for_tts(out["th"]), out["vi"]


def rescale_script(th: str, factor: float, api_key: str | None = None) -> tuple[str, str]:
    """Viết lại kịch bản NGẮN/DÀI hơn ~factor lần, giữ nguyên thông điệp + dịch lại."""
    client = _gemini_client(api_key)
    target = int(len(th) * factor)
    how = "NGẮN GỌN hơn" if factor < 1 else "DÀI hơn (thêm chi tiết lợi ích)"
    prompt = (
        f"Viết lại đoạn quảng cáo tiếng Thái sau cho {how}, "
        f"độ dài mục tiêu khoảng {target} ký tự (hiện tại {len(th)}).\n"
        "Giữ nguyên thông điệp, giọng điệu quảng cáo và lời kêu gọi hành động. "
        "Chỉ trả lời đọc thuần, không emoji/markdown.\n\n"
        f"Đoạn gốc:\n{th}\n\n"
        'Trả về JSON: {"th": "<bản mới tiếng Thái>", "vi": "<bản dịch tiếng Việt>"}'
    )
    out = _gen_json(client, [prompt], ("th", "vi"))
    return _clean_for_tts(out["th"]), out["vi"]


def translate_vi(th: str, api_key: str | None = None) -> str:
    """Dịch kịch bản Thái sang tiếng Việt (dùng khi người dùng tự sửa tay)."""
    client = _gemini_client(api_key)
    prompt = ("Dịch đoạn quảng cáo tiếng Thái sau sang TIẾNG VIỆT, sát nghĩa, tự nhiên.\n"
              f"{th}\n\n"
              'Trả về JSON: {"vi": "<bản dịch>"}')
    return _gen_json(client, [prompt], ("vi",))["vi"]


# ================================================================== VoiceStudio
def vstudio_enabled() -> bool:
    """Engine VoiceStudio chỉ bật khi .env đặt VOICESTUDIO_ENABLED=true.

    Đọc LÚC GỌI (không đọc lúc import) vì `.env` do `ui/state` nạp, có thể sau khi
    module này đã được import."""
    return (os.getenv("VOICESTUDIO_ENABLED") or "").strip().lower() in ("1", "true", "yes")


def engines() -> list:
    """Danh sách engine hiện trên giao diện (VoiceStudio chỉ có khi được bật)."""
    return ENGINES + ([ENGINE_VSTUDIO] if vstudio_enabled() else [])


def _vstudio_url() -> str:
    return (os.getenv("VOICESTUDIO_URL") or VSTUDIO_DEFAULT_URL).strip().rstrip("/")


def _vstudio_model() -> str:
    return (os.getenv("VOICESTUDIO_MODEL") or "omnivoice").strip()


_VSTUDIO_DOWN_MSG = (
    "Chưa kết nối được VoiceStudio. Hãy mở app VoiceStudio trên máy này (đợi nó "
    "khởi động xong) rồi bấm lại, hoặc chọn engine 'edge-tts (miễn phí)'."
)


def _vstudio_request(path: str, payload: dict | None = None, timeout: float = 5,
                     method: str | None = None, body: bytes | None = None,
                     content_type: str | None = None):
    """Gọi API VoiceStudio. Trả về (bytes, content_type). Lỗi -> VoiceError tiếng Việt.

    `payload` = JSON; hoặc `body` + `content_type` thô (multipart khi tạo giọng).
    Dùng urllib (thư viện chuẩn) để không thêm phụ thuộc. Gọi qua loopback nên
    VoiceStudio không đòi key; nếu đặt VOICESTUDIO_API_KEY thì gửi kèm Bearer.
    """
    import urllib.error
    import urllib.request

    url = _vstudio_url() + path
    data = body
    if payload is not None:
        data, content_type = json.dumps(payload).encode("utf-8"), "application/json"
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"))
    if data:
        req.add_header("Content-Type", content_type or "application/octet-stream")
    key = (os.getenv("VOICESTUDIO_API_KEY") or "").strip()
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(), resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8", "replace"))
            detail = (body.get("error") or {}).get("message") or body.get("detail") or body
        except Exception:
            detail = e.reason
        raise VoiceError(f"VoiceStudio báo lỗi {e.code}: {detail}")
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        if isinstance(getattr(e, "reason", None), TimeoutError) or isinstance(e, TimeoutError):
            raise VoiceError(
                f"VoiceStudio đọc quá {timeout:.0f}s mà chưa xong. Kiểm tra trong app "
                "VoiceStudio xem model đã tải xong chưa, rồi bấm lại.")
        raise VoiceError(_VSTUDIO_DOWN_MSG)


_ALIVE_TTL_S = 10.0
_alive_cache: tuple = (0.0, False)     # (mốc giờ, kết quả)


def vstudio_alive(fresh: bool = False) -> bool:
    """VoiceStudio có đang chạy không (hỏi /health, không ném lỗi).

    ĐO 16/11/2026: trên Windows, cổng loopback không ai nghe mất ~2 GIÂY mới báo
    'refused' (Windows tự thử lại SYN). Tab 3 hỏi mỗi lần Streamlit rerun, nên
    không đệm thì MỌI cú bấm ở cả 4 tab chậm thêm vài giây khi VoiceStudio tắt.
    Vì vậy: timeout 1s (server local thật trả lời trong vài ms) + đệm 10s.
    """
    global _alive_cache
    t, ok = _alive_cache
    if not fresh and time.time() - t < _ALIVE_TTL_S:
        return ok
    try:
        _vstudio_request("/health", timeout=1)
        ok = True
    except Exception:
        ok = False
    _alive_cache = (time.time(), ok)
    return ok


def list_vstudio_voices() -> dict:
    """{nhãn: voice_id} — CHỈ hồ sơ giọng (clone) do người dùng tạo trong VoiceStudio.

    Bỏ các bí danh OpenAI (alloy, nova…): chúng chỉ là giọng mặc định của engine.
    Luôn có thêm mục 'default' để dùng được ngay cả khi chưa tạo hồ sơ nào.
    """
    if not vstudio_alive():             # đệm 10s: tắt thì báo ngay, không chờ 2s
        raise VoiceError(_VSTUDIO_DOWN_MSG)
    raw, _ = _vstudio_request("/v1/audio/voices", timeout=5)
    out = {}
    for v in json.loads(raw.decode("utf-8")).get("voices", []):
        if v.get("type") != "profile":
            continue
        lang = f" [{v['language']}]" if v.get("language") else ""
        out[f"{v.get('name') or v['voice_id']}{lang}"] = v["voice_id"]
    out["Giọng mặc định của VoiceStudio"] = "default"
    return out


VSTUDIO_CLONE_EXTS = ("wav", "mp3", "m4a", "ogg", "flac", "webm", "mp4")


def _multipart(fields: dict, files: dict) -> tuple[bytes, str]:
    """Dựng body multipart/form-data (thư viện chuẩn không có sẵn hàm này).
    `files` = {tên_trường: (tên_file, bytes)}."""
    import uuid
    boundary = "----veo3fs" + uuid.uuid4().hex
    out = bytearray()
    for k, v in fields.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n"
                f"{v}\r\n").encode("utf-8")
    for k, (fname, data) in files.items():
        safe = re.sub(r'[^A-Za-z0-9._-]', "_", fname) or "audio.wav"
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; "
                f"filename=\"{safe}\"\r\nContent-Type: application/octet-stream\r\n\r\n"
                ).encode("utf-8")
        out += data + b"\r\n"
    out += f"--{boundary}--\r\n".encode("utf-8")
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def vstudio_create_voice(name: str, audio: bytes, filename: str, ref_text: str) -> str:
    """Tạo giọng CLONE mới trong VoiceStudio (`POST /profiles`, kind=clone). Trả về ID.

    VoiceStudio LƯU giọng vào CSDL của nó -> các lần sau giọng tự có trong
    `list_vstudio_voices()`, không phải tạo lại.
    `ref_text` BẮT BUỘC: để trống thì VoiceStudio tự chạy Whisper để nghe ra chữ,
    mà máy chỉ cài model đọc (không có Whisper) -> lỗi hoặc tự tải thêm vài GB.
    """
    name, ref_text = (name or "").strip(), (ref_text or "").strip()
    if not name:
        raise VoiceError("Hãy đặt tên cho giọng mới.")
    if not ref_text:
        raise VoiceError("Hãy nhập lời thoại chính xác của file ghi âm (chữ Thái).")
    if len(audio or b"") < 1000:
        raise VoiceError("File ghi âm rỗng hoặc quá ngắn.")
    if not vstudio_alive(fresh=True):
        raise VoiceError(_VSTUDIO_DOWN_MSG)
    body, ctype = _multipart(
        {"name": name, "ref_text": ref_text, "language": "Thai", "kind": "clone"},
        {"ref_audio": (filename, audio)},
    )
    raw, _ = _vstudio_request("/profiles", body=body, content_type=ctype, timeout=120)
    try:
        data = json.loads(raw.decode("utf-8"))
        vid = data.get("id") or (data.get("profile") or {}).get("id")
    except Exception:
        vid = None
    if not vid:
        raise VoiceError(f"VoiceStudio không trả về mã giọng: {raw[:200]!r}")
    _log(f"[voice] VoiceStudio: tạo giọng clone '{name}' -> {vid}")
    return str(vid)


def vstudio_delete_voice(voice_id: str) -> None:
    """Xoá hẳn một giọng clone khỏi VoiceStudio (`DELETE /profiles/{id}`)."""
    if not voice_id or voice_id == "default":
        raise VoiceError("Không xoá được giọng mặc định.")
    _vstudio_request(f"/profiles/{voice_id}", method="DELETE", timeout=15)
    _log(f"[voice] VoiceStudio: đã xoá giọng {voice_id}")


def _synth_vstudio(text: str, voice: str, rate: float, out: Path) -> str:
    """Đọc `text` bằng VoiceStudio (`POST /v1/audio/speech`, chuẩn OpenAI). Trả .wav.

    `voice` = ID hồ sơ giọng (clone) hoặc 'default'. `language="th"` ép đọc tiếng
    Thái. VoiceStudio có sẵn tham số `speed` nên KHÔNG cần ffmpeg như Gemini.
    """
    payload = {
        "model": _vstudio_model(),
        "input": text[:4096],                     # giới hạn của API
        "voice": voice or "default",
        "response_format": "wav",
        "speed": max(0.25, min(4.0, float(rate))),
        "language": "th",
    }
    audio, ctype = _vstudio_request("/v1/audio/speech", payload, timeout=VSTUDIO_TIMEOUT_S)
    if len(audio) < 500 or "json" in (ctype or "").lower():
        raise VoiceError(f"VoiceStudio không trả về âm thanh ({ctype or 'rỗng'}).")
    out.write_bytes(audio)
    _log(f"[voice] VoiceStudio ({payload['model']}, giọng {voice}, "
         f"tốc độ {payload['speed']:.2f}) -> {out.name}")
    return str(out)


# ================================================================== TTS: đọc text
def list_voices(engine: str, model: str | None = None) -> dict:
    """Trả về {nhãn hiển thị: mã giọng} cho engine tương ứng.

    Gemini: lọc theo `model` (xem `gemini_voices`); không truyền model = model đầu."""
    if engine == ENGINE_GEMINI:
        return gemini_voices(model or GEMINI_TTS_MODELS[0])
    if engine == ENGINE_VSTUDIO:
        return list_vstudio_voices()      # lỗi kết nối -> VoiceError cho UI xử lý
    if engine == ENGINE_GCLOUD:
        try:
            return list_gcloud_voices() or dict(GCLOUD_TH_VOICES)
        except Exception:
            return dict(GCLOUD_TH_VOICES)
    return dict(EDGE_TH_VOICES)


def list_gcloud_voices() -> dict:
    """Lấy danh sách giọng th-TH thật từ Google Cloud (cần credentials)."""
    client = _gcloud_client()
    resp = client.list_voices(language_code="th-TH")
    out = {}
    for v in resp.voices:
        gender = {1: "Nam", 2: "Nữ"}.get(int(v.ssml_gender), "?")
        out[f"{v.name.replace('th-TH-', '')} ({gender})"] = v.name
    return out


def _gcloud_client():
    cred = (os.getenv("GOOGLE_TTS_CREDENTIALS")
            or os.getenv("GOOGLE_APPLICATION_CREDENTIALS") or "").strip()
    if cred and Path(cred).exists():
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = cred
    try:
        from google.cloud import texttospeech
    except Exception as e:
        raise VoiceError(
            f"Thiếu thư viện google-cloud-texttospeech ({e}). "
            "Chạy: pip install google-cloud-texttospeech"
        )
    try:
        return texttospeech.TextToSpeechClient()
    except Exception as e:
        raise VoiceError(
            "Không dùng được Google Cloud TTS (thiếu/sai credentials). Hãy thêm "
            "`GOOGLE_TTS_CREDENTIALS=<đường dẫn file json>` vào .env, hoặc chuyển "
            f"sang engine '{ENGINE_EDGE}'. Chi tiết: {e}"
        )


def _rate_to_edge(rate: float) -> str:
    """1.05 -> '+5%' ; 0.92 -> '-8%' (edge-tts nhận chuỗi phần trăm)."""
    pct = int(round((rate - 1.0) * 100))
    return f"{pct:+d}%"


# --- Gemini TTS ---------------------------------------------------------------
def _parse_audio_mime(mime_type: str) -> tuple[int, int]:
    """'audio/L16;rate=24000' -> (bits_per_sample, sample_rate). Mặc định 16/24000."""
    bits, rate = 16, 24000
    for param in (mime_type or "").split(";"):
        param = param.strip()
        if param.lower().startswith("rate="):
            try:
                rate = int(param.split("=", 1)[1])
            except (ValueError, IndexError):
                pass
        elif param.startswith("audio/L"):
            try:
                bits = int(param.split("L", 1)[1])
            except (ValueError, IndexError):
                pass
    return bits, rate


def _pcm_to_wav(audio: bytes, mime_type: str) -> bytes:
    """Bọc header WAV cho PCM thô mà Gemini trả về (http://soundfile.sapp.org/doc/WaveFormat/)."""
    bits, sample_rate = _parse_audio_mime(mime_type)
    channels = 1
    block_align = channels * (bits // 8)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(audio), b"WAVE",
        b"fmt ", 16, 1, channels, sample_rate,
        sample_rate * block_align, block_align, bits,
        b"data", len(audio),
    )
    return header + audio


def _synth_gemini(text: str, voice: str, style: str | None, out: Path,
                  api_key: str | None = None, model: str | None = None) -> str:
    """Đọc `text` bằng Gemini TTS. Trả về đường dẫn file .wav.

    `model` chạy trước, các model còn lại trong GEMINI_TTS_MODELS làm dự phòng.

    Gemini TTS KHÔNG có tham số tốc độ — tốc độ do `_apply_rate_ffmpeg` xử lý sau.
    """
    from google.genai import types
    # Xoay vòng KEY: quota free của Gemini TTS chỉ ~10 lượt/ngày cho mỗi model
    # trên mỗi key, nên đây là chỗ các key dự phòng có tác dụng rõ nhất.
    clients = _clients(api_key)

    style_txt = (style or DEFAULT_TTS_STYLE).strip()
    prompt = (
        "Đọc đoạn lời thoại dưới đây theo đúng chỉ đạo phong cách. "
        "Chỉ đọc phần lời thoại, không đọc tiêu đề hay chỉ dẫn.\n\n"
        f"# Chỉ đạo phong cách\n{style_txt}\n\n"
        f"# Lời thoại\n{text}"
    )
    # gemini-3.8: phong cách tách riêng khỏi lời thoại (đúng mẫu code AI Studio),
    # nên model không còn nguy cơ đọc to phần chỉ dẫn.
    contents_meta = [types.Content(role="user", parts=[types.Part(
        text=f"## Transcript:\n{text}",
        speech_metadata=types.SpeechMetadata(style=style_txt),
    )])]
    cfg = types.GenerateContentConfig(
        temperature=1,
        response_modalities=["audio"],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
            )
        ),
    )

    last = None
    order = _gemini_model_order(model, voice)
    for model in order:
        for key, cli in clients:
            buf, mime = bytearray(), ""
            try:
                contents = (contents_meta if model in MODELS_WITH_SPEECH_METADATA
                            else [prompt])
                for chunk in cli.models.generate_content_stream(
                        model=model, contents=contents, config=cfg):
                    if not chunk.parts:
                        continue
                    inline = chunk.parts[0].inline_data
                    if inline and inline.data:
                        buf.extend(inline.data)      # GỘP mọi chunk vào MỘT file
                        mime = mime or (inline.mime_type or "")
            except Exception as e:
                last = e
                kind = _err_kind(e)
                _log(f"[voice] TTS {model} / key ...{key[-6:]}: {kind} - {e}")
                if kind == "dead":
                    break                            # model bỏ rồi: sang model khác
                continue                             # hết quota/nghẽn: thử key sau

            if not buf:
                last = "model không trả về dữ liệu âm thanh"
                continue

            data = bytes(buf)
            if "wav" not in mime.lower() and "mpeg" not in mime.lower():
                data = _pcm_to_wav(data, mime)       # PCM thô -> bọc header WAV
            out.write_bytes(data)
            _log(f"[voice] Gemini TTS ({model}, giọng {voice}, "
                 f"key ...{key[-6:]}) -> {out.name}")
            return str(out)

    n_key = len(clients)
    # Giọng nhân vật không lùi được về 2.5 -> chỉ người dùng cách dùng bản backup.
    backup = (" Hoặc chọn Model đọc 'Gemini 2.5 Flash' (bản backup, dùng giọng cũ, "
              "quota tính riêng)." if voice in CHARACTER_VOICE_IDS else "")
    if _err_kind(last) == "key":
        raise VoiceError(
            f"Hết quota Gemini TTS trên CẢ {n_key} key — gói free chỉ cho khoảng 10 "
            f"lượt MỖI NGÀY cho mỗi model trên mỗi key, và app đã thử hết "
            f"{len(order)} model. Đợi sang ngày mai, thêm key vào "
            f"GEMINI_API_KEYS trong .env, hoặc chuyển sang engine '{ENGINE_EDGE}' "
            f"(miễn phí, không giới hạn).{backup} Chi tiết: {last}"
        )
    raise VoiceError(
        f"Gemini TTS không đọc được (đã thử {len(order)} model × "
        f"{n_key} key). Có thể chuyển sang engine '{ENGINE_EDGE}'. Chi tiết: {last}"
    )


def _apply_rate_ffmpeg(path: str, rate: float) -> str:
    """Đổi tốc độ đọc bằng ffmpeg `atempo` (giữ nguyên cao độ).

    Dùng cho engine không có tham số tốc độ (Gemini TTS). Lỗi bất kỳ -> giữ file gốc.
    """
    rate = max(0.5, min(2.0, float(rate)))           # giới hạn của filter atempo
    src = Path(path)
    tmp = src.with_name(src.stem + "_tempo" + src.suffix)
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        subprocess.run(
            [exe, "-y", "-loglevel", "error", "-i", str(src),
             "-filter:a", f"atempo={rate:.4f}", str(tmp)],
            check=True, capture_output=True,
        )
        if tmp.exists() and tmp.stat().st_size > 500:
            os.replace(tmp, src)
            return str(src)
        raise RuntimeError("ffmpeg tạo file rỗng")
    except Exception as e:
        _log(f"[voice] Không đổi được tốc độ bằng ffmpeg ({e}) — giữ tốc độ gốc.")
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return str(src)


def synth(text: str, engine: str, voice: str, rate: float = 1.0,
          out_path: str | None = None, style: str | None = None,
          api_key: str | None = None, model: str | None = None) -> str:
    """Đọc `text` thành file âm thanh. `rate` là hệ số tốc độ (1.0 = gốc).

    `style` và `model` chỉ dùng cho Gemini TTS (phong cách đọc / model chạy trước).
    """
    text = (text or "").strip()
    if not text:
        raise VoiceError("Chưa có nội dung để đọc.")
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    out = Path(out_path) if out_path else VOICE_DIR / f"voice_{int(time.time()*1000)}.mp3"

    if engine == ENGINE_GEMINI:
        # Gemini trả PCM/WAV chứ không phải mp3 -> ép đuôi .wav cho đúng nội dung.
        path = _synth_gemini(text, voice, style, out.with_suffix(".wav"), api_key,
                             model=model)
        if abs(rate - 1.0) > 0.01:      # không có speaking_rate -> chỉnh sau bằng ffmpeg
            path = _apply_rate_ffmpeg(path, rate)
        return path

    if engine == ENGINE_VSTUDIO:
        return _synth_vstudio(text, voice, rate, out.with_suffix(".wav"))

    if engine == ENGINE_GCLOUD:
        from google.cloud import texttospeech
        client = _gcloud_client()
        resp = client.synthesize_speech(
            input=texttospeech.SynthesisInput(text=text),
            voice=texttospeech.VoiceSelectionParams(language_code="th-TH", name=voice),
            audio_config=texttospeech.AudioConfig(
                audio_encoding=texttospeech.AudioEncoding.MP3,
                speaking_rate=max(0.25, min(4.0, rate)),
            ),
        )
        out.write_bytes(resp.audio_content)
        return str(out)

    # edge-tts (mặc định): API bất đồng bộ -> chạy trong vòng lặp riêng.
    import asyncio
    import edge_tts

    async def _run():
        comm = edge_tts.Communicate(text, voice, rate=_rate_to_edge(rate))
        await comm.save(str(out))

    try:
        asyncio.run(_run())
    except RuntimeError:  # đã có event loop (hiếm khi ở Streamlit) -> chạy loop mới
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_run())
        finally:
            loop.close()
    except Exception as e:
        raise VoiceError(
            f"edge-tts đọc thất bại ({e}). Kiểm tra mạng, hoặc chuyển sang "
            f"'{ENGINE_GCLOUD}'."
        )
    if not out.exists() or out.stat().st_size < 500:
        raise VoiceError("edge-tts không tạo được file âm thanh (kết quả rỗng).")
    return str(out)


def preview_voice(engine: str, voice: str, style: str | None = None,
                  api_key: str | None = None, force: bool = False,
                  model: str | None = None) -> str:
    """Đọc một câu Thái ngắn để nghe thử giọng. Trả về đường dẫn file.

    Tên file cố định theo giọng nên bấm lại chỉ GHI ĐÈ, không làm rác thư mục.
    Mặc định DÙNG LẠI bản đã đọc nếu có (`force=True` để đọc mới): quota miễn phí
    chỉ ~10 lượt/ngày cho mỗi model, mà có tới 30 giọng để dò.
    Không đi qua `fit_to_duration` — nghe thử chỉ tốn đúng 1 lượt gọi.
    """
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    # Khoá cache theo cả MODEL (Gemini): đổi model mà dùng lại file cũ là nghe nhầm.
    tag = voice + (f"_{model}" if engine == ENGINE_GEMINI and model else "")
    stem = f"preview_{re.sub(r'[^A-Za-z0-9_-]', '_', tag)}"
    if not force:
        for cached in (VOICE_DIR / f"{stem}.wav", VOICE_DIR / f"{stem}.mp3"):
            if cached.exists() and cached.stat().st_size > 500:
                _log(f"[voice] Nghe thử: dùng lại {cached.name} (không tốn quota).")
                return str(cached)
    return synth(PREVIEW_TEXT_TH, engine, voice, 1.0,
                 out_path=str(VOICE_DIR / f"{stem}.mp3"), style=style, api_key=api_key,
                 model=model)


# ============================================================ đo & khớp thời lượng
def audio_duration(path: str) -> float:
    """Độ dài file âm thanh (giây)."""
    from moviepy import AudioFileClip
    clip = AudioFileClip(str(path))
    try:
        return float(clip.duration or 0.0)
    finally:
        try:
            clip.close()
        except Exception:
            pass


def video_duration(path: str) -> float:
    """Độ dài file video (giây)."""
    from moviepy import VideoFileClip
    clip = VideoFileClip(str(path))
    try:
        return float(clip.duration or 0.0)
    finally:
        try:
            clip.close()
        except Exception:
            pass


def pad_or_trim(path: str, target: float, out_path: str | None = None) -> str:
    """Ép file âm thanh dài ĐÚNG `target` giây: thiếu thì chèn lặng, thừa thì cắt."""
    from moviepy import AudioFileClip, CompositeAudioClip
    out = Path(out_path) if out_path else Path(path).with_name(
        Path(path).stem + "_fit.mp3")
    clip = comp = None
    try:
        clip = AudioFileClip(str(path))
        comp = CompositeAudioClip([clip])
        try:
            comp = comp.with_duration(target)      # moviepy 2.x
        except AttributeError:
            comp = comp.set_duration(target)       # moviepy 1.x
        comp.write_audiofile(str(out), logger=None)
        return str(out)
    except Exception as e:
        _log(f"[voice] Không chèn/cắt được khoảng lặng ({e}) — dùng file gốc.")
        return path
    finally:
        for c in (comp, clip):
            try:
                if c is not None:
                    c.close()
            except Exception:
                pass


def fit_to_duration(th: str, vi: str, target: float, engine: str, voice: str,
                    api_key: str | None = None, allow_rewrite: bool = True,
                    tolerance: float = FIT_TOLERANCE_S, progress=None,
                    style: str | None = None, model: str | None = None) -> dict:
    """Tạo voice dài KHỚP `target` giây.

    Chiến lược kết hợp: ưu tiên sửa TEXT cho vừa, lệch nhỏ thì chỉnh TỐC ĐỘ (±15%),
    cuối cùng chèn khoảng lặng cho khớp chính xác.

    Trả về dict: path, th, vi, rate, duration, target, diff, rounds, notes.
    """
    def _say(m):
        _log(f"[voice] {m}")
        if progress:
            try:
                progress(m)
            except Exception:
                pass

    if target <= 0:
        raise VoiceError("Chưa xác định được thời lượng video mục tiêu.")

    rate = 1.0
    notes = []
    path = None
    for rnd in range(1, FIT_MAX_ROUNDS + 1):
        _say(f"Vòng {rnd}: đọc thử ({len(th)} ký tự, tốc độ {rate:.2f}x)…")
        path = synth(th, engine, voice, rate, style=style, api_key=api_key,
                     model=model)
        dur = audio_duration(path)
        diff = dur - target
        _say(f"→ dài {dur:.2f}s / mục tiêu {target:.2f}s (lệch {diff:+.2f}s)")

        if abs(diff) <= tolerance:
            break

        ratio = dur / target if target else 1.0
        can_rate = RATE_MIN <= rate * ratio <= RATE_MAX
        if RATIO_RATE_ONLY[0] <= ratio <= RATIO_RATE_ONLY[1] and can_rate:
            rate = max(RATE_MIN, min(RATE_MAX, rate * ratio))
            notes.append(f"chỉnh tốc độ {rate:.2f}x")
            _say(f"Lệch ít → chỉnh tốc độ {rate:.2f}x rồi đọc lại.")
            continue

        if allow_rewrite and rnd < FIT_MAX_ROUNDS:
            try:
                factor = 1.0 / ratio
                _say(f"Lệch nhiều → nhờ Gemini viết lại {factor:.2f}× độ dài…")
                th, vi = rescale_script(th, factor, api_key)
                notes.append(f"viết lại text ({factor:.2f}×)")
                continue
            except VoiceError as e:
                _say(f"Không viết lại được ({e}) → chỉnh tốc độ trong giới hạn.")

        rate = max(RATE_MIN, min(RATE_MAX, rate * ratio))
        notes.append(f"chỉnh tốc độ {rate:.2f}x")
        path = synth(th, engine, voice, rate, style=style, api_key=api_key,
                     model=model)
        break

    dur = audio_duration(path)
    if abs(dur - target) > 0.05:      # chèn lặng / cắt cho khớp chính xác
        path = pad_or_trim(path, target)
        notes.append("chèn khoảng lặng" if dur < target else "cắt phần thừa")
        dur = audio_duration(path)

    return {
        "path": path, "th": th, "vi": vi, "rate": rate,
        "duration": dur, "target": target, "diff": dur - target,
        "notes": ", ".join(notes) or "khớp ngay từ đầu",
    }
