"""Chạy một lô tạo ảnh/video ở LUỒNG NỀN, có nút Dừng và kết quả hiện dần.

Vì sao cần: trước đây `common.run_batch()` chạy vòng lặp ngay trên luồng script
của Streamlit. Mỗi mục mất 1–10 phút và `_submit()` của engine chặn không timeout,
nên suốt lượt chạy KHÔNG widget nào được xử lý — không thể có nút Dừng, và
`session_state` chỉ được cập nhật sau khi cả lô xong nên kết quả hiện một cục ở
cuối. Hai yêu cầu "dừng giữa chừng" và "cái nào xong trước hiện trước" vì vậy là
CÙNG MỘT thay đổi kiến trúc, không tách được.

Cách làm:
- `Job` là đối tượng THUẦN (không đụng Streamlit) mà cả hai luồng cùng thấy.
- Luồng nền chạy vòng lặp và chỉ MUTATE `Job`. Nó **tuyệt đối không gọi `st.*`**:
  luồng do ta tự tạo không có ScriptRunContext, gọi `st.write` ở đó là ghi vào hư
  không (và Streamlit in cảnh báo). Đây chính là lý do không tái sử dụng được
  `run_batch` — `st.status`/`st.write` nằm ngay trong vòng lặp của nó.
- Luồng chính (fragment `render_panel`) đọc `Job`, vẽ tiến trình, và **rót kết quả
  vào `session_state`** khi từng mục xong.

`common.run_batch()` vẫn giữ nguyên cho Tab 4 (đăng Facebook) — tab đó không nằm
trong phạm vi thay đổi này.
"""

import queue
import threading
import time

import streamlit as st

from . import common, gallery

K_JOB = "_active_job"       # Job đang chạy của phiên (mỗi lúc chỉ một)
K_ERRORS = "_job_errors"    # dict[kind] -> list lỗi chờ hiện ở tab tương ứng

# Nhịp tự làm mới panel tiến trình. 1.5s đủ mượt mà không làm Streamlit quay như
# chong chóng; độ trễ của nút Dừng cũng chính là con số này cộng với nhịp poll
# 2 giây bên trong engine.
REFRESH_S = 1.5

# Khoảng lệch giờ khởi động giữa hai luồng song song (giây).
LANE_STAGGER_S = 8


class Job:
    """Trạng thái một lượt chạy lô, chia sẻ giữa luồng nền và Streamlit.

    Quy ước phân chia trách nhiệm — phá là hỏng:
      - `log` / `done` / `errors` / `finished`: luồng NỀN ghi, luồng chính đọc
        (qua `snapshot()`, có khoá).
      - `consumed` / `preview`: CHỈ luồng chính đụng vào.
    """

    def __init__(self, label: str, kind: str, total: int, engine, on_result):
        self.label = label
        self.kind = kind                # "image" | "video" — quyết định cách xem trước
        self.total = max(1, total)
        self.engine = engine
        # Gọi trên LUỒNG CHÍNH mỗi khi có một mục xong: on_result(name, out).
        # Trả về list path để hiện trong dải xem trước.
        self.on_result = on_result

        self._lock = threading.Lock()
        self.log = []                   # list[(icon, text)]
        self.done = []                  # list[(name, out)] theo THỨ TỰ HOÀN THÀNH
        self.errors = []                # list[(name, Exception)]
        self.finished = False
        self.cancelling = False
        self.lanes = 1                  # số luồng song song — `start()` đặt

        self.consumed = 0               # số mục đã rót vào session_state
        self.preview = []               # path đã xong, để hiện ngay

    # ------------------------------------------------ luồng nền ghi
    def _note(self, icon: str, text: str) -> None:
        with self._lock:
            self.log.append((icon, text))

    # ------------------------------------------------ luồng chính đọc
    def snapshot(self) -> dict:
        """Ảnh chụp nhất quán của trạng thái — đọc nhiều field mà không khoá thì
        có lúc thấy `finished=True` nhưng thiếu mục vừa xong."""
        with self._lock:
            return {
                "log": list(self.log),
                "done": list(self.done),
                "errors": list(self.errors),
                "finished": self.finished,
            }

    def request_cancel(self) -> None:
        """Dừng NGAY: cắt cả mục đang chạy lẫn các mục còn lại trong hàng đợi.
        Luồng phụ dùng chung cờ huỷ của engine chính nên dừng cùng lúc."""
        self.cancelling = True
        self.engine.request_cancel()
        self._note("stop_circle", "Đang dừng theo yêu cầu…")


