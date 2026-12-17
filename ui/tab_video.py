"""Tab 2 — biến 1–10 ảnh thành 1–10 video (chế độ Khung hình của Flow)."""

from pathlib import Path

import streamlit as st

from . import common, gallery, jobs, prompts, state

# KHÔNG để `@batdau` trong prompt mặc định. Ở chế độ Khung hình, gõ `@` mở đúng
# cái bảng mà Flow dùng để GÁN ảnh vào ô Bắt đầu/Kết thúc, nên nó nhét ảnh vào ô
# Kết thúc đang trống và lượt tạo hỏng ("Rất tiếc, đã xảy ra lỗi"). Để token ở
# đây là mọi lượt mặc định đều dính. Ai cần thì tự gõ, và engine có chốt chặn
# `_ensure_end_slot_empty` lo phần còn lại.
DEFAULT_PROMPT = (
    "Người mẫu đứng yên, vải áo khẽ lay trong gió nhẹ, "
    "ánh sáng studio, camera lia rất chậm."
)

K_REGEN_REQ = "_vid_regen_request"   # yêu cầu tạo lại, KHÔNG phải key widget
K_PROMPT = "vid_prompt"              # key widget của ô prompt chung
K_PROMPT_PENDING = "_vid_prompt_pending"   # khoá tạm, KHÔNG phải key widget
DURATION_HELP = ("Omni 1.2 Flash: kéo 3–15 giây. "
                 "Veo 3.1 - Lite do Flow tự đặt thời lượng.")


def _duration_slider(where, model: str, key: str, current: str | None = None) -> str:
    """Thanh kéo thời lượng; các mức đổi theo model. Key gắn tên model để đổi model
    không vướng giá trị cũ nằm ngoài khoảng mới."""
    opts = state.durations_for(model)
    value = current if current in opts else state.default_duration(model)
    return where.select_slider(
        "Thời lượng", opts, value=value if value in opts else opts[0],
        key=f"{key}_{model}", disabled=not state.has_duration(model), help=DURATION_HELP,
    )
QUALITY_HELP = ("720p là bản gốc, tải nhanh nhất. 1080p do Flow phóng to lúc tải nên "
                "chậm hơn; nếu Flow không phóng to được, app giữ bản 720p và báo lại.")


