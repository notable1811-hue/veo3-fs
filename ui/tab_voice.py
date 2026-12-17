"""Tab 3 — nguồn tiếng cho video rồi xuất file hoàn chỉnh.

Hai chế độ, số bước khác nhau nên nhãn ①②③… sinh động bằng `_step()`:
- **Tạo giọng bằng TTS**: video vào → sản phẩm → kịch bản → giọng → tạo giọng
  khớp thời lượng → xuất.
- **Dùng file âm thanh có sẵn**: video vào → chọn file (cắt được) → xuất.

Video đầu vào cắt được thủ công (xem `ui/trim.py`); mốc cắt là KHÔNG phá huỷ,
chỉ áp lúc xuất.
"""

from pathlib import Path

import streamlit as st

import video_export
import voice_engine

from . import common, gallery, state, trim

K_TH = "vo_th_input"          # key của widget text_area ở bước kịch bản
K_TH_PENDING = "_vo_pending"  # khoá tạm, KHÔNG phải key widget

MODE_TTS = "Tạo giọng bằng TTS"
MODE_FILE = "Dùng file âm thanh có sẵn"

# Bộ đếm bước của lượt render hiện tại. Đặt lại ở đầu `render()`; các hàm bước
# gọi `_step()` như trước nên không phải chuyền tham số qua bảy chỗ.
_steps = common.Steps()

# Path các đoạn đã BỎ TÍCH "Dùng" — vẫn nằm trong danh sách (giữ thứ tự, mốc cắt)
# nhưng không tính vào thời lượng giọng đọc và không nối khi xuất. Lưu theo PATH,
# không theo vị trí, vì nút ↑/↓ đổi chỗ các đoạn. KHÔNG phải key widget: Streamlit
# xoá state của widget nào không được vẽ ở một lượt chạy, lưu ở đó là mất lựa chọn.
K_CLIP_SKIP = "_vo_clip_skip"


def _skipped() -> set:
    return st.session_state.setdefault(K_CLIP_SKIP, set())


def _use_key(path: str) -> str:
    import hashlib
    return "cl_use_" + hashlib.md5(path.encode("utf-8")).hexdigest()[:12]


def _on_use_toggle(path: str) -> None:
    if st.session_state.get(_use_key(path), True):
        _skipped().discard(path)
    else:
        _skipped().add(path)


def selected_clips() -> list:
    """Các đoạn được tích "Dùng", đúng thứ tự nối — nguồn duy nhất cho tổng thời
    lượng (TTS khớp theo đó) và cho bước xuất."""
    skip = _skipped()
    return [v for v in state.clips() if v not in skip]


def _step(title: str) -> None:
    """Tiêu đề bước, tự đánh số theo chế độ đang chọn (số bước khác nhau giữa
    chế độ TTS và chế độ dùng file âm thanh có sẵn)."""
    _steps.head(title)


def _queue_script(th: str, vi: str) -> None:
    """Hẹn cập nhật lời đọc + bản dịch cho lượt chạy SAU.

    Streamlit cấm sửa `session_state` của một widget sau khi widget đó đã được
    tạo trong lượt chạy hiện tại. Bước ⑤ chạy sau bước ③ (nơi text_area
    `vo_th_input` đã render) nên gán thẳng sẽ ném StreamlitAPIException, làm mất
    luôn cả bản dịch lẫn `st.rerun()` phía sau — ô kịch bản giữ text cũ trong khi
    audio đã đọc theo text mới. Gọi hàm này rồi `st.rerun()`.
    """
    st.session_state[K_TH_PENDING] = {"th": th, "vi": vi}


def _apply_pending() -> None:
    """Đổ giá trị đã hẹn vào widget. PHẢI gọi trước mọi widget của tab."""
    pending = st.session_state.pop(K_TH_PENDING, None)
    if pending:
        st.session_state[K_TH] = pending["th"]
        st.session_state["vo_vi"] = pending["vi"]
        st.session_state["vo_vi_src"] = pending["th"]


