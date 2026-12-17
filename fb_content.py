"""
Viết CAPTION bài đăng Facebook bằng Gemini (tiếng Thái + bản dịch tiếng Việt).

Toàn bộ hạ tầng Gemini dùng lại từ `voice_engine.py` — `_gemini_client()` (đọc
GEMINI_API_KEY từ .env), `_gen_json()` (ép JSON, bóc rào ```json, thử lần lượt
nhiều model) và `translate_vi()`. Viết mới một lớp gọi Gemini thứ hai là tự chuốc
lấy hai chỗ phải sửa mỗi khi đổi model.

Vì sao KHÔNG dùng thẳng `voice_engine.write_ad_script()`? Nó viết LỜI ĐỌC cho
voice-over: văn nói, cấm emoji, cấm hashtag, cấm xuống dòng. Caption bài đăng gần
như ngược lại — có emoji, ngắt dòng, hashtag, và lời kêu gọi nhắn tin dạng chữ.
Cùng hạ tầng, khác prompt.
"""

from __future__ import annotations

import re
from pathlib import Path

from voice_engine import VoiceError, _gemini_client, _gen_json, translate_vi

__all__ = ["write_caption", "translate_vi", "VoiceError", "append_messenger_link",
           "TONES", "LENGTHS"]

TONES = {
    "Bán hàng trực tiếp": "thúc đẩy chốt đơn ngay, nhấn giá trị và ưu đãi",
    "Kể chuyện": "mở đầu bằng một tình huống đời thường rồi dẫn vào sản phẩm",
    "Gây tò mò": "mở đầu bằng câu hỏi hoặc điều bất ngờ, giữ người đọc lại",
    "Sang trọng": "ngôn từ tinh tế, nhấn chất lượng và đẳng cấp, ít emoji",
}

LENGTHS = {
    "Ngắn (1–2 dòng)": "1-2 dòng, dưới 200 ký tự",
    "Vừa (3–5 dòng)": "3-5 dòng, khoảng 300-500 ký tự",
    "Dài (có bullet)": "6-10 dòng, có gạch đầu dòng liệt kê lợi ích",
}

# Nhiều nhất 4 ảnh gửi kèm — đủ để Gemini nhận ra sản phẩm, không phí quota.
MAX_REF_IMAGES = 4

# Video thì cắt vài khung hình. Hai video là đủ cho một bài đăng; lấy đầu/giữa/
# cuối để thấy cả sản phẩm lẫn bối cảnh mà không nhồi cả chục ảnh vào prompt.
MAX_REF_VIDEOS = 2
VIDEO_FRAME_POS = (0.15, 0.50, 0.85)


def _image_parts(image_paths):
    """Đọc ảnh sản phẩm thành các Part để Gemini nhìn được sản phẩm thật."""
    from google.genai import types

    parts = []
    for p in (image_paths or [])[:MAX_REF_IMAGES]:
        try:
            data = Path(p).read_bytes()
            mime = "image/png" if str(p).lower().endswith(".png") else "image/jpeg"
            parts.append(types.Part.from_bytes(data=data, mime_type=mime))
        except Exception:
            continue
    return parts


def _video_frame_parts(video_paths):
    """Cắt vài khung hình từ video thành Part để Gemini NHÌN được sản phẩm.

    Gemini đọc ảnh chứ không đọc file .mp4 gửi thẳng. Mà luồng chính của app là
    Tab 3 → video hoàn chỉnh → Tab 4, tức phần lớn bài đăng CHỈ có video: bỏ qua
    video đồng nghĩa Gemini viết caption trong tình trạng mù hoàn toàn, chỉ dựa
    vào ô "Thông tin sản phẩm" mà ô đó thường để trống. Đó chính là lý do caption
    trước đây sáo rỗng và không ăn khớp sản phẩm.

    Dùng cv2 (đã có sẵn cho `watermark.py`) và encode JPEG trong RAM — không đẻ
    file tạm trong `outputs/`. Lỗi ở một video thì bỏ qua video đó, không làm
    chết cả luồng viết caption (cùng kiểu chịu lỗi mềm như `_image_parts`).
    """
    from google.genai import types

    import cv2

    parts = []
    for p in (video_paths or [])[:MAX_REF_VIDEOS]:
        cap = None
        try:
            cap = cv2.VideoCapture(str(p))
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if total <= 0:
                continue
            for pos in VIDEO_FRAME_POS:
                cap.set(cv2.CAP_PROP_POS_FRAMES, min(int(total * pos), total - 1))
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue
                ok, buf = cv2.imencode(".jpg", frame,
                                       [cv2.IMWRITE_JPEG_QUALITY, 85])
                if ok:
                    parts.append(types.Part.from_bytes(
                        data=buf.tobytes(), mime_type="image/jpeg"))
        except Exception:
            continue
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
    return parts


def _split_hashtags(raw: str) -> list:
    """Tách chuỗi hashtag Gemini trả về thành danh sách '#tag' đã chuẩn hoá.

    Gemini trả hashtag lúc thì cách nhau bằng dấu cách, lúc bằng dấu phẩy, lúc
    thiếu dấu '#'. `_gen_json` lại ép mọi giá trị về chuỗi (nên không xin được
    mảng JSON), vì vậy chuẩn hoá ở đây.
    """
    tags = []
    for tok in re.split(r"[,\s]+", (raw or "").strip()):
        tok = tok.strip().lstrip("#").strip()
        if not tok:
            continue
        tag = "#" + tok
        if tag not in tags:
            tags.append(tag)
    return tags