def render(user: str) -> None:
    # Trước mọi widget, đừng chuyển xuống dưới: đây là chỗ đổ prompt đã lưu vào ô.
    prompts.apply_pending(prompts.KIND_VIDEO, K_PROMPT, K_PROMPT_PENDING,
                          DEFAULT_PROMPT)
    step = common.Steps()
    st.subheader("Tạo video từ ảnh")
    st.caption("Mỗi ảnh nguồn là khung hình **Bắt đầu** của một video. Kết quả dùng cho Tab 3.")

    # ---------------- ① Ảnh nguồn ----------------
    step.head(f"Ảnh nguồn (tối đa {state.MAX_BATCH})")
    sources = []  # (label, bytes)

    with st.container(border=True):
        tab1_imgs = state.images()
        if tab1_imgs:
            st.write("**Từ Tab 1** — tick ảnh muốn dùng:")
            for img_path in gallery.picker_grid(tab1_imgs, "vsrc_tab1"):
                sources.append((Path(img_path).name, Path(img_path).read_bytes()))
        else:
            st.caption("Chưa có ảnh từ Tab 1 — tải lên trực tiếp bên dưới.")

        up_imgs = st.file_uploader(
            "Hoặc tải ảnh khung hình đầu lên", type=["png", "jpg", "jpeg"],
            accept_multiple_files=True, key="vsrc_upload",
        )
        for u in up_imgs or []:
            sources.append((u.name, u.getvalue()))

        if len(sources) > state.MAX_BATCH:
            st.warning(f"Chỉ dùng {state.MAX_BATCH} ảnh nguồn đầu tiên "
                       f"(tối đa {state.MAX_BATCH}).", icon=":material/warning:")
            sources = sources[:state.MAX_BATCH]
        if sources:
            st.caption(f"Đã chọn **{len(sources)}** ảnh nguồn → sẽ tạo "
                       f"{len(sources)} video.")
            gallery.preview_row(sources, cols=4)

    # ---------------- ② Prompt ----------------
    step.head("Prompt chuyển động")
    with st.container(border=True):
        prompts.picker(prompts.KIND_VIDEO, K_PROMPT, K_PROMPT_PENDING)
        # KHÔNG truyền `value=`: widget đã có `key` thì Streamlit bỏ qua nó, giá
        # trị đầu do `prompts.apply_pending()` đặt ở đầu render().
        shared_prompt = st.text_area(
            "Prompt chung cho mọi video", height=90, key=K_PROMPT,
            help="Bình thường cứ mô tả chuyển động bằng lời, KHÔNG cần từ khoá gì. "
                 "Nếu muốn nói rõ chuyển động đi từ đâu tới đâu thì có thể dùng "
                 "`@batdau` và `@ketthuc` để trỏ khung hình đầu/cuối — nhưng chỉ "
                 "nên dùng khi đã tải CẢ khung đầu lẫn khung cuối.",
        )
        common.multiline_hint(shared_prompt)
        prompts.saver(prompts.KIND_VIDEO, K_PROMPT)
        per_prompts = {}
        if sources:
            with st.expander("Prompt riêng từng ảnh (để trống = dùng prompt chung)",
                             icon=":material/edit_note:"):
                for i, (name, _) in enumerate(sources):
                    per_prompts[i] = st.text_area(f"Ảnh {i + 1} — {name}",
                                                  value="", key=f"vp_{i}")

    # ---------------- ③ Cài đặt ----------------
    step.head("Cài đặt")
    with st.expander("Cài đặt nâng cao", expanded=False, icon=":material/tune:"):
        c1, c2, c3, c4 = st.columns(4)
        video_model = c1.selectbox("Model", state.VIDEO_MODELS,
                                   format_func=state.model_label)
        can_pick_len = state.has_duration(video_model)
        video_duration = _duration_slider(c2, video_model, "vid_duration")
        video_aspect = c3.selectbox("Tỉ lệ", state.VIDEO_ASPECTS)
        video_quality = c4.selectbox("Chất lượng tải", state.VIDEO_QUALITIES,
                                     help=QUALITY_HELP)
        remove_wm_vid = st.checkbox(
            "Xoá watermark video", value=True,
            help="Xoá dấu hình ngôi sao trên mọi khung hình, GIỮ nguyên âm thanh. "
                 "Chỉ lưu bản đã xoá watermark, không giữ bản gốc.",
        )
        end_up = st.file_uploader(
            "Khung hình KẾT THÚC (tuỳ chọn — dùng chung cho tất cả video)",
            type=["png", "jpg", "jpeg"], key="vend_upload",
        )
        if end_up is not None:
            st.image(end_up, caption=f"Khung cuối: {end_up.name}", width=180)

    # Prompt trỏ khung cuối mà chưa tải khung cuối lên -> token sẽ bị bỏ đi.
    # Báo trước ở đây, đừng để người dùng xem video xong mới ngờ ngợ.
    all_prompts = [shared_prompt] + [p for p in per_prompts.values() if p.strip()]
    if end_up is None and any("@ketthuc" in p for p in all_prompts):
        st.warning(
            "Prompt có nhắc `@ketthuc` nhưng chưa tải khung hình KẾT THÚC "
            "(ở Cài đặt nâng cao) — từ khoá này sẽ được bỏ qua.",
            icon=":material/warning:",
        )

    # ---------------- ④ Chạy ----------------
    blocker = common.login_gate(user) or jobs.blocker()
    if not blocker and not sources:
        blocker = "Chưa chọn ảnh nguồn nào."

    step.head("Chạy")
    lanes = common.lanes_picker("vid_lanes", len(sources or []))
    if st.button("Tạo video bằng Flow", type="primary", icon=":material/movie:",
                 disabled=bool(blocker), help=blocker or None):
        _run(user, sources, per_prompts, shared_prompt, video_model,
             video_duration if can_pick_len else "6s", video_aspect, remove_wm_vid, end_up,
             video_quality, lanes)
        st.rerun()
    if blocker:
        common.locked(blocker)

    # Yêu cầu tạo lại đặt từ hộp thoại ở lượt chạy trước.
    req = st.session_state.pop(K_REGEN_REQ, None)
    if req:
        _do_regen(user, [req])
        st.rerun()

    # Khối tiến trình + nút Dừng của lô đang chạy (tự làm mới 1.5s/lần).
    job = jobs.active()
    if job is not None and job.kind == "video":
        jobs.drain(job)
        jobs.render_panel(job)
    jobs.show_pending_errors("video", user)

    _render_results(user)


