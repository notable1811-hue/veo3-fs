"""Tab 1 — ghép ảnh sản phẩm vào ảnh bối cảnh bằng Google Flow."""

from pathlib import Path

import streamlit as st

from . import common, gallery, jobs, prompts, state

DEFAULT_PROMPT = (
    "Thay chiếc áo trong ảnh @boicanh bằng chiếc áo trong ảnh @sanpham. "
    "Giữ nguyên bối cảnh, ánh sáng và bố cục. Ảnh thời trang chân thực, chất lượng cao."
)

K_REGEN_REQ = "_regen_request"   # yêu cầu tạo lại, KHÔNG phải key widget
K_PROMPT = "img_prompt"          # key widget của ô prompt
K_PROMPT_PENDING = "_img_prompt_pending"   # khoá tạm, KHÔNG phải key widget
QUALITY_LABELS = ["1K (gốc)", "2K (tăng độ phân giải)"]


def render(user: str) -> None:
    # Trước mọi widget, đừng chuyển xuống dưới: đây là chỗ đổ prompt đã lưu vào ô.
    prompts.apply_pending(prompts.KIND_IMAGE, K_PROMPT, K_PROMPT_PENDING,
                          DEFAULT_PROMPT)
    step = common.Steps()
    st.subheader("Ghép sản phẩm vào bối cảnh")
    st.caption("Mỗi ảnh sản phẩm được ghép riêng với ảnh bối cảnh. Kết quả dùng cho Tab 2.")

    # ---------------- ① Ảnh đầu vào ----------------
    step.head("Ảnh đầu vào")
    with st.container(border=True):
        col_p, col_c = st.columns(2)
        with col_p:
            product_imgs = st.file_uploader(
                f"Ảnh sản phẩm thô (1–{state.MAX_BATCH} ảnh)", type=["png", "jpg", "jpeg"],
                accept_multiple_files=True,
            )
            if product_imgs and len(product_imgs) > state.MAX_BATCH:
                st.warning(f"Chỉ dùng {state.MAX_BATCH} ảnh sản phẩm đầu tiên "
                           f"(tối đa {state.MAX_BATCH}).", icon=":material/warning:")
                product_imgs = product_imgs[:state.MAX_BATCH]
            if product_imgs:
                gallery.preview_row([(p.name, p) for p in product_imgs], cols=4)
        with col_c:
            context_img = st.file_uploader("Ảnh bối cảnh (1 ảnh)",
                                           type=["png", "jpg", "jpeg"])
            if context_img is not None:
                gallery.preview_row([(context_img.name, context_img)])

    # ---------------- ② Prompt ----------------
    step.head("Prompt ghép ảnh")
    with st.container(border=True):
        prompts.picker(prompts.KIND_IMAGE, K_PROMPT, K_PROMPT_PENDING)
        # KHÔNG truyền `value=`: widget đã có `key` thì Streamlit bỏ qua nó, giá
        # trị đầu do `prompts.apply_pending()` đặt ở đầu render().
        prompt_text = st.text_area(
            "Mô tả yêu cầu ghép ảnh", height=100, key=K_PROMPT,
            help="Dùng `@sanpham` để trỏ ảnh sản phẩm, `@boicanh` để trỏ ảnh bối "
                 "cảnh. App tự đánh dấu vai trò của từng ảnh cho model — giữ hai "
                 "từ khoá này trong prompt, thiếu chúng là ảnh ghép ra sẽ sai.",
        )
        common.multiline_hint(prompt_text)
        prompts.saver(prompts.KIND_IMAGE, K_PROMPT)

    # ---------------- ③ Cài đặt ----------------
    step.head("Cài đặt")
    with st.expander("Cài đặt nâng cao", expanded=False, icon=":material/tune:"):
        c1, c2, c3 = st.columns(3)
        model = c1.selectbox(
            "Model tạo ảnh", state.IMAGE_MODELS,
            help="Nano Banana 3 = mặc định (mới nhất); 2.1 = bản trước; Lite = nhanh/nhẹ hơn.",
        )
        quality_label = c2.selectbox(
            "Chất lượng tải", QUALITY_LABELS, index=1,   # mặc định 2K
            help="2K cho ảnh nét hơn nhưng chậm hơn và file nặng hơn. "
                 "4K cần gói nâng cấp — chưa hỗ trợ.",
        )
        aspect_label = c3.selectbox(
            "Tỉ lệ khung ảnh", list(state.ASPECT_RATIOS.keys()),
            help="Chọn tỉ lệ khác 'Giữ nguyên' thì app vừa đặt tỉ lệ này cho "
                 "Flow, vừa cắt gọn ảnh bối cảnh từ giữa ra cho khớp — làm cả "
                 "hai vì ảnh ghép bám theo tỉ lệ ảnh bối cảnh.",
        )
        remove_wm = st.checkbox(
            "Xoá watermark góc ảnh", value=True,
            help="Xoá dấu hình ngôi sao ở góc dưới-phải. Chỉ lưu bản đã xoá "
                 "watermark, không giữ bản gốc.",
        )
    quality = "2K" if quality_label.startswith("2K") else "1K"

    # ---------------- ④ Chạy ----------------
    blocker = common.login_gate(user) or jobs.blocker()
    if not blocker and not product_imgs:
        blocker = "Chưa có ảnh sản phẩm."
    elif not blocker and context_img is None:
        blocker = "Chưa có ảnh bối cảnh."
    elif not blocker and not prompt_text.strip():
        blocker = "Chưa nhập prompt."

    step.head("Chạy")
    lanes = common.lanes_picker("img_lanes", len(product_imgs or []))
    if st.button("Ghép ảnh bằng Flow", type="primary",
                 icon=":material/auto_fix_high:",
                 disabled=bool(blocker), help=blocker or None):
        _run(user, product_imgs, context_img, prompt_text,
             state.ASPECT_RATIOS[aspect_label], model, quality, remove_wm, lanes)
        st.rerun()
    if blocker:
        common.locked(blocker)

    # Yêu cầu tạo lại đặt từ hộp thoại ở lượt chạy trước — xử lý ngay trước lưới
    # để khối tiến trình hiện sát chỗ ảnh sắp đổi.
    req = st.session_state.pop(K_REGEN_REQ, None)
    if req:
        _do_regen(user, [req])
        st.rerun()

    # Khối tiến trình + nút Dừng của lô đang chạy (tự làm mới 1.5s/lần).
    job = jobs.active()
    if job is not None and job.kind == "image":
        jobs.drain(job)     # rót các ảnh vừa xong vào danh sách trước khi vẽ lưới
        jobs.render_panel(job)
    jobs.show_pending_errors("image", user)

    _render_results(user)