def render(user: str) -> None:
    _apply_pending()   # trước mọi widget, đừng chuyển xuống dưới
    global _steps
    _steps = common.Steps()   # đánh số lại từ đầu mỗi lượt chạy

    st.subheader("Nguồn tiếng & xuất video hoàn chỉnh")
    st.caption(
        "Chọn đoạn video (cắt được phần thừa), gắn giọng đọc — tự tạo bằng TTS "
        "hoặc dùng file âm thanh có sẵn — rồi xuất thành một file."
    )

    total_sec = _step1_clips()

    mode = st.segmented_control(
        "Nguồn tiếng", [MODE_TTS, MODE_FILE], default=MODE_TTS, key="vo_mode",
        help="Đã có sẵn file thu âm hoặc nhạc nền thì chọn 'Dùng file âm thanh "
             "có sẵn' — phần kịch bản và TTS sẽ được bỏ qua.",
    ) or MODE_TTS

    if mode == MODE_FILE:
        _step_audio_file(total_sec)
    else:
        ad_images = _step2_products()
        th_text = _step3_script(ad_images, total_sec)
        engine, voice_id, style, model = _step4_voice()
        _step5_generate(th_text, total_sec, engine, voice_id, style, model)

    _step_export()


def _mode() -> str:
    return st.session_state.get("vo_mode") or MODE_TTS


def _current_audio() -> dict | None:
    """Âm thanh sẽ lồng vào video, không phân biệt chế độ.

    Trả `{"path", "start", "end"}` — `start`/`end` là None nghĩa là dùng cả file.
    """
    if _mode() == MODE_FILE:
        a = st.session_state.get(state.K_EXT_AUDIO)
        if a and Path(a["path"]).exists():
            return a
        return None
    a = st.session_state.get("vo_audio")
    return {"path": a["path"], "start": None, "end": None} if a else None


# ------------------------------------------------------------------ video vào
def _step1_clips() -> float:
    _step("Video đầu vào (thứ tự nối = thứ tự dưới đây)")
    clips = state.clips()

    c_add, c_clear = st.columns(2)
    from_tab2 = [v for v in state.videos() if v not in clips]
    if c_add.button(f"Lấy {len(from_tab2)} video từ Tab 2", width="stretch",
                    icon=":material/add:", disabled=not from_tab2):
        clips.extend(from_tab2)
        st.rerun()
    if c_clear.button("Xoá hết danh sách", width="stretch",
                      icon=":material/delete:", disabled=not clips):
        st.session_state[state.K_CLIPS] = []
        _skipped().clear()
        st.rerun()

    up_vids = st.file_uploader(
        "Hoặc tải video lên (mp4)", type=["mp4"], accept_multiple_files=True,
        key="vo_upload_videos",
    )
    # Tên file theo băm nội dung nên upload lại cùng file không đẻ thêm bản sao,
    # và path giữ nguyên qua mọi rerun (giữ được cache thời lượng).
    for u in up_vids or []:
        p = common.save_upload(u.getvalue(), "uv_", ".mp4")
        if p not in clips:
            clips.append(p)

    if not clips:
        gallery.empty_state(
            "video_library", "Chưa có đoạn video nào",
            "Bấm 'Lấy video từ Tab 2' ở trên, hoặc tải file mp4 lên.")
        return 0.0

    # Danh sách dài (chục đoạn) thì cuộn trong khung riêng để trang không dài ra.
    box = st.container(border=True, height=320) if len(clips) > 8 else st.container()
    with box:
        for i, v in enumerate(clips):
            c_use, c_n, c_name, c_len, c_cut, c_up, c_dn, c_x = st.columns(
                [0.5, 0.5, 5, 1.4, 1.2, 1, 1, 1], vertical_alignment="center")
            used = v not in _skipped()
            c_use.checkbox("Dùng đoạn này", value=used, key=_use_key(v),
                           label_visibility="collapsed",
                           on_change=_on_use_toggle, args=(v,),
                           help="Bỏ tích = không tính vào thời lượng giọng đọc "
                                "và không nối vào video xuất (vẫn giữ trong danh sách)")
            c_n.markdown(f"**{i + 1}.**")
            if used:
                c_name.write(Path(v).name)
            else:
                c_name.markdown(f":gray[~~{Path(v).name}~~] :gray[(bỏ qua)]")
            c_len.caption(trim.label(v))
            # Nhãn phải có chữ — nút chỉ đặt `icon=` render ra không text lẫn
            # aria-label, người dùng thấy nút trống.
            if c_cut.button("Cắt", key=f"cl_cut_{i}", width="stretch",
                            help="Chọn (các) khoảng giữ lại của đoạn này"):
                trim.trim_dialog(v)
            if c_up.button("↑", key=f"cl_up_{i}", disabled=i == 0,
                           width="stretch", help="Đưa đoạn này lên trên"):
                clips[i - 1], clips[i] = clips[i], clips[i - 1]
                st.rerun()
            if c_dn.button("↓", key=f"cl_dn_{i}", disabled=i == len(clips) - 1,
                           width="stretch", help="Đưa đoạn này xuống dưới"):
                clips[i + 1], clips[i] = clips[i], clips[i + 1]
                st.rerun()
            if c_x.button("✕", key=f"cl_rm_{i}", width="stretch",
                          help="Bỏ đoạn này khỏi danh sách nối"):
                state.trims().pop(clips[i], None)
                _skipped().discard(clips[i])
                clips.pop(i)
                st.rerun()

    chosen = selected_clips()
    total_sec = common.total_duration(chosen, state.trims())
    n_cut = sum(1 for v in chosen if trim.is_trimmed(v))
    if not chosen:
        st.warning("Chưa tích đoạn nào — tích ô bên trái các đoạn muốn dùng.",
                   icon=":material/warning:")
    c_n, c_t = st.columns(2)
    with c_n.container(border=True):
        n_label = (str(len(chosen)) if len(chosen) == len(clips)
                   else f"{len(chosen)} / {len(clips)}")
        st.metric("Số đoạn dùng", n_label,
                  help=f"{n_cut} đoạn đã cắt bớt" if n_cut else "Chưa cắt đoạn nào")
    with c_t.container(border=True):
        st.metric("Tổng thời lượng", f"{total_sec:.2f}s",
                  help="Giọng đọc sẽ được tạo khớp đúng thời lượng này "
                       "(chỉ tính các đoạn đã tích).")
    with st.expander("Xem trước các đoạn", icon=":material/visibility:"):
        gallery.video_grid(clips, "vo_prev")
    return total_sec


