"""Kho prompt hay dùng — lưu xuống đĩa để mở lại app không phải gõ lại.

Mọi trạng thái khác của app chỉ sống trong `st.session_state` (F5 là mất). Riêng
prompt thì người dùng gõ đi gõ lại cùng một nội dung mỗi phiên, nên nó được ghi
xuống `saved_prompts.json` cạnh `app.py`.

**Vì sao không để trong `outputs/`:** thư mục đó là thành phẩm, người dùng được
phép dọn tay bất cứ lúc nào — prompt đã lưu sẽ đi theo.

Hai kho TÁCH RIÊNG theo `kind`: prompt ghép ảnh (Tab 1) và prompt chuyển động
(Tab 2) không dùng lẫn nhau được, trộn chung chỉ tổ chọn nhầm.

Cấu trúc file:
    {"image": {"items": [{"name": ..., "text": ...}], "last": ...},
     "video": {"items": [...], "last": ...}}

Mọi thao tác đọc/ghi đều BỌC LỖI MỀM (cùng triết lý `watermark.py`): thư mục chỉ
đọc, đĩa đầy hay file hỏng thì app vẫn chạy bình thường, chỉ mất tính năng nhớ
prompt. Đừng để một tiện ích phụ làm chết cả lượt tạo ảnh.
"""

import json
import os
from pathlib import Path

import streamlit as st

from . import state

STORE_PATH = state.ROOT / "saved_prompts.json"

KIND_IMAGE = "image"
KIND_VIDEO = "video"

NAME_MAX = 60            # độ dài tối đa của tên gợi ý
LIST_PREVIEW = 70        # số ký tự prompt hiện kèm tên trong danh sách


# ------------------------------------------------------------------ lưu trữ
def _empty() -> dict:
    return {KIND_IMAGE: {"items": [], "last": ""},
            KIND_VIDEO: {"items": [], "last": ""}}


def _stamp() -> tuple:
    """Khoá cache: đổi khi file bị ghi đè. Cùng khuôn `common._stamp()`."""
    try:
        stt = STORE_PATH.stat()
        return (str(STORE_PATH), stt.st_mtime_ns, stt.st_size)
    except OSError:
        return (str(STORE_PATH), 0, 0)