def _run(user, product_imgs, context_img, prompt_text, ratio, model, quality, remove_wm,
         lanes=1):
    # Nhớ prompt của lượt THỰC SỰ chạy để mở lại app có sẵn (không nhớ theo từng
    # ký tự gõ dở, nếu không mở lại sẽ ra một câu cụt).
    prompts.set_last(prompts.KIND_IMAGE, prompt_text)
    # Crop ảnh bối cảnh về tỉ lệ chọn MỘT LẦN, dùng chung cho mọi ảnh sản phẩm.
    # `c_suffix` phải đi kèm: crop giữ nguyên định dạng nguồn, đặt sai đuôi là
    # khai sai MIME lúc nạp lên Flow.
    c_bytes, c_suffix = common.crop_to_ratio(context_img.getvalue(), ratio)
    # Tỉ lệ đi HAI đường: crop ở trên cho ảnh tham chiếu đúng khung, và chuỗi này
    # để engine bấm đúng tab tỉ lệ trong Flow. Chỉ crop thôi là chưa đủ — đó chính
    # là lý do trước đây chọn tỉ lệ mà ảnh ra vẫn sai.
    aspect = state.aspect_key(ratio)
    eng = state.get_engine(user)

    def worker(prod, eng):
        # `eng` = engine của LUỒNG đang chạy mục này (chính hoặc phụ).
        # Tên DUY NHẤT mỗi vòng để @-mention của Flow không chọn nhầm ảnh trong
        # thư viện dùng chung.
        p_path = common.save_upload(
            prod.getvalue(), "sp_", common.suffix_of(prod.getvalue()), unique=True)
        c_path = common.save_upload(c_bytes, "bc_", c_suffix, unique=True)
        out = eng.generate_image(
            prompt_text, p_path, c_path, aspect=aspect,
            remove_wm=remove_wm, model=model, quality=quality,
        )
        # Ảnh bối cảnh lưu ở đây ĐÃ crop theo tỉ lệ đã chọn; vẫn giữ `aspect` để
        # lượt tạo lại đặt đúng tab tỉ lệ trong Flow thay vì rơi về mặc định.
        recipe = {
            "prompt": prompt_text, "product": p_path, "context": c_path,
            "model": model, "quality": quality, "remove_wm": remove_wm,
            "aspect": aspect, "source_name": prod.name,
        }
        return [(r, recipe) for r in out]

    def on_result(_name, out):
        """Chạy trên luồng chính mỗi khi MỘT ảnh xong — nhờ vậy ảnh xong trước
        hiện ngay trong khi các ảnh sau vẫn đang chạy."""
        paths = [p for p, _ in out]
        st.session_state[state.K_IMAGES] = paths + state.images()
        state.recipes().update(dict(out))
        return paths

    job = jobs.Job("Đang ghép ảnh", "image", len(product_imgs), eng, on_result)
    jobs.set_active(job)
    jobs.start(job, list(product_imgs), [p.name for p in product_imgs], worker,
               lanes=lanes)