def _run(user, sources, per_prompts, shared_prompt, model, duration, aspect,
         remove_wm, end_up, quality, lanes=1):
    # Nhớ prompt của lượt THỰC SỰ chạy để mở lại app có sẵn (không nhớ theo từng
    # ký tự gõ dở, nếu không mở lại sẽ ra một câu cụt).
    prompts.set_last(prompts.KIND_VIDEO, shared_prompt)
    # Khung hình kết thúc ghi một lần, dùng chung mọi video.
    end_path = common.save_upload(end_up.getvalue(), "vef_", ".png") if end_up else None
    eng = state.get_engine(user)

    def worker(idx_item, eng):
        # `eng` = engine của LUỒNG đang chạy mục này — `last_video_quality` phải
        # đọc từ đúng engine đó, không phải engine chính.
        idx, (name, data) = idx_item
        start_path = common.save_upload(data, "vsf_", ".png", unique=True)
        prompt_i = (per_prompts.get(idx) or "").strip() or shared_prompt
        out = eng.generate_video(
            start_path, prompt_i, model=model, duration=duration, aspect=aspect,
            end_frame=end_path, remove_wm=remove_wm, quality=quality,
        )
        recipe = {
            "prompt": prompt_i, "start": start_path, "end": end_path,
            "model": model, "duration": duration, "aspect": aspect,
            "remove_wm": remove_wm, "source_name": name, "quality": quality,
            "got_quality": eng.last_video_quality,
        }
        return (out, recipe)

    def on_result(_name, out):
        """Chạy trên luồng chính mỗi khi MỘT video xong — video xong trước xem
        được ngay trong khi các video sau vẫn đang chạy."""
        path, recipe = out
        st.session_state[state.K_VIDEOS] = state.videos() + [path]
        state.video_recipes()[path] = recipe
        return [path]

    job = jobs.Job("Đang tạo video", "video", len(sources), eng, on_result)
    jobs.set_active(job)
    jobs.start(job, list(enumerate(sources)), [n for n, _ in sources], worker,
               lanes=lanes)


# --------------------------------------------------------------- Tạo lại
def _regen_blocker(user: str, path: str) -> str:
    """Lý do KHÔNG tạo lại được video này; chuỗi rỗng nghĩa là làm được."""
    gate = common.login_gate(user) or jobs.blocker()
    if gate:
        return gate
    recipe = state.video_recipes().get(path)
    if not recipe:
        return "Video nạp từ thư viện — không rõ khung hình gốc để tạo lại."
    missing = [recipe["start"]] + ([recipe["end"]] if recipe.get("end") else [])
    if not all(Path(p).exists() for p in missing):
        return "Khung hình gốc đã bị dọn khỏi thư viện tạm."
    return ""


@st.dialog("Tạo lại video", width="large")
def _regen_dialog(path: str, recipe: dict) -> None:
    """CHỈ thu thập tham số rồi hẹn chạy ở lượt sau — không gọi Flow trong dialog
    (dialog kế thừa hành vi `st.fragment`, tác vụ vài phút sẽ vướng rerun theo
    phạm vi fragment)."""
    c_vid, c_form = st.columns([1, 2])
    with c_vid:
        st.video(path, width="stretch")
        st.caption(f"Từ khung hình: {recipe.get('source_name', '?')}")
    with c_form:
        prompt = st.text_area("Prompt chuyển động", value=recipe["prompt"],
                              height=140, key="vregen_prompt")
        c1, c2, c3, c4 = st.columns(4)
        model = c1.selectbox(
            "Model", state.VIDEO_MODELS, key="vregen_model",
            format_func=state.model_label,
            index=state.VIDEO_MODELS.index(recipe["model"])
            if recipe["model"] in state.VIDEO_MODELS else 0,
        )
        duration = _duration_slider(c2, model, "vregen_duration", recipe["duration"])
        aspect = c3.selectbox(
            "Tỉ lệ", state.VIDEO_ASPECTS, key="vregen_aspect",
            index=state.VIDEO_ASPECTS.index(recipe["aspect"])
            if recipe["aspect"] in state.VIDEO_ASPECTS else 0,
        )
        quality = c4.selectbox(
            "Chất lượng tải", state.VIDEO_QUALITIES, key="vregen_quality",
            index=state.VIDEO_QUALITIES.index(recipe.get("quality", "720p")),
            help=QUALITY_HELP,
        )
        remove_wm = st.checkbox("Xoá watermark video", value=recipe["remove_wm"],
                                key="vregen_wm")

    st.caption("Khung hình Bắt đầu/Kết thúc giữ nguyên như lần tạo trước. "
               "Video mới sẽ thay video này tại chỗ; bản cũ vẫn còn trong thư viện.")
    if st.button("Tạo lại video này", type="primary", icon=":material/refresh:"):
        st.session_state[K_REGEN_REQ] = {
            "path": path,
            "recipe": {**recipe, "prompt": prompt, "model": model,
                       "duration": duration if state.has_duration(model) else recipe["duration"],
                       "aspect": aspect, "remove_wm": remove_wm,
                       "quality": quality},
        }
        st.rerun()


