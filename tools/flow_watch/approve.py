"""Duyệt bản sửa của agent theo dõi Flow.

    python tools/flow_watch/approve.py            # xem tóm tắt + diff rồi hỏi gộp
    python tools/flow_watch/approve.py --yes      # gộp không hỏi
    python tools/flow_watch/approve.py --reject   # bỏ nhánh sửa

Gộp = `git merge --no-ff <nhánh>` vào main, xoá worktree + nhánh, đặt trạng thái
về ok. Sau khi gộp PHẢI khởi động lại app (Streamlit không nạp lại module).
"""
import argparse
import sys
import time

from watch import (ROOT, STATUS, branch_exists, drop_worktree, git,
                   load_json, write_status)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--reject", action="store_true")
    args = ap.parse_args()

    st = load_json(STATUS, {}) or {}
    br = st.get("branch")
    if not br or not branch_exists(br):
        print(f"Không có nhánh sửa nào đang chờ duyệt (trạng thái: {st.get('state')}).")
        return 0

    print(f"Nhánh: {br}\nTóm tắt: {st.get('summary_vi')}\nBáo cáo: {st.get('report')}\n")
    print(git("log", "--oneline", f"main..{br}"))
    print(git("diff", "--stat", f"main...{br}"))

    if args.reject:
        drop_worktree(br)
        write_status(state="broken", report=st.get("report"),
                     summary_vi=f"Đã bỏ bản sửa {br}. Flow vẫn có thể đang lệch với app.")
        print("Đã bỏ nhánh sửa.")
        return 0

    if not args.yes and input("\nGộp vào main? [y/N] ").strip().lower() != "y":
        print("Chưa gộp.")
        return 0
    if git("rev-parse", "--abbrev-ref", "HEAD") != "main":
        print("Repo chính không đứng ở nhánh main — tự chuyển về main rồi chạy lại.")
        return 1
    try:
        git("merge", "--no-ff", br, "-m", f"Gộp bản sửa tự động {br} (agent theo dõi Flow)")
    except RuntimeError as e:
        git("merge", "--abort", check=False)
        print(f"Gộp lỗi (đã huỷ, main không đổi): {e}")
        return 1
    drop_worktree(br)
    write_status(state="ok", report=st.get("report"),
                 summary_vi=f"Đã gộp bản sửa {br} lúc {time.strftime('%d/%m %H:%M')}.")
    print(f"\nĐã gộp {br} vào main tại {ROOT}.\n"
          "KHỞI ĐỘNG LẠI APP để dùng bản sửa (và build lại bản portable nếu phát cho nhóm).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