# --------------------------------------------------------------- luồng nền
def start(job: Job, items: list, names: list, worker, lanes: int = 1) -> None:
    """Chạy `worker(item, eng)` trên `lanes` luồng song song, ghi kết quả vào `job`.

    Luồng 1 dùng engine chính; luồng 2..N là LUỒNG PHỤ (`engine.spawn_lane()`):
    cửa sổ Chrome riêng nối vào cùng Chrome/phiên đăng nhập, luồng Playwright
    riêng, dùng CHUNG cờ huỷ. Các luồng rút mục từ một hàng đợi chung, nên luồng
    nào xong trước lấy mục kế tiếp trước.

    Giữ đúng hành vi của `run_batch`: một mục lỗi thì GHI NHẬN rồi chạy tiếp mục
    sau — mỗi mục tốn vài phút credit Flow, hỏng một cái không đáng bỏ cả loạt.
    """
    # Xoá cờ huỷ MỘT LẦN cho cả lô. Đừng chuyển vào trong vòng lặp: cờ do người
    # dùng đặt vào đúng lúc giữa hai mục sẽ bị xoá mất và lô vẫn chạy tiếp.
    job.engine.clear_cancel()
    total = len(items)
    lanes = max(1, min(int(lanes or 1), total))
    job.lanes = lanes
    work: "queue.Queue[tuple]" = queue.Queue()
    for i, (item, name) in enumerate(zip(items, names), start=1):
        work.put((i, item, name))

    def _lane(no: int, eng) -> None:
        tag = f" (luồng {no})" if lanes > 1 else ""
        while not job.cancelling and not eng.cancel_requested():
            try:
                i, item, name = work.get_nowait()
            except queue.Empty:
                return
            job._note("hourglass",
                      f"**{i}/{total}** — {name} …{tag} (có thể mất vài phút)")
            try:
                out = worker(item, eng)
            except Exception as e:  # noqa: BLE001 - giữ nguyên văn để dễ chẩn đoán
                if eng.cancel_requested():
                    job._note("stop_circle", f"**{i}/{total}** — đã dừng")
                    return
                with job._lock:
                    job.errors.append((name, e))
                job._note("error", f"**{i}/{total}** — {e}")
                # Cửa sổ của luồng PHỤ bị đóng (Chrome chính vẫn sống) → luồng này
                # nghỉ, mục còn lại để các luồng khác làm. Không thì nó rút hết
                # hàng đợi và đánh lỗi từng mục trong vài giây.
                if eng is not job.engine and not eng.alive():
                    return
                continue
            with job._lock:
                job.done.append((name, out))
            job._note("check_circle", f"**{i}/{total}** — xong{tag}")

    def _lane_thread(no: int) -> None:
        eng = job.engine
        try:
            if no > 1:
                # Lệch giờ khởi động: không bấm "Dự án mới" + nạp ảnh cùng một
                # tích tắc ở mọi cửa sổ (đỡ dồn tải lên Flow, đỡ giống bot).
                for _ in range(int(LANE_STAGGER_S * (no - 1) * 10)):
                    if job.cancelling or job.engine.cancel_requested():
                        return
                    time.sleep(0.1)
                if work.empty():
                    return
                try:
                    eng = job.engine.spawn_lane()
                except Exception as e:  # noqa: BLE001
                    # Không mở được luồng phụ thì thôi — các luồng khác vẫn làm
                    # hết hàng đợi, chỉ chậm hơn. Không tính là lỗi của mục nào.
                    job._note("warning", f"Không mở được luồng {no}: {e}")
                    return
            _lane(no, eng)
        except Exception as e:  # noqa: BLE001 - lỗi ngoài dự kiến của chính vòng lặp
            job._note("error", f"Luồng {no} dừng bất thường: {e}")
        finally:
            if eng is not job.engine:
                # Chỉ đóng CỬA SỔ của luồng phụ (xem ThreadedBrowser._run_loop);
                # đẩy sang luồng nền vì `close()` có thể chờ tới 30 giây.
                threading.Thread(target=eng.close, daemon=True).start()

    def _loop():
        try:
            threads = [threading.Thread(target=_lane_thread, args=(n,),
                                        name=f"job-{job.kind}-{n}", daemon=True)
                       for n in range(1, lanes + 1)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            # PHẢI ở `finally` và CHỈ sau khi MỌI luồng xong: panel tiến trình chỉ
            # tự tắt khi thấy `finished`. Một lỗi ngoài dự kiến mà không đặt cờ là
            # giao diện quay mãi với nút Dừng vô tác dụng, không thoát được ngoài F5.
            with job._lock:
                job.finished = True

    threading.Thread(target=_loop, name=f"job-{job.kind}", daemon=True).start()


# --------------------------------------------------------------- luồng chính
def active() -> "Job | None":
    return st.session_state.get(K_JOB)


def set_active(job: Job) -> None:
    st.session_state[K_JOB] = job


def clear() -> None:
    st.session_state.pop(K_JOB, None)


def blocker() -> str:
    """Lý do KHÔNG được bấm nút chạy lúc này (rỗng = chạy được).

    Chỉ một lô mỗi lúc: hai lô cùng chạy sẽ giành nhau cửa sổ chính của engine.
    Muốn nhanh thì tăng số LUỒNG trong một lô (`start(lanes=…)`), mỗi luồng có
    cửa sổ riêng.
    """
    job = active()
    if job is not None and not job.finished:
        return "Đang có lượt chạy — bấm Dừng nếu muốn huỷ."
    return ""


def drain(job: Job) -> None:
    """Rót các mục vừa xong vào `session_state` (gọi trên LUỒNG CHÍNH).

    Idempotent nhờ `job.consumed`, nên gọi được từ cả `render()` của tab lẫn
    fragment tiến trình mà không rót hai lần.
    """
    snap = job.snapshot()
    for name, out in snap["done"][job.consumed:]:
        paths = job.on_result(name, out) or []
        job.preview.extend(paths)
    job.consumed = len(snap["done"])


@st.fragment(run_every=REFRESH_S)
def render_panel(job: Job) -> None:
    """Khối tiến trình tự làm mới: nhật ký + nút Dừng + kết quả đã xong.

    Dải xem trước dùng widget TRẦN (không nút Xem/Tạo lại/Xoá) vì `st.dialog`
    không được đặt trong fragment. Lưới đầy đủ hiện ngay sau khi lô xong, lúc
    fragment gọi `st.rerun(scope="app")`.
    """
    drain(job)
    snap = job.snapshot()
    n_done = len(snap["done"]) + len(snap["errors"])

    with st.container(border=True):
        head, act = st.columns([4, 1], vertical_alignment="center")
        with head:
            if snap["finished"]:
                st.markdown(f"**{job.label} — đang thu kết quả…**")
            elif job.cancelling:
                st.markdown(f"**{job.label} — đang dừng…**")
            else:
                par = f" — song song {job.lanes} luồng" if job.lanes > 1 else ""
                st.markdown(f"**{job.label} ({n_done}/{job.total}){par}**")
        with act:
            if st.button("Dừng", icon=":material/stop_circle:", width="stretch",
                         disabled=job.cancelling or snap["finished"],
                         key="job_stop",
                         help="Dừng ngay: bỏ cả mục đang tạo lẫn các mục còn lại. "
                              "Những mục đã xong vẫn được giữ."):
                job.request_cancel()
                st.rerun(scope="fragment")

        st.progress(min(1.0, n_done / job.total))
        for icon, text in snap["log"]:
            st.markdown(f":material/{icon}: {text}")

        if job.preview:
            st.caption(f"Đã xong {len(job.preview)} — xem trước ngay, "
                       "phần còn lại vẫn đang chạy:")
            gallery.live_row(job.kind, job.preview)

    if snap["finished"]:
        # Dọn job rồi chạy lại CẢ TRANG một lần: lượt sau fragment không được vẽ
        # nữa nên vòng tự làm mới tự tắt, và lưới kết quả đầy đủ (kèm nút Xem /
        # Tạo lại / Xoá) thay chỗ dải xem trước.
        # Xếp lỗi theo LOẠI job: cả hai tab đều được vẽ trong một lượt chạy, để
        # chung một danh sách thì tab nào render trước sẽ nuốt mất lỗi của tab kia.
        pending = st.session_state.setdefault(K_ERRORS, {}).setdefault(job.kind, [])
        pending.extend(e for _, e in snap["errors"])
        clear()
        st.rerun(scope="app")


def show_pending_errors(kind: str, user: str = "") -> None:
    """Hiện lỗi của lô vừa chạy thuộc loại này, sau khi panel đã biến mất.

    GỘP các lỗi giống hệt nhau: lô 4 ảnh mà mất phiên đăng nhập thì cả 4 cùng
    một câu, in ra 4 lần chỉ tổ đẩy màn hình dài ngoẵng mà không thêm thông tin.
    """
    errors = st.session_state.get(K_ERRORS, {}).pop(kind, [])
    seen = []      # [(lỗi đại diện, số lần)] — giữ THỨ TỰ xuất hiện
    for e in errors:
        key = (type(e).__name__, str(e))
        for i, (e0, n) in enumerate(seen):
            if (type(e0).__name__, str(e0)) == key:
                seen[i] = (e0, n + 1)
                break
        else:
            seen.append((e, 1))
    for e, n in seen:
        common.show_flow_error(e, user=user, count=n)