# ------------------------------------------------------------- file âm thanh
def _step_audio_file(total_sec: float) -> None:
    _step("File âm thanh")
    up = st.file_uploader(
        "Tải file âm thanh (mp3, wav, m4a, aac, ogg)",
        type=["mp3", "wav", "m4a", "aac", "ogg"], key="vo_ext_upload",
    )
    saved = st.session_state.get(state.K_EXT_AUDIO) or {}

    if up is not None:
        # Tên theo băm nội dung: tải lại cùng file không đẻ thêm bản sao.
        path = common.save_upload(up.getvalue(), "aud_", Path(up.name).suffix.lower())
    else:
        path = saved.get("path") if saved.get("path") and Path(saved["path"]).exists() else None

    if not path:
        gallery.empty_state("music_note", "Chưa có file âm thanh",
                            "Tải lên một file để tiếp tục.")
        st.session_state.pop(state.K_EXT_AUDIO, None)
        return

    # Phải dùng audio_duration: VideoFileClip không mở được mp3/wav.
    dur = common.audio_duration(path)
    if dur <= 0:
        st.error("Không đọc được thời lượng file này — có thể file bị hỏng hoặc "
                 "ở định dạng không đọc được.", icon=":material/error:")
        st.session_state.pop(state.K_EXT_AUDIO, None)
        return

    start, end = trim.audio_range(path, dur)
    st.session_state[state.K_EXT_AUDIO] = {"path": path, "start": start, "end": end}

    used = end - start
    diff = used - total_sec
    msg = (f"Âm thanh dùng **{used:.2f}s** (từ {dur:.2f}s) / video "
           f"**{total_sec:.2f}s** — lệch {diff:+.2f}s.")
    if total_sec <= 0:
        st.caption("Chọn video ở bước trên để đối chiếu thời lượng.")
    elif abs(diff) < 0.5:
        st.success(msg, icon=":material/check_circle:")
    elif diff > 0:
        st.warning(msg + " Phần âm thanh dôi ra sẽ bị cắt ở cuối.",
                   icon=":material/warning:")
    else:
        st.warning(msg + " Phần video còn lại sẽ im lặng.",
                   icon=":material/warning:")


# ------------------------------------------------------------------ ②
def _step2_products() -> list:
    _step("Sản phẩm để phân tích")
    st.caption("Gemini nhìn ảnh này để viết lời quảng cáo. Không bắt buộc.")
    ad_images = []

    tab1_imgs = state.images()
    if tab1_imgs:
        ad_images.extend(gallery.picker_grid(tab1_imgs, "vo_img"))

    up_img = st.file_uploader(
        "Hoặc tải ảnh sản phẩm lên", type=["png", "jpg", "jpeg"],
        accept_multiple_files=True, key="vo_upload_imgs",
    )
    for u in up_img or []:
        ad_images.append(common.save_upload(u.getvalue(), "ai_", ".png"))
    return ad_images


