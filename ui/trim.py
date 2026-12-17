"""Cắt video/âm thanh thủ công — chỉ ghi mốc thời gian, KHÔNG đụng file gốc.

Mỗi video giữ lại một hoặc nhiều khoảng `(start, end)`; nhiều khoảng nghĩa là bỏ
được cả khúc giữa. Việc cắt thật chỉ xảy ra lúc xuất, trong
`video_export.merge_with_voice(trims=...)`.

Xem trước dùng `st.video(start_time=, end_time=)` nên không phải encode lại.
"""

import uuid
from pathlib import Path

import streamlit as st

from . import common, state

STEP = 0.1        # bước thanh trượt (giây)
PREVIEW_W = 320   # px, video xem trước trong hộp thoại


def fmt(sec: float) -> str:
    return f"{float(sec):.1f}s"


def segments(path: str) -> list:
    """Các khoảng giữ lại của video này; mặc định là toàn bộ."""
    segs = state.trims().get(path)
    if segs:
        return [(float(s), float(e)) for s, e in segs]
    return [(0.0, common.clip_duration(path))]


def is_trimmed(path: str) -> bool:
    return bool(state.trims().get(path))


def kept_duration(path: str) -> float:
    return sum(max(0.0, e - s) for s, e in segments(path))


def _has_overlap(segs) -> bool:
    """Có khoảng nào chồng lên nhau không (đoạn chồng sẽ lặp lại khi xuất)."""
    ordered = sorted(segs, key=lambda x: x[0])
    return any(ordered[i][1] > ordered[i + 1][0] + 1e-6
               for i in range(len(ordered) - 1))


def label(path: str) -> str:
    """Nhãn thời lượng hiện cạnh tên file ở danh sách đoạn."""
    raw = common.clip_duration(path)
    if not is_trimmed(path):
        return fmt(raw)
    return f"{fmt(kept_duration(path))} / {fmt(raw)} ✂"


# Khoá tạm giữ các khoảng đang chỉnh trong hộp thoại (không phải key widget).
_DRAFT = "_trim_draft"