def write_caption(image_paths=None, video_paths=None, notes: str = "",
                  tone: str = "", length: str = "",
                  api_key: str | None = None) -> dict:
    """Viết caption quảng cáo TIẾNG THÁI cho bài đăng Facebook.

    `image_paths` là ảnh đăng kèm, `video_paths` là video đăng kèm — video được
    cắt thành khung hình (`_video_frame_parts`) vì Gemini không đọc file .mp4.
    Truyền ĐÚNG media sắp đăng vào đây là điều kiện để caption bám sát sản phẩm;
    không có hình nào thì prompt tự chuyển sang chế độ "chỉ dựa vào ghi chú".

    Trả về `{"th": ..., "vi": ..., "hashtags": [...]}`. Lấy cả bản Thái lẫn bản
    dịch Việt trong MỘT lần gọi để bản dịch luôn khớp caption và tiết kiệm quota
    — cùng lý do với `voice_engine.write_ad_script`.
    """
    client = _gemini_client(api_key)

    tone_hint = TONES.get(tone, tone or "bán hàng trực tiếp, thân thiện")
    len_hint = LENGTHS.get(length, length or "3-5 dòng")

    parts = _image_parts(image_paths) + _video_frame_parts(video_paths)
    if parts:
        source = (
            "Các ảnh gửi kèm là ẢNH ĐĂNG KÈM và KHUNG HÌNH cắt ra từ CHÍNH video "
            "sắp đăng (đầu - giữa - cuối video). Hãy NHÌN KỸ và viết về ĐÚNG sản "
            "phẩm trong đó: đúng loại đồ, đúng màu sắc, chất liệu, kiểu dáng, chi "
            "tiết nổi bật và bối cảnh. Gọi tên sản phẩm cho cụ thể, đừng nói "
            "chung chung kiểu 'sản phẩm này'.\n"
        )
    else:
        source = (
            "KHÔNG có hình ảnh nào kèm theo. Chỉ được dựa vào phần Thông tin sản "
            "phẩm bên dưới; TUYỆT ĐỐI không suy đoán hình dáng, màu sắc hay chất "
            "liệu của sản phẩm.\n"
        )

    prompt = (
        "Bạn là copywriter quảng cáo Facebook Ads tại Thái Lan.\n"
        "Hãy viết CAPTION (nội dung bài đăng) bằng TIẾNG THÁI cho một bài quảng "
        "cáo sản phẩm trên Facebook.\n"
        + source +
        "Yêu cầu:\n"
        f"- Giọng điệu: {tone_hint}.\n"
        f"- Độ dài: {len_hint}.\n"
        "- DÒNG ĐẦU TIÊN là câu HOOK, đứng riêng một dòng, TỐI ĐA 10 TỪ. Hook "
        "phải nói thẳng vào thứ nhìn thấy trong hình (món đồ + điểm hấp dẫn nhất "
        "của nó). Không chào hỏi, không dẫn dắt vòng vo — người xem chỉ thấy 1-2 "
        "dòng đầu trước khi phải bấm 'xem thêm'.\n"
        "- CẤM nói sáo rỗng. Không dùng những câu vô nghĩa kiểu 'cơ hội vàng', "
        "'đừng bỏ lỡ', 'giải quyết mọi vấn đề của bạn', 'thay đổi cuộc sống', "
        "'sản phẩm chất lượng cao', 'điều tuyệt vời nhất'. MỖI câu phải nói được "
        "một điều CỤ THỂ về sản phẩm (kiểu dáng, chất liệu, cách phối đồ, dịp "
        "mặc, cảm giác khi dùng).\n"
        "- LỖI NẶNG NHẤT LÀ BỊA: tuyệt đối KHÔNG nhắc tới giá, giảm giá, quà "
        "tặng, ưu đãi, 'số lượng có hạn', hạn chót, hay bất kỳ con số nào nếu "
        "chúng KHÔNG có trong phần Thông tin sản phẩm bên dưới. Không có thì "
        "không nói, chứ không được tự nghĩ ra.\n"
        "- Mỗi dòng một ý, có ngắt dòng cho dễ đọc. Emoji tối đa 1 cái mỗi dòng "
        "và không quá 3 cái cho cả bài.\n"
        "- Kết bằng lời kêu gọi NHẮN TIN để được tư vấn/đặt hàng.\n"
        "- KHÔNG dùng markdown (không **, không ##). Đây là ô nhập của Facebook, "
        "markdown sẽ hiện ra nguyên ký tự.\n"
        f"{('Thông tin sản phẩm: ' + notes.strip()) if notes.strip() else ''}\n"
        'Trả về JSON: {"th": "<caption tiếng Thái>", '
        '"vi": "<bản dịch tiếng Việt sát nghĩa để người Việt duyệt>", '
        '"hashtags": "<5-8 hashtag tiếng Thái bám đúng sản phẩm trong hình, '
        'cách nhau bằng dấu cách>"}'
    )

    parts.append(prompt)

    out = _gen_json(client, parts, ("th", "vi", "hashtags"))
    return {
        "th": out["th"].strip(),
        "vi": out["vi"].strip(),
        "hashtags": _split_hashtags(out["hashtags"]),
    }


def append_messenger_link(caption: str, page_id: str) -> str:
    """Chèn link m.me vào cuối caption.

    Dùng khi người dùng KHÔNG gắn nút hành động thật (`fb_engine._attach_cta`) —
    lúc đó link trong caption là cách duy nhất còn lại để người xem nhắn tin.
    Chỉ gọi được khi Page có ID THẬT: phần lớn Page lấy từ Business Settings chỉ
    có `asset_id`, nhét vào m.me sẽ ra link chết.
    """
    link = f"https://m.me/{page_id}"
    caption = (caption or "").strip()
    if link in caption:
        return caption
    return f"{caption}\n\n💬 {link}".strip()