# ------------------------------------------------------------------ ③
def _step3_script(ad_images: list, total_sec: float) -> str:
    _step("Kịch bản quảng cáo")
    notes = st.text_area(
        "Thông tin sản phẩm (tên, giá, khuyến mãi, lời kêu gọi…)",
        placeholder="VD: Áo sơ mi trắng cao cấp, 590 baht, giảm 30% hôm nay, nhắn tin đặt hàng",
        key="vo_notes", height=80,
    )

    c_gen, c_re = st.columns(2)
    if c_gen.button("Viết kịch bản Thái", width="stretch", type="primary",
                    icon=":material/edit_note:", disabled=total_sec <= 0,
                    help="Cần chọn video trước để biết thời lượng mục tiêu."
                         if total_sec <= 0 else None):
        try:
            with st.spinner("Gemini đang xem sản phẩm và viết kịch bản…"):
                th, vi = voice_engine.write_ad_script(ad_images, total_sec, notes)
            _queue_script(th, vi)
            st.session_state.pop("vo_audio", None)
            st.rerun()
        except voice_engine.VoiceError as e:
            st.error(str(e), icon=":material/error:")
        except Exception as e:  # noqa: BLE001
            st.error(f"Lỗi không mong đợi: {e}", icon=":material/error:")
    if c_re.button("Xoá để viết lại", width="stretch", icon=":material/refresh:"):
        for k in ("vo_th_input", "vo_vi", "vo_audio"):
            st.session_state.pop(k, None)
        st.rerun()

    col_th, col_vi = st.columns(2)
    with col_th:
        st.markdown("**🇹🇭 Lời đọc tiếng Thái** — sửa được, đây là phần sẽ đọc")
        th_text = st.text_area(
            "Kịch bản Thái", key="vo_th_input", height=240, label_visibility="collapsed",
            placeholder="Bấm 'Viết kịch bản Thái', hoặc tự dán lời đọc tiếng Thái vào đây…",
        )
    with col_vi:
        st.markdown("**🇻🇳 Bản dịch tiếng Việt** — chỉ để bạn duyệt, không đưa vào TTS")
        st.text_area(
            "Bản dịch", value=st.session_state.get("vo_vi", ""), height=240,
            disabled=True, label_visibility="collapsed",
        )

    # Bản dịch phải luôn khớp lời đọc; sửa tay tiếng Thái thì nhắc dịch lại.
    if th_text and th_text.strip() != st.session_state.get("vo_vi_src", "").strip():
        st.caption("Bạn đã sửa lời đọc — bản dịch bên phải chưa khớp.")
        if st.button("Dịch lại cho khớp", icon=":material/translate:"):
            try:
                with st.spinner("Đang dịch…"):
                    st.session_state["vo_vi"] = voice_engine.translate_vi(th_text)
                st.session_state["vo_vi_src"] = th_text
                st.rerun()
            except voice_engine.VoiceError as e:
                st.error(str(e), icon=":material/error:")
    return th_text