# --------------------------------------------------------------- Tạo lại
def _regen_blocker(user: str, path: str) -> str:
    """Lý do KHÔNG tạo lại được ảnh này; chuỗi rỗng nghĩa là làm được."""
    gate = common.login_gate(user) or jobs.blocker()
    if gate:
        return gate
    recipe = state.recipes().get(path)
    if not recipe:
        return "Ảnh nạp từ thư viện — không rõ ảnh gốc để tạo lại."
    if not (Path(recipe["product"]).exists() and Path(recipe["context"]).exists()):
        return "Ảnh đầu vào đã bị dọn khỏi thư viện tạm."
    return ""


@st.dialog("Tạo lại ảnh", width="large")
def _regen_dialog(path: str, recipe: dict) -> None:
    """CHỈ thu thập tham số rồi hẹn chạy ở lượt sau.

    Không gọi Flow bên trong dialog: `st.dialog` kế thừa hành vi `st.fragment`
    nên tác vụ vài phút ở đây sẽ vướng chuyện rerun theo phạm vi fragment. Đẩy ra
    ngoài còn dùng lại được `common.run_batch()` với st.status + progress.
    """
    c_img, c_form = st.columns([1, 2])
    with c_img:
        st.image(path, width="stretch")
        st.caption(f"Từ ảnh sản phẩm: {recipe.get('source_name', '?')}")
    with c_form:
        prompt = st.text_area("Prompt", value=recipe["prompt"], height=160,
                              key="regen_prompt")
        c1, c2 = st.columns(2)
        model = c1.selectbox(
            "Model", state.IMAGE_MODELS, key="regen_model",
            index=state.IMAGE_MODELS.index(recipe["model"])
            if recipe["model"] in state.IMAGE_MODELS else 0,
        )
        quality_label = c2.selectbox(
            "Chất lượng", QUALITY_LABELS, key="regen_quality",
            index=1 if recipe["quality"] == "2K" else 0,
        )
        remove_wm = st.checkbox("Xoá watermark góc ảnh", value=recipe["remove_wm"],
                                key="regen_wm")

    st.caption("Ảnh sản phẩm và ảnh bối cảnh giữ nguyên như lần tạo trước. "
               "Ảnh mới sẽ thay ảnh này tại chỗ; bản cũ vẫn còn trong thư viện.")
    if st.button("Tạo lại ảnh này", type="primary", icon=":material/refresh:"):
        st.session_state[K_REGEN_REQ] = {
            "path": path,
            "recipe": {**recipe, "prompt": prompt, "model": model,
                       "quality": "2K" if quality_label.startswith("2K") else "1K",
                       "remove_wm": remove_wm},
        }
        st.rerun()