@st.dialog("Cắt video", width="large")
def trim_dialog(path: str) -> None:
    """Chỉnh các khoảng giữ lại. Dialog là fragment nên kéo thanh trượt chỉ
    rerun trong modal, không chạy lại cả trang."""
    dur = common.clip_duration(path)
    if dur <= 0:
        st.error("Không đọc được thời lượng video này.", icon=":material/error:")
        return

    # Mỗi khoảng mang một ID riêng và key thanh trượt bám theo ID đó. Nếu đánh
    # key theo chỉ số thì xoá khoảng giữa chừng sẽ làm các khoảng sau tụt index
    # và ăn nhầm giá trị của khoảng trước (widget đã có key thì Streamlit bỏ qua
    # tham số `value`). Mở dialog cho video khác cũng sinh ID mới nên không dính
    # giá trị cũ.
    draft = st.session_state.get(_DRAFT)
    if not draft or draft.get("path") != path:
        draft = {"path": path,
                 "segs": [{"id": uuid.uuid4().hex[:8], "s": s, "e": e}
                          for s, e in segments(path)]}
        st.session_state[_DRAFT] = draft

    st.caption(f"{Path(path).name} — dài {fmt(dur)}")

    for i, seg in enumerate(draft["segs"]):
        c_sl, c_rm = st.columns([8, 1], vertical_alignment="center")
        s = min(max(0.0, float(seg["s"])), dur)
        e = min(max(s, float(seg["e"])), dur)
        val = c_sl.slider(
            f"Đoạn giữ {i + 1}", 0.0, float(dur), (s, e), STEP,
            key=f"trim_sl_{seg['id']}", format="%.1fs",
        )
        seg["s"], seg["e"] = float(val[0]), float(val[1])
        if c_rm.button("✕", key=f"trim_rm_{seg['id']}", width="stretch",
                       disabled=len(draft["segs"]) == 1, help="Bỏ khoảng này"):
            draft["segs"] = [x for x in draft["segs"] if x["id"] != seg["id"]]
            st.rerun(scope="fragment")
        # st.video ném lỗi khi start_time == end_time; người dùng kéo hai đầu
        # trùng nhau là dính ngay, nên chặn ở đây.
        if seg["e"] - seg["s"] < STEP:
            st.warning("Khoảng rỗng — kéo rộng ra để xem trước và lưu được.",
                       icon=":material/warning:")
        else:
            st.video(path, start_time=seg["s"], end_time=seg["e"], width=PREVIEW_W)

    new_segs = [(x["s"], x["e"]) for x in draft["segs"]]
    kept = sum(max(0.0, e - s) for s, e in new_segs)
    st.info(f"Giữ lại **{fmt(kept)}** / {fmt(dur)} "
            f"({len(new_segs)} khoảng, nối liền theo thứ tự trên)",
            icon=":material/content_cut:")

    overlap = _has_overlap(new_segs)
    if overlap:
        st.warning("Các khoảng đang chồng lên nhau — đoạn chồng sẽ xuất hiện "
                   "hai lần trong video ra.", icon=":material/warning:")

    if st.button("Thêm đoạn giữ", width="stretch", icon=":material/add:",
                 help="Tách khoảng cuối làm đôi để bỏ khúc ở giữa"):
        last = draft["segs"][-1]
        gap = max(STEP, (last["e"] - last["s"]) * 0.2)
        if dur - last["e"] >= 2 * STEP:
            # Còn chỗ trống phía sau thì đặt khoảng mới vào đó.
            s2, e2 = min(last["e"] + gap, dur - STEP), dur
        else:
            # Hết chỗ -> TÁCH khoảng cuối làm đôi, chừa một quãng ở giữa. Đây
            # chính là hình dạng "bỏ khúc giữa" mà nút này phục vụ.
            mid = (last["s"] + last["e"]) / 2
            s2, e2 = min(mid + gap / 2, last["e"]), last["e"]
            # ID MỚI cho khoảng bị thu ngắn: widget đã có key thì Streamlit bỏ
            # qua tham số `value`, thanh trượt cũ sẽ ghi đè lại giá trị cũ.
            draft["segs"][-1] = {"id": uuid.uuid4().hex[:8], "s": last["s"],
                                 "e": round(max(last["s"] + STEP, mid - gap / 2), 1)}
        if e2 - s2 >= STEP:
            draft["segs"].append({"id": uuid.uuid4().hex[:8],
                                  "s": round(s2, 1), "e": round(e2, 1)})
        st.rerun(scope="fragment")

    c_ok, c_reset, c_cancel = st.columns(3)
    if c_ok.button("Lưu", type="primary", width="stretch"):
        bad = [f"{fmt(s)}→{fmt(e)}" for s, e in new_segs if e - s < STEP]
        if bad:
            st.error(f"Khoảng quá ngắn: {', '.join(bad)}", icon=":material/error:")
        else:
            state.trims()[path] = new_segs
            st.session_state.pop(_DRAFT, None)
            st.rerun()
    if c_reset.button("Bỏ cắt", width="stretch", disabled=not is_trimmed(path),
                      help="Trả về dùng nguyên video"):
        state.trims().pop(path, None)
        st.session_state.pop(_DRAFT, None)
        st.rerun()
    if c_cancel.button("Huỷ", width="stretch"):
        st.session_state.pop(_DRAFT, None)
        st.rerun()


def audio_range(path: str, duration: float, key: str = "vo_ext") -> tuple:
    """Thanh trượt chọn khoảng dùng của file âm thanh + nghe thử ngay khoảng đó."""
    saved = st.session_state.get(state.K_EXT_AUDIO) or {}
    s0 = float(saved.get("start", 0.0)) if saved.get("path") == path else 0.0
    e0 = float(saved.get("end", duration)) if saved.get("path") == path else duration
    s0 = min(max(0.0, s0), duration)
    e0 = min(max(s0, e0), duration)

    start, end = st.slider(
        "Khoảng dùng của file âm thanh", 0.0, float(duration), (s0, e0), STEP,
        key=f"{key}_range", format="%.1fs",
    )
    st.audio(path, start_time=start, end_time=end)
    return float(start), float(end)