# ------------------------------------------------------------------ ④
def _step4_voice():
    _step("Giọng đọc")
    c1, c2 = st.columns(2)
    engine = c1.selectbox(
        "Engine", voice_engine.engines(), key="vo_engine",
        help="Gemini TTS: giọng biểu cảm, chỉ đạo được bằng lời, nhưng bản miễn "
             "phí giới hạn số lượt mỗi ngày. edge-tts: miễn phí không giới hạn. "
             "Google Cloud TTS cần cấu hình thêm — xem tài liệu hướng dẫn."
             + (" VoiceStudio: đọc bằng giọng clone, chạy trên máy, không giới hạn "
                "lượt — CHỈ dùng nội bộ." if voice_engine.vstudio_enabled() else ""),
    )
    if engine == voice_engine.ENGINE_VSTUDIO:
        # Giọng VoiceStudio là ID hồ sơ clone: KHÔNG được lùi về giọng edge-tts
        # như các engine khác — gửi mã giọng edge sang VoiceStudio sẽ lỗi.
        st.warning("Model đọc tiếng Thái của VoiceStudio (OmniVoice) chỉ được phép "
                   "dùng **phi thương mại** (giấy phép CC BY-NC). Chỉ dùng để thử "
                   "nghiệm nội bộ — đừng dùng cho quảng cáo đăng thật.",
                   icon=":material/gavel:")
        vs_ok = True
        try:
            voices = voice_engine.list_voices(engine)
        except voice_engine.VoiceError as e:
            st.error(str(e), icon=":material/link_off:")
            voices = {"Giọng mặc định của VoiceStudio": "default"}
            vs_ok = False
        # Giọng vừa tạo/xoá ở lượt trước: đặt lựa chọn TRƯỚC khi selectbox render
        # (gán sau khi render là StreamlitAPIException — xem _apply_pending).
        pend = st.session_state.pop("_vo_voice_pending", None)
        if pend is not None:
            st.session_state["vo_voice"] = pend if pend in voices else next(iter(voices))
    style = model = None
    voice_key, voice_col = "vo_voice", c2
    voice_help = None
    if engine == voice_engine.ENGINE_GEMINI:
        # Model chọn TRƯỚC giọng: danh sách giọng lọc theo model.
        labels = voice_engine.GEMINI_TTS_MODEL_LABELS
        model = c2.selectbox(
            "Model đọc", voice_engine.GEMINI_TTS_MODELS, key="vo_gemini_model",
            format_func=lambda m: labels.get(m, m),
            help="3.8 Flash / 3.8 Lite dùng bộ giọng nhân vật mới; 2.5 Flash là bản "
                 "backup, giữ 30 giọng cũ. Model chọn ở đây chạy trước, lỗi hoặc hết "
                 "lượt miễn phí thì app tự chuyển sang model khác đọc được cùng giọng.")
        voices = voice_engine.list_voices(engine, model)
        character = model in voice_engine.MODELS_WITH_CHARACTER_VOICES
        # Mỗi bộ giọng một key riêng: đổi qua lại giữa 3.8 và 2.5 vẫn nhớ giọng đã chọn.
        voice_key = "vo_voice_g38" if character else "vo_voice_g25"
        voice_col = st
        voice_help = ("Giọng nhân vật của Gemini 3.8, chia theo nhóm (Quảng cáo, "
                      "Podcast, Kể chuyện…). AI Studio không ghi giới tính — bấm nghe "
                      "thử." if character else
                      "Giọng cũ của bản 2.5. Giới tính trong ngoặc (≈Nam/≈Nữ) là PHỎNG "
                      "ĐOÁN — Google không công bố. Bấm nghe thử cho chắc.")
    elif engine != voice_engine.ENGINE_VSTUDIO:
        try:
            voices = voice_engine.list_voices(engine)
        except Exception:  # noqa: BLE001 - engine chưa cấu hình thì lùi về edge-tts
            voices = voice_engine.list_voices(voice_engine.ENGINE_EDGE)
    # Streamlit xoá state của widget KHÔNG được vẽ (ô giọng của bộ kia) -> lưu lựa
    # chọn vào khoá thường `_<key>_keep` rồi trả lại trước khi vẽ.
    keep = f"_{voice_key}_keep"
    if voice_key not in st.session_state and st.session_state.get(keep) in voices:
        st.session_state[voice_key] = st.session_state[keep]
    voice_label = voice_col.selectbox(
        "Giọng (tiếng Thái)", list(voices.keys()), key=voice_key, help=voice_help,
        on_change=lambda: st.session_state.__setitem__(
            keep, st.session_state.get(voice_key)),
    )
    if engine == voice_engine.ENGINE_VSTUDIO and vs_ok:
        _vstudio_voice_manager(voices, voice_label)

    # Chỉ Gemini TTS mới nhận chỉ đạo phong cách đọc bằng lời.
    if engine == voice_engine.ENGINE_GEMINI:
        style = st.text_area("Phong cách đọc (chỉ đạo cho Gemini)",
                             value=voice_engine.DEFAULT_TTS_STYLE, key="vo_style", height=80)
        if model in voice_engine.MODELS_WITH_CHARACTER_VOICES:
            st.caption("Mẹo: có thể chèn thẻ biểu cảm thẳng vào lời đọc tiếng Thái ở "
                       "trên, ví dụ `<short pause>`, `<chuckles>`.")
        else:
            st.caption("Bản 2.5 không hiểu thẻ biểu cảm như `<short pause>` — có thể "
                       "bị đọc thành chữ, nên xoá khỏi lời đọc.")

    # Nghe thử KHÔNG đụng tới vo_audio — hai việc tách rời. Mặc định
    # dùng lại bản đã đọc vì quota free chỉ ~10 lượt/ngày mỗi model.
    c_try, c_again = st.columns([2, 1])
    do_try = c_try.button("Nghe thử giọng", width="stretch",
                          icon=":material/hearing:")
    do_again = c_again.button("Đọc mới", width="stretch", icon=":material/replay:",
                              help="Bỏ qua bản đã lưu, gọi lại TTS (tốn 1 lượt).")
    if do_try or do_again:
        try:
            with st.spinner("Đang đọc thử một câu…"):
                st.session_state["vo_preview"] = voice_engine.preview_voice(
                    engine, voices[voice_label], style, force=do_again, model=model)
        except voice_engine.VoiceError as e:
            st.error(str(e), icon=":material/error:")
        except Exception as e:  # noqa: BLE001
            st.error(f"Lỗi không mong đợi: {e}", icon=":material/error:")
    if st.session_state.get("vo_preview"):
        st.audio(st.session_state["vo_preview"])
    return engine, voices[voice_label], style, model