def _do_regen(user: str, reqs: list) -> None:
    """Tạo lại một hoặc nhiều ảnh — đi CHUNG đường job nền với lô ghép ảnh, nên
    cũng có nút Dừng, ảnh xong trước thay trước, và một ảnh lỗi không bỏ cả lô."""
    eng = state.get_engine(user)

    def worker(req, eng):
        recipe = req["recipe"]
        # PHẢI copy sang tên MỚI: Flow lọc @-mention theo TÊN FILE trong thư viện
        # dùng chung của dự án, trùng tên là chọn nhầm ảnh.
        # Giữ ĐÚNG đuôi của file gốc — bản cũ viết cứng '.jpg' nên ảnh PNG bị đặt
        # sai đuôi, khai sai MIME lúc nạp lên Flow.
        p_new = common.save_upload(Path(recipe["product"]).read_bytes(),
                                   "sp_", Path(recipe["product"]).suffix, unique=True)
        c_new = common.save_upload(Path(recipe["context"]).read_bytes(),
                                   "bc_", Path(recipe["context"]).suffix, unique=True)
        return req, eng.generate_image(
            recipe["prompt"], p_new, c_new,
            remove_wm=recipe["remove_wm"], model=recipe["model"],
            quality=recipe["quality"], aspect=recipe.get("aspect"),
        )

    def on_result(_name, out):
        req, new_paths = out
        old_path, recipe = req["path"], req["recipe"]
        imgs = state.images()
        if old_path in imgs:
            i = imgs.index(old_path)
            imgs[i:i + 1] = new_paths      # thay tại chỗ, giữ nguyên thứ tự lưới
        else:
            imgs.extend(new_paths)
        st.session_state[state.K_IMAGES] = imgs
        recs = state.recipes()
        recs.pop(old_path, None)
        for p in new_paths:
            recs[p] = recipe
        return new_paths

    job = jobs.Job("Đang tạo lại ảnh", "image", len(reqs), eng, on_result)
    jobs.set_active(job)
    jobs.start(job, reqs, [Path(r["path"]).name for r in reqs], worker,
               lanes=st.session_state.get("img_lanes", state.PARALLEL_DEFAULT))


def _render_results(user: str) -> None:
    imgs = state.images()
    if not imgs:
        st.space("medium")
        gallery.empty_state(
            "image", "Chưa có ảnh thành phẩm",
            "Tải ảnh lên ở bước ① rồi bấm Ghép ảnh, hoặc mở lại kết quả cũ bên dưới.")
        _library_picker()
        return

    st.space("medium")
    st.markdown(f"#### Ảnh thành phẩm ({len(imgs)})")

    def _remove(path):
        st.session_state[state.K_IMAGES] = [p for p in imgs if p != path]
        st.rerun()

    def _regen(path, check_only):
        why = _regen_blocker(user, path)
        if check_only:
            return why
        if not why:
            _regen_dialog(path, state.recipes()[path])
        return why

    def _regen_many(paths):
        """Chạy ngay theo công thức cũ của từng ảnh, không qua hộp thoại — muốn
        đổi prompt riêng thì dùng nút Tạo lại trên ảnh đó."""
        recs = state.recipes()
        _do_regen(user, [{"path": p, "recipe": recs[p]} for p in paths])
        st.rerun()

    # Số cột lấy mặc định của gallery (3) — đã tính sao cho ba nút Xem / Tạo lại
    # / Xoá nằm cùng hàng mà chữ không vỡ.
    gallery.image_grid(imgs, "img", on_remove=_remove, on_regen=_regen,
                       on_batch=_regen_many)
    _library_picker()


def _library_picker() -> None:
    """Nạp lại ảnh của những lần chạy trước — danh sách làm việc không lưu qua
    lần mở app mới."""
    lib = [p for p in state.library_images() if p not in state.images()]
    if not lib:
        return
    with st.expander(f"Mở từ thư viện ({len(lib)} ảnh đã lưu)",
                     icon=":material/folder_open:"):
        picked = st.multiselect(
            "Chọn ảnh để đưa vào danh sách làm việc",
            lib, format_func=lambda p: Path(p).name, key="lib_img_pick",
        )
        if st.button("Thêm vào danh sách", disabled=not picked, key="lib_img_add"):
            st.session_state[state.K_IMAGES] = state.images() + picked
            st.rerun()