def _do_regen(user: str, reqs: list) -> None:
    """Tạo lại một hoặc nhiều video — đi CHUNG đường job nền với lô tạo video, nên
    cũng có nút Dừng, video xong trước thay trước, và một video lỗi không bỏ cả lô."""
    eng = state.get_engine(user)

    def worker(req, eng):
        recipe = req["recipe"]
        # PHẢI copy sang tên MỚI: `_set_frame` trong flow_engine tìm dòng ảnh vừa
        # tải trong picker BẰNG TÊN FILE, trùng tên là có nguy cơ bấm nhầm ảnh cũ.
        s_new = common.save_upload(Path(recipe["start"]).read_bytes(),
                                   "vsf_", ".png", unique=True)
        e_new = None
        if recipe.get("end"):
            e_new = common.save_upload(Path(recipe["end"]).read_bytes(),
                                       "vef_", ".png", unique=True)
        path = eng.generate_video(
            s_new, recipe["prompt"], model=recipe["model"],
            duration=recipe["duration"], aspect=recipe["aspect"],
            end_frame=e_new, remove_wm=recipe["remove_wm"],
            quality=recipe.get("quality", "720p"),
        )
        return req, path, eng.last_video_quality

    def on_result(_name, out):
        req, new_path, got_quality = out
        old_path, recipe = req["path"], req["recipe"]
        vids = state.videos()
        if old_path in vids:
            vids[vids.index(old_path)] = new_path   # thay tại chỗ, giữ thứ tự
        else:
            vids.append(new_path)
        st.session_state[state.K_VIDEOS] = vids

        recs = state.video_recipes()
        recs.pop(old_path, None)
        recs[new_path] = {**recipe, "got_quality": got_quality}

        # Video cũ có thể đang nằm trong danh sách nối của Tab 3 — thay luôn ở đó
        # và chuyển mốc cắt sang path mới, nếu không mốc cắt sẽ thành mồ côi.
        clips = state.clips()
        if old_path in clips:
            clips[clips.index(old_path)] = new_path
        trims = state.trims()
        if old_path in trims:
            trims[new_path] = trims.pop(old_path)

        return [new_path]

    job = jobs.Job("Đang tạo lại video", "video", len(reqs), eng, on_result)
    jobs.set_active(job)
    jobs.start(job, reqs, [Path(r["path"]).name for r in reqs], worker,
               lanes=st.session_state.get("vid_lanes", state.PARALLEL_DEFAULT))


def _render_results(user: str) -> None:
    vids = state.videos()
    if not vids:
        st.space("medium")
        gallery.empty_state(
            "movie", "Chưa có video nào",
            "Chọn ảnh nguồn ở bước ① rồi bấm Tạo video, hoặc mở lại kết quả cũ bên dưới.")
        _library_picker()
        return

    st.space("medium")
    st.markdown(f"#### Video đã tạo ({len(vids)})")

    # Báo ở đây chứ không chỉ ghi log: chọn 1080p mà nhận 720p trong im lặng thì
    # người dùng chỉ phát hiện khi đã đăng bài.
    recipes = state.video_recipes()
    low = sum(1 for v in vids if recipes.get(v, {}).get("quality") == "1080p"
              and recipes[v].get("got_quality") != "1080p")
    if low:
        st.warning(f"{low} video chưa tải được bản 1080p nên đang là bản 720p. "
                   "Bấm Tạo lại nếu vẫn cần 1080p (tốn thêm một lượt tạo).",
                   icon=":material/warning:")

    def _remove(path):
        st.session_state[state.K_VIDEOS] = [p for p in vids if p != path]
        st.rerun()

    def _regen(path, check_only):
        why = _regen_blocker(user, path)
        if check_only:
            return why
        if not why:
            _regen_dialog(path, state.video_recipes()[path])
        return why

    def _regen_many(paths):
        """Chạy ngay theo công thức cũ của từng video, không qua hộp thoại — muốn
        đổi prompt riêng thì dùng nút Tạo lại trên video đó."""
        recs = state.video_recipes()
        _do_regen(user, [{"path": p, "recipe": recs[p]} for p in paths])
        st.rerun()

    gallery.video_grid(vids, "vid", on_remove=_remove, on_regen=_regen,
                       on_batch=_regen_many)
    st.caption("Sang **Tab 3** để sắp thứ tự, lồng tiếng và xuất video hoàn chỉnh.")
    _library_picker()


def _library_picker() -> None:
    lib = [p for p in state.library_videos() if p not in state.videos()]
    if not lib:
        return
    with st.expander(f"Mở từ thư viện ({len(lib)} video đã lưu)",
                     icon=":material/folder_open:"):
        picked = st.multiselect(
            "Chọn video để đưa vào danh sách làm việc",
            lib, format_func=lambda p: Path(p).name, key="lib_vid_pick",
        )
        if st.button("Thêm vào danh sách", disabled=not picked, key="lib_vid_add"):
            st.session_state[state.K_VIDEOS] = state.videos() + picked
            st.rerun()