def _vstudio_voice_manager(voices: dict, current_label: str) -> None:
    """Thêm giọng clone mới / xoá giọng — giọng LƯU trong VoiceStudio, dùng lại mãi.

    Tạo xong KHÔNG gán thẳng `vo_voice` (selectbox đã render ở trên) mà ghi cờ
    `_vo_voice_pending` rồi rerun; `_step4_voice` áp cờ trước khi render lại.
    """
    nonce = st.session_state.get("_vo_clone_nonce", 0)
    with st.expander("Thêm giọng mới (clone từ file ghi âm)", icon=":material/add:"):
        st.caption("Giọng tạo xong được LƯU trong VoiceStudio — lần sau chỉ cần chọn "
                   "trong danh sách 'Giọng'. Lần đầu đọc bằng giọng mới sẽ lâu hơn "
                   "(VoiceStudio phải phân tích file mẫu).")
        up = st.file_uploader(
            "File ghi âm mẫu (tiếng Thái, 10–20 giây, rõ tiếng, không nhạc nền)",
            type=list(voice_engine.VSTUDIO_CLONE_EXTS), key=f"vo_clone_file_{nonce}")
        if up is not None:
            st.audio(up)
        name = st.text_input("Tên giọng", key=f"vo_clone_name_{nonce}",
                             placeholder="Ví dụ: Chị Mai – giọng shop")
        ref = st.text_area("Lời thoại CHÍNH XÁC trong file ghi âm (chữ Thái)",
                           key=f"vo_clone_text_{nonce}", height=80,
                           help="Gõ đúng từng chữ người trong file nói. Sai lời thoại "
                                "thì giọng clone đọc lơ lớ hoặc lẫn tiếng.")
        ok = st.checkbox("Tôi có quyền dùng giọng này (giọng của tôi, hoặc người "
                         "trong file đã đồng ý cho clone).", key=f"vo_clone_ok_{nonce}")
        missing = ("Chưa chọn file ghi âm." if up is None else
                   "Chưa đặt tên giọng." if not name.strip() else
                   "Chưa nhập lời thoại." if not ref.strip() else
                   "Chưa xác nhận quyền dùng giọng." if not ok else
                   "Tên này đã có trong danh sách — đặt tên khác." if any(
                       lbl.split(" [")[0].strip().lower() == name.strip().lower()
                       for lbl in voices) else "")
        if st.button("Tạo giọng", type="primary", icon=":material/record_voice_over:",
                     disabled=bool(missing), help=missing or None):
            try:
                with st.spinner("Đang gửi file mẫu cho VoiceStudio…"):
                    vid = voice_engine.vstudio_create_voice(
                        name, up.getvalue(), up.name, ref)
                new_label = next((lbl for lbl, v in voice_engine.list_voices(
                    voice_engine.ENGINE_VSTUDIO).items() if v == vid), None)
                st.session_state["_vo_voice_pending"] = new_label
                st.session_state["_vo_clone_nonce"] = nonce + 1   # xoá trắng form
                st.session_state["_vo_clone_msg"] = f"Đã tạo và lưu giọng '{name.strip()}'."
                st.rerun()
            except voice_engine.VoiceError as e:
                st.error(str(e), icon=":material/error:")

    msg = st.session_state.pop("_vo_clone_msg", None)
    if msg:
        st.success(msg, icon=":material/check_circle:")

    vid = voices.get(current_label)
    if vid and vid != "default":
        with st.expander(f"Xoá giọng '{current_label}'", icon=":material/delete:"):
            sure = st.checkbox("Xoá hẳn khỏi VoiceStudio (không khôi phục được)",
                               key=f"vo_del_ok_{vid}")
            if st.button("Xoá giọng này", disabled=not sure, key=f"vo_del_{vid}"):
                try:
                    voice_engine.vstudio_delete_voice(vid)
                    st.session_state["_vo_voice_pending"] = ""   # về mục đầu
                    st.session_state["_vo_clone_msg"] = f"Đã xoá giọng '{current_label}'."
                    st.rerun()
                except voice_engine.VoiceError as e:
                    st.error(str(e), icon=":material/error:")