@st.cache_data(show_spinner=False, max_entries=4)
def _load_cached(stamp: tuple) -> dict:
    """Đọc file theo dấu vân tay. Streamlit rerun ở MỌI tương tác nên không cache
    là đọc đĩa liên tục."""
    try:
        raw = json.loads(Path(stamp[0]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()
    data = _empty()
    if not isinstance(raw, dict):
        return data
    for kind in (KIND_IMAGE, KIND_VIDEO):
        part = raw.get(kind)
        if not isinstance(part, dict):
            continue
        items = [
            {"name": str(it["name"]), "text": str(it["text"])}
            for it in part.get("items", [])
            if isinstance(it, dict) and it.get("name") and it.get("text")
        ]
        data[kind] = {"items": items, "last": str(part.get("last") or "")}
    return data


def _load() -> dict:
    return _load_cached(_stamp())


def _save(data: dict) -> bool:
    """Ghi NGUYÊN TỬ: file tạm rồi `os.replace`.

    Ghi thẳng thì app bị tắt giữa chừng sẽ để lại JSON cụt, lần mở sau mất sạch
    prompt đã lưu. Trả về False nếu ghi hỏng (thư mục chỉ đọc, đĩa đầy...).
    """
    tmp = STORE_PATH.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, STORE_PATH)
        _load_cached.clear()
        return True
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def items(kind: str) -> list:
    """Danh sách prompt đã lưu của một tab: [{"name", "text"}, ...]."""
    return _load().get(kind, {}).get("items", [])


def add(kind: str, name: str, text: str) -> str:
    """Lưu một prompt. Trả về "" nếu xong, hoặc câu báo lỗi cho người dùng.

    Trùng tên thì GHI ĐÈ mục cũ chứ không đẻ hai mục cùng tên — danh sách có hai
    dòng chữ giống hệt nhau thì chọn kiểu gì cũng sai.
    """
    name, text = name.strip(), text.strip()
    if not name:
        return "Chưa đặt tên cho prompt."
    if not text:
        return "Prompt đang trống."
    data = _load()
    part = data.setdefault(kind, {"items": [], "last": ""})
    for it in part["items"]:
        if it["name"].lower() == name.lower():
            it["text"] = text
            break
    else:
        part["items"].append({"name": name, "text": text})
    return "" if _save(data) else "Không ghi được vào ổ đĩa nên chưa lưu được prompt."


def delete(kind: str, name: str) -> str:
    """Xoá một prompt đã lưu. Trả về "" nếu xong, hoặc câu báo lỗi."""
    data = _load()
    part = data.setdefault(kind, {"items": [], "last": ""})
    part["items"] = [it for it in part["items"] if it["name"] != name]
    return "" if _save(data) else "Không ghi được vào ổ đĩa nên chưa xoá được."


def last(kind: str) -> str:
    """Prompt của lượt chạy gần nhất — dùng để điền sẵn khi mở lại app."""
    return _load().get(kind, {}).get("last", "")


def set_last(kind: str, text: str) -> None:
    """Ghi nhớ prompt vừa CHẠY. Gọi lúc bấm nút chạy, không gọi lúc gõ phím:
    nhớ theo từng ký tự gõ dở thì mở lại app sẽ ra một câu cụt."""
    text = (text or "").strip()
    if not text or text == last(kind):
        return
    data = _load()
    data.setdefault(kind, {"items": [], "last": ""})["last"] = text
    _save(data)


def suggest_name(text: str) -> str:
    """Tên gợi ý = mấy chữ đầu của prompt, cắt ở ranh giới từ cho đỡ cụt."""
    flat = " ".join((text or "").split())
    if len(flat) <= NAME_MAX:
        return flat
    cut = flat[:NAME_MAX]
    return cut[:cut.rfind(" ")] if " " in cut else cut


# --------------------------------------------------------------------- UI
def _label(it: dict) -> str:
    """Nhãn trong selectbox: tên + trích đoạn, để phân biệt các prompt na ná nhau."""
    head = " ".join(it["text"].split())[:LIST_PREVIEW]
    tail = "…" if len(" ".join(it["text"].split())) > LIST_PREVIEW else ""
    return f"{it['name']} — {head}{tail}"


@st.dialog("Xoá prompt đã lưu?")
def _confirm_delete(kind: str, name: str) -> None:
    st.write(f"Xoá prompt **{name}**?")
    st.caption("Xoá rồi là mất hẳn, không lấy lại được.")
    c1, c2 = st.columns(2)
    if c1.button("Xoá prompt", type="primary", icon=":material/delete:",
                 key=f"pr_del_yes_{kind}"):
        err = delete(kind, name)
        st.toast(err or f"Đã xoá “{name}”.",
                 icon=":material/error:" if err else ":material/check:")
        st.rerun()
    if c2.button("Giữ lại", key=f"pr_del_no_{kind}"):
        st.rerun()


def picker(kind: str, widget_key: str, pending_key: str) -> None:
    """Hàng CHỌN prompt đã lưu. Đặt NGAY TRƯỚC ô prompt.

    Nút "Dùng" chỉ ghi cờ chờ rồi `st.rerun()`; việc đổ chữ vào ô prompt do
    `apply_pending()` làm ở đầu lượt sau. Streamlit cấm gán `session_state` của
    một widget SAU khi widget đó đã render trong cùng lượt chạy (xem khuôn
    `_queue_script`/`_apply_pending` ở `ui/tab_voice.py`).
    """
    saved = items(kind)
    if not saved:
        return
    c_sel, c_use, c_del = st.columns([3, 1, 1], vertical_alignment="bottom")
    labels = [_label(it) for it in saved]
    idx = c_sel.selectbox(
        "Prompt đã lưu", range(len(saved)), format_func=lambda i: labels[i],
        key=f"pr_pick_{kind}",
        help="Chọn một prompt đã lưu rồi bấm Dùng để đưa vào ô bên dưới.",
    )
    if c_use.button("Dùng", icon=":material/download:", key=f"pr_use_{kind}",
                    help="Đưa prompt này vào ô bên dưới"):
        st.session_state[pending_key] = saved[idx]["text"]
        st.rerun()
    if c_del.button("Xoá", icon=":material/delete:", key=f"pr_del_{kind}",
                    help="Xoá prompt này khỏi danh sách đã lưu"):
        _confirm_delete(kind, saved[idx]["name"])


def saver(kind: str, widget_key: str) -> None:
    """Hàng LƯU prompt đang gõ. Đặt NGAY SAU ô prompt.

    Đọc `st.session_state[widget_key]` sau khi ô prompt đã render là hợp lệ —
    chỉ GÁN mới bị cấm.
    """
    text = st.session_state.get(widget_key, "")
    key_name = f"pr_name_{kind}"
    key_src = f"pr_name_src_{kind}"     # tên gợi ý gần nhất, để biết người dùng đã tự đặt tên chưa
    _refresh_name(key_name, key_src, text)

    c_name, c_btn = st.columns([3, 1], vertical_alignment="bottom")
    name = c_name.text_input(
        "Tên để lưu prompt này", key=key_name, max_chars=NAME_MAX,
        help="Đặt tên ngắn dễ nhớ, ví dụ “Thay áo giữ bối cảnh”. "
             "Sửa prompt xong bấm Lưu là thêm một prompt MỚI, prompt cũ vẫn còn.",
    )
    # Báo TRƯỚC khi bấm, vì trùng tên là ghi đè và mất prompt cũ vĩnh viễn.
    if _name_taken(kind, name):
        c_name.caption(":material/warning: Tên này đã có — lưu sẽ ghi đè prompt cũ.")

    if c_btn.button("Lưu prompt này", icon=":material/bookmark_add:",
                    key=f"pr_save_{kind}", disabled=not (text or "").strip(),
                    help=None if (text or "").strip() else "Ô prompt đang trống"):
        err = add(kind, name, text)
        st.toast(err or f"Đã lưu “{name.strip()}”.",
                 icon=":material/error:" if err else ":material/check:")
        if not err:
            # Trả ô tên về trạng thái tự gợi ý. KHÔNG làm bước này thì lần lưu sau
            # vẫn mang tên cũ và GHI ĐÈ lên prompt vừa lưu — người dùng tưởng đã
            # có hai prompt nhưng danh sách chỉ có một (lỗi đã gặp thật).
            st.session_state.pop(key_name, None)
            st.session_state.pop(key_src, None)
            st.rerun()


def _name_taken(kind: str, name: str) -> bool:
    name = (name or "").strip().lower()
    return bool(name) and any(it["name"].lower() == name for it in items(kind))


def _refresh_name(key_name: str, key_src: str, text: str) -> None:
    """Giữ ô tên bám theo prompt đang gõ, TRỪ khi người dùng đã tự đặt tên.

    Phân biệt bằng `key_src`: nếu tên hiện tại vẫn đúng bằng gợi ý lần trước thì
    coi như chưa ai sửa tay -> cập nhật theo prompt mới. Gán ở đây hợp lệ vì ô
    tên chưa được tạo trong lượt chạy này (Streamlit chỉ cấm gán SAU khi widget
    đã render).
    """
    auto = suggest_name(text)
    if key_name not in st.session_state:
        st.session_state[key_name] = auto
        st.session_state[key_src] = auto
    elif st.session_state.get(key_src) == st.session_state[key_name] != auto:
        st.session_state[key_name] = auto
        st.session_state[key_src] = auto


def apply_pending(kind: str, widget_key: str, pending_key: str,
                  default: str) -> None:
    """Đổ giá trị vào ô prompt. PHẢI gọi trước mọi widget của tab.

    Hai việc: ① lần đầu trong phiên thì điền prompt của lượt chạy gần nhất (không
    có thì dùng prompt mẫu); ② đổ giá trị mà nút "Dùng" đã hẹn ở lượt trước.
    """
    pending = st.session_state.pop(pending_key, None)
    if pending is not None:
        st.session_state[widget_key] = pending
        st.session_state.pop(f"pr_name_{kind}", None)   # gợi lại tên theo prompt mới
        st.session_state.pop(f"pr_name_src_{kind}", None)
    elif widget_key not in st.session_state:
        st.session_state[widget_key] = last(kind) or default