# ------------------------------------------------------------------ ⑤
def _step5_generate(th_text: str, total_sec: float, engine, voice_id, style,
                    model=None) -> None:
    _step("Tạo giọng đọc khớp thời lượng")

    blocker = ""
    if not (th_text or "").strip():
        blocker = "Chưa có lời đọc tiếng Thái."
    elif total_sec <= 0:
        blocker = "Chưa chọn video nên chưa biết thời lượng mục tiêu."
    elif engine == voice_engine.ENGINE_VSTUDIO and not voice_engine.vstudio_alive():
        # Loopback bị từ chối kết nối thì trả lời ngay, không tốn 2s mỗi rerun.
        blocker = "Chưa mở VoiceStudio — mở app VoiceStudio rồi bấm lại."

    if st.button("Tạo giọng đọc khớp thời lượng", type="primary",
                 icon=":material/graphic_eq:",
                 width="stretch", disabled=bool(blocker),
                 help=blocker or None):
        status = st.empty()
        try:
            with st.spinner("Đang đọc và căn cho khớp thời lượng…"):
                res = voice_engine.fit_to_duration(
                    th_text, st.session_state.get("vo_vi", ""), total_sec,
                    engine, voice_id, progress=lambda m: status.info(m), style=style,
                    model=model,
                )
            status.empty()
            st.session_state["vo_audio"] = res
            # Vòng khớp có thể đã viết lại text -> cập nhật cả lời đọc lẫn bản dịch.
            if res["th"] != th_text:
                _queue_script(res["th"], res["vi"])
            st.rerun()
        except voice_engine.VoiceError as e:
            status.empty()
            st.error(str(e), icon=":material/error:")
        except Exception as e:  # noqa: BLE001
            status.empty()
            st.error(f"Lỗi không mong đợi: {e}", icon=":material/error:")
    if blocker:
        common.locked(blocker)

    audio = st.session_state.get("vo_audio")
    if audio:
        st.audio(audio["path"])
        st.success(
            f"Dài **{audio['duration']:.2f}s** / mục tiêu **{audio['target']:.2f}s** "
            f"(lệch {audio['diff']:+.2f}s, tốc độ {audio['rate']:.2f}x) — {audio['notes']}",
            icon=":material/check_circle:",
        )
        # Gemini TTS trả .wav, các engine khác .mp3 -> khai báo mime cho đúng.
        mime = "audio/wav" if audio["path"].lower().endswith(".wav") else "audio/mpeg"
        common.download_button("Tải file giọng đọc", audio["path"], mime,
                               key="dl_voice", icon=":material/download:")


# ------------------------------------------------------------- nhạc nền
K_MUSIC_NONCE = "_vo_music_nonce"   # đổi số này để RESET ô tải nhạc


def _music_block(total_sec: float) -> dict | None:
    """Nhạc nền TUỲ CHỌN cho video xuất ra. Trả {"path","volume","loop"} hoặc None.

    Để trong expander đóng sẵn: đây là phần phụ, không tải nhạc thì video ra y
    như trước. Áp cho CẢ HAI chế độ nguồn tiếng vì nó nằm ở bước xuất.
    """
    saved = st.session_state.get(state.K_MUSIC) or {}
    with st.expander("Nhạc nền (không bắt buộc)", icon=":material/music_note:"):
        # Key ô tải có hậu tố đổi được: Streamlit không cho xoá file trong
        # file_uploader bằng code, cấp KEY MỚI mới là cách reset (xem ui/trim.py).
        nonce = st.session_state.get(K_MUSIC_NONCE, 0)
        up = st.file_uploader(
            "Tải file nhạc (mp3, wav, m4a, aac, ogg)",
            type=["mp3", "wav", "m4a", "aac", "ogg"],
            key=f"vo_music_upload_{nonce}",
        )
        if up is not None:
            path = common.save_upload(up.getvalue(), "bgm_",
                                      Path(up.name).suffix.lower())
        else:
            path = (saved.get("path")
                    if saved.get("path") and Path(saved["path"]).exists() else None)

        if not path:
            st.caption("Chưa chọn nhạc — video xuất ra chỉ có giọng đọc.")
            st.session_state.pop(state.K_MUSIC, None)
            return None

        # Phải dùng audio_duration: VideoFileClip không mở được mp3/wav.
        dur = common.audio_duration(path)
        if dur <= 0:
            st.error("Không đọc được file nhạc này — có thể file hỏng hoặc ở "
                     "định dạng không đọc được.", icon=":material/error:")
            st.session_state.pop(state.K_MUSIC, None)
            return None

        st.audio(path)
        c_vol, c_loop = st.columns([3, 2], vertical_alignment="center")
        volume = c_vol.slider(
            "Âm lượng nhạc nền", 0.0, 1.0,
            float(saved.get("volume", video_export.DEFAULT_MUSIC_VOLUME)), 0.05,
            key="vo_music_vol",
            help="Để nhỏ thôi — nhạc chạy dưới giọng đọc. Giọng đọc luôn giữ "
                 "nguyên âm lượng.",
        )
        loop = c_loop.checkbox(
            "Lặp lại nhạc cho hết video", value=bool(saved.get("loop", True)),
            key="vo_music_loop",
            help="Nhạc ngắn hơn video thì phát lại từ đầu cho tới hết.",
        )

        if total_sec <= 0:
            st.caption("Chọn video ở bước trên để đối chiếu thời lượng.")
        elif dur >= total_sec:
            st.caption(f"Nhạc dài **{dur:.2f}s** / video **{total_sec:.2f}s** — "
                       "phần dôi ra bị cắt ở cuối.")
        elif loop:
            st.caption(f"Nhạc dài **{dur:.2f}s** / video **{total_sec:.2f}s** — "
                       "nhạc sẽ lặp lại cho hết video.")
        else:
            st.caption(f"Nhạc dài **{dur:.2f}s** / video **{total_sec:.2f}s** — "
                       "phần video còn lại sẽ không có nhạc.")
        st.caption(f"Nhạc được vuốt nhỏ dần ở {video_export.MUSIC_FADEOUT:.0f} "
                   "giây cuối cho khỏi cụt tiếng.")

        if st.button("Bỏ nhạc nền", icon=":material/close:", key="vo_music_clear",
                     help="Gỡ file nhạc đang chọn"):
            st.session_state.pop(state.K_MUSIC, None)
            st.session_state[K_MUSIC_NONCE] = nonce + 1
            st.rerun()

        info = {"path": path, "volume": float(volume), "loop": bool(loop)}
        st.session_state[state.K_MUSIC] = info
        return info


# ------------------------------------------------------------------ xuất
def _step_export() -> None:
    # Có âm thanh là hiện phần xuất ngay, không qua bước duyệt riêng.
    audio = _current_audio()
    if not audio:
        return

    _step("Xuất video hoàn chỉnh")
    clips = selected_clips()
    bg = st.slider(
        "Âm lượng tiếng nền của video gốc", 0.0, 1.0,
        video_export.DEFAULT_BG_VOLUME, 0.05,
        help="0 = tắt hẳn (khuyến nghị cho quảng cáo, để giọng đọc rõ).",
    )
    music = _music_block(common.total_duration(clips, state.trims()))
    if st.button("Xuất video hoàn chỉnh", type="primary", width="stretch",
                 icon=":material/movie_edit:", disabled=not clips):
        try:
            with st.spinner("Đang nối video, lồng tiếng"
                            + (" và ghép nhạc nền…" if music else "…")):
                v_trim = None
                if audio.get("start") is not None:
                    v_trim = (audio["start"], audio["end"])
                final = video_export.merge_with_voice(
                    clips, audio["path"], bg_volume=bg,
                    trims=state.trims(), voice_trim=v_trim,
                    music_path=(music or {}).get("path"),
                    music_volume=(music or {}).get(
                        "volume", video_export.DEFAULT_MUSIC_VOLUME),
                    music_loop=(music or {}).get("loop", True))
            st.session_state[state.K_FINAL] = final
            st.rerun()
        except video_export.ExportError as e:
            st.error(str(e), icon=":material/error:")
        except Exception as e:  # noqa: BLE001
            st.error(f"Lỗi không mong đợi: {e}", icon=":material/error:")

    final_path = st.session_state.get(state.K_FINAL)
    if final_path and Path(final_path).exists():
        st.markdown("#### 🎉 Video thành phẩm")
        gallery.final_video(final_path)
