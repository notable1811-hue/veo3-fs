"""Bước DÒ của agent theo dõi Flow — KHÔNG dùng AI, KHÔNG TỐN CREDIT.

Chạy trọn khâu CHUẨN BỊ của Tab 1 (ghép ảnh) và Tab 2 (video khung hình) bằng
đúng các hàm của engine, rồi DỪNG NGAY TRƯỚC nút Tạo. Mỗi bước ghi {ok, lỗi,
thời gian}; kèm "bản chụp" giao diện (tên miền, nhãn popover, menu model, chip)
để `watch.py` so với hôm trước.

    python tools/flow_watch/probe.py --profile User1 --out snap.json
        [--code-dir <thư mục code>]   # mặc định: repo chứa file này

`--code-dir` cho phép chạy code của một NHÁNH SỬA (git worktree) trong khi
profile Chrome vẫn lấy ở repo chính (worktree không có `profiles/`, gitignored).

AN TOÀN CREDIT: `_click_generate` bị thay bằng hàm ném lỗi, và script không gọi
`generate_image`/`generate_video` (hai hàm duy nhất bấm nút Tạo).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # repo chính (có profiles/)

DUMP_MENU = """() => [...document.querySelectorAll('[role=menuitem]')]
    .filter(e => e.getBoundingClientRect().width > 0)
    .map(e => (e.innerText||'').trim().replace(/\\s+/g,' '))"""
DUMP_RADIOS = """() => [...document.querySelectorAll('[role=radio],[role=tab]')]
    .filter(e => e.getBoundingClientRect().width > 0)
    .map(e => ({name: (e.getAttribute('aria-label') || e.innerText || '').trim()
                       .replace(/\\s+/g,' '),
                role: e.getAttribute('role'),
                on: e.getAttribute('aria-checked')==='true'
                    || e.getAttribute('aria-selected')==='true'}))"""
CHIP_TEXT = """() => {const b=[...document.querySelectorAll('button,[role=button]')].find(e=>
    /kích hoạt cài đặt|Settings trigger/i.test(e.getAttribute('aria-label')||''));
    return b ? (b.innerText||'').trim().replace(/\\s+/g,' ') : null;}"""
HTML_LANG = "() => document.documentElement.lang || ''"

IMAGE_PROMPT = ("Thay chiếc áo trong ảnh @boicanh bằng chiếc áo trong ảnh @sanpham. "
                "Giữ nguyên bối cảnh và ánh sáng.")
VIDEO_PROMPT = "Người mẫu trong ảnh @batdau xoay nhẹ người, máy quay tiến chậm."


def _sample_images(up_dir: Path) -> tuple[str, str, str]:
    """Ảnh mẫu TỔNG HỢP (không dùng ảnh khách). Tên file DUY NHẤT mỗi lượt vì Flow
    lọc @-mention theo tên trong thư viện dùng chung."""
    from PIL import Image, ImageDraw
    up_dir.mkdir(parents=True, exist_ok=True)
    uid = uuid.uuid4().hex[:6]
    out = []
    for prefix, bg, fg in (("sp", (235, 235, 240), (40, 90, 160)),
                           ("bc", (120, 150, 110), (230, 220, 200)),
                           ("fw", (200, 180, 160), (90, 60, 50))):
        im = Image.new("RGB", (720, 1280), bg)
        d = ImageDraw.Draw(im)
        d.rectangle((220, 380, 500, 900), fill=fg)          # "chiếc áo"
        d.ellipse((300, 220, 420, 340), fill=fg)
        p = up_dir / f"{prefix}_watch{uid}.jpg"
        im.save(p, "JPEG", quality=88)
        out.append(str(p))
    return tuple(out)


class Probe:
    def __init__(self, eng, S, fe):
        self.eng, self.S, self.fe = eng, S, fe
        self.steps: list[dict] = []
        self.snap: dict = {}

    def step(self, name: str, fn, critical: bool = True):
        """Chạy một bước, ghi kết quả. `critical`: hỏng thì bỏ các bước sau của
        cùng luồng (chạy tiếp vô nghĩa — vd chưa chọn được tab Video)."""
        t0 = time.time()
        rec = {"name": name, "ok": True, "secs": 0.0}
        try:
            val = fn()
            if val is not None:
                rec["value"] = val
        except Exception as e:      # noqa: BLE001 - ghi lại mọi lỗi để agent đọc
            rec["ok"] = False
            rec["error"] = f"{type(e).__name__}: {str(e)[:900]}"
            rec["trace"] = traceback.format_exc()[-1500:]
            try:
                rec["screenshot"] = self.eng._screenshot(f"watch_{name}")
            except Exception:       # noqa: BLE001
                pass
        rec["secs"] = round(time.time() - t0, 1)
        self.steps.append(rec)
        if not rec["ok"] and critical:
            raise _Abort(name)
        return rec

    # ------------------------------------------------------------ dump helpers
    def _menu_of_dropdown(self, page):
        """Mở dropdown model trong popover, đọc menu, đóng lại."""
        self.eng._ensure_popover_open(page)
        drop = self.fe._first_visible(page, self.S.MODEL_DROPDOWN, timeout_ms=6_000)
        if drop is None:
            raise RuntimeError("Không thấy nút dropdown model trong popover")
        drop.click()
        page.wait_for_timeout(1_000)
        items = page.evaluate(DUMP_MENU)
        page.keyboard.press("Escape")
        page.wait_for_timeout(600)
        return items

    # ---------------------------------------------------------------- luồng
    def run(self, page, sp, bc, fw):
        eng, S, fe = self.eng, self.S, self.fe

        def login():
            fe._safe_goto(page, S.FLOW_URL)
            page.wait_for_timeout(2_500)
            from urllib.parse import urlparse
            self.snap["url_host"] = urlparse(page.url).netloc
            self.snap["html_lang"] = page.evaluate(HTML_LANG)
            if not fe._is_flow_logged_in(page.url):
                raise fe.NeedLoginError(f"Chưa đăng nhập Flow (URL cuối: {page.url[:120]})")
            # Hết phiên thì flow.google.com hiện TRANG GIỚI THIỆU (nút "Create with
            # Google Flow") mà URL vẫn đúng tên miền — `_is_flow_logged_in` cho qua
            # (đo 17/12/2026). Phân loại ở đây để không gọi agent sửa một lỗi đăng nhập.
            if urlparse(page.url).path.rstrip("/") == "/about":
                raise fe.NeedLoginError("Flow chuyển về /about — phiên đăng nhập đã hết hạn.")
            if fe._first_visible(page, S.NEW_PROJECT_BUTTON, timeout_ms=10_000) is None:
                landing = page.get_by_text(
                    fe._label_re(("Create with Google Flow", "Tạo bằng Google Flow",
                                  "Sáng tạo với Google Flow"))).count()
                if landing:
                    raise fe.NeedLoginError("Flow hiện trang giới thiệu — phiên đăng nhập đã hết hạn.")
            return self.snap["url_host"]

        try:
            self.step("login", login)
        except _Abort:
            return

        # ---------------- Tab 1: ghép ảnh
        try:
            self.step("image.new_project", lambda: (eng._open_new_project(page),
                                                    fe._close_agent_panel(page),
                                                    page.wait_for_timeout(1_000)) and None)
            self.step("image.media_mode", lambda: eng._ensure_media_mode(page, want_video=False))
            self.snap["image_popover"] = page.evaluate(DUMP_RADIOS)
            r = self.step("image.model_menu", lambda: self._menu_of_dropdown(page),
                          critical=False)
            self.snap["image_model_menu"] = r.get("value")
            for m in S.IMAGE_MODELS:
                self.step(f"image.model[{m}]",
                          lambda m=m: (eng._ensure_popover_open(page),
                                       eng._set_image_model_popover(page, m)) and None,
                          critical=False)
            # Kết thúc bằng model MẶC ĐỊNH của app (đầu danh sách).
            self.step("image.model_default",
                      lambda: (eng._ensure_popover_open(page),
                               eng._set_image_model_popover(page, S.IMAGE_MODELS[0])) and None)
            self.step("image.aspect_9_16",
                      lambda: (eng._ensure_popover_open(page),
                               eng._set_image_aspect_popover(page, "9:16")) and None)
            self.snap["image_chip"] = page.evaluate(CHIP_TEXT)
            page.keyboard.press("Escape")
            page.wait_for_timeout(800)
            self.step("image.upload_verify", lambda: eng._upload_and_verify(page, [sp, bc]))
            self.step("image.prompt_mentions",
                      lambda: eng._type_prompt_with_mentions(page, IMAGE_PROMPT, sp, bc))
            self.step("image.generate_button_visible", lambda: self._gen_button(page))
        except _Abort:
            pass

        # ---------------- Tab 2: video khung hình
        try:
            self.step("video.new_project", lambda: (fe._safe_goto(page, S.FLOW_URL),
                                                    page.wait_for_timeout(2_000),
                                                    eng._open_new_project(page),
                                                    fe._close_agent_panel(page),
                                                    page.wait_for_timeout(1_000)) and None)
            self.step("video.media_mode", lambda: eng._ensure_media_mode(page, want_video=True))
            self.step("video.frames_tab",
                      lambda: (eng._select_tab(page, S.POPOVER_FRAMES_TAB, "tab Khung hình"),
                               page.wait_for_timeout(800)) and None)
            self.snap["video_popover"] = page.evaluate(DUMP_RADIOS)
            r = self.step("video.model_menu", lambda: self._menu_of_dropdown(page),
                          critical=False)
            self.snap["video_model_menu"] = r.get("value")
            for m in S.VIDEO_MODELS:
                self.step(f"video.model[{m}]",
                          lambda m=m: (eng._ensure_popover_open(page),
                                       eng._set_video_model(page, m)) and None,
                          critical=False)
            m0 = S.VIDEO_MODELS[0]
            self.step("video.model_default",
                      lambda: (eng._ensure_popover_open(page),
                               eng._set_video_model(page, m0)) and None)
            self.step("video.aspect_9_16",
                      lambda: (eng._ensure_popover_open(page),
                               eng._set_video_aspect(page, "9:16")) and None)
            if m0 in S.VIDEO_DURATION_RANGE:
                self.step("video.duration_slider_6s",
                          lambda: (eng._ensure_popover_open(page),
                                   eng._set_duration_slider(page, "6s",
                                                            *S.VIDEO_DURATION_RANGE[m0])) and None)
            elif m0 in S.VIDEO_MODELS_WITH_DURATION:
                self.step("video.duration_tab_6s",
                          lambda: (eng._ensure_popover_open(page),
                                   eng._set_video_duration(page, "6s")) and None)
            self.snap["video_popover_after"] = page.evaluate(DUMP_RADIOS)
            self.snap["video_chip"] = page.evaluate(CHIP_TEXT)
            page.keyboard.press("Escape")
            page.wait_for_timeout(1_000)
            self.step("video.set_start_frame",
                      lambda: eng._set_frame(page, S.FRAME_START_SLOT, fw))

            def prompt():
                from pathlib import Path as _P
                ins = eng._type_prompt_tokens(page, VIDEO_PROMPT, {"@batdau": _P(fw).stem},
                                              drop_tokens=("@ketthuc",))
                eng._verify_prompt_chips(page, ins)
            self.step("video.prompt_mentions", prompt)
            self.step("video.end_slot_empty", lambda: eng._ensure_end_slot_empty(page))
            self.step("video.generate_button_visible", lambda: self._gen_button(page))
        except _Abort:
            pass

    def _gen_button(self, page):
        """Chỉ KIỂM nút Tạo có hiện không — TUYỆT ĐỐI không bấm."""
        btn = self.fe._first_visible(page, self.S.IMAGE_GENERATE_BUTTON, timeout_ms=8_000)
        if btn is None:
            raise RuntimeError("Không thấy nút Tạo (arrow_forward)")
        return "visible"


class _Abort(Exception):
    pass


def _no_generate(*_a, **_k):
    raise RuntimeError("probe: CẤM bấm nút Tạo (tốn credit)")


def gemini_check() -> dict:
    """Đối chiếu danh sách model Gemini của app với `client.models.list()`.
    Chỉ LIỆT KÊ model, không gọi sinh nội dung -> không tốn quota."""
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    import voice_engine as V
    keys = V.gemini_keys()
    res = {"ok": True, "app_text_models": V.GEMINI_MODELS,
           "app_tts_models": V.GEMINI_TTS_MODELS}
    if not keys:
        res.update(ok=None, error="Không có GEMINI_API_KEY trong .env — bỏ qua.")
        return res
    last_err = None
    for k in keys:
        try:
            client = V._client_for(k)     # giữ tham chiếu: client bị thu gom thì pager báo "closed"
            names = sorted(m.name.split("/", 1)[-1] for m in client.models.list())
            break
        except Exception as e:      # noqa: BLE001
            last_err = e
    else:
        res.update(ok=None, error=f"Không liệt kê được model: {str(last_err)[:300]}")
        return res
    res["available_tts"] = [n for n in names if "tts" in n]
    res["missing_text"] = [m for m in V.GEMINI_MODELS if m not in names]
    res["missing_tts"] = [m for m in V.GEMINI_TTS_MODELS if m not in names]
    res["ok"] = not (res["missing_text"] or res["missing_tts"])
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", help="tên profile Chrome của app (vd User1)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--code-dir", default=str(ROOT))
    ap.add_argument("--gemini", action="store_true", help="chỉ kiểm model Gemini")
    args = ap.parse_args()

    code_dir = Path(args.code_dir).resolve()
    sys.path.insert(0, str(code_dir))
    out_path = Path(args.out)
    result: dict = {"code_dir": str(code_dir), "started": time.strftime("%Y-%m-%d %H:%M:%S")}

    if args.gemini:
        try:
            result["gemini"] = gemini_check()
        except Exception as e:      # noqa: BLE001
            result["gemini"] = {"ok": None, "error": f"{type(e).__name__}: {e}"[:400]}
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        return

    import browser_common
    # Profile luôn lấy ở repo CHÍNH (worktree không có profiles/). `_profile_dir`
    # đọc biến module lúc chạy nên gán lại ở đây là đủ.
    browser_common.PROFILES_DIR = ROOT / "profiles"
    import flow_engine as fe
    import flow_selectors as S

    result["profile"] = args.profile
    result["selectors"] = {"IMAGE_MODELS": S.IMAGE_MODELS, "VIDEO_MODELS": S.VIDEO_MODELS,
                           "FLOW_URL": S.FLOW_URL}
    sp, bc, fw = _sample_images(code_dir / "outputs" / "_uploads")
    eng = None
    probe = None
    try:
        if not (ROOT / "profiles" / browser_common.safe_name(args.profile)).exists():
            raise fe.NeedLoginError(f"Profile {args.profile} chưa có — đăng nhập user này trong app trước.")
        eng = fe.FlowEngine(args.profile, headless=False)
        eng._click_generate = _no_generate
        probe = Probe(eng, S, fe)
        eng._submit(lambda: probe.run(eng._page, sp, bc, fw))
    except Exception as e:      # noqa: BLE001
        result["fatal"] = f"{type(e).__name__}: {str(e)[:600]}"
        result["need_login"] = isinstance(e, fe.NeedLoginError)
    finally:
        if probe is not None:
            result["steps"] = probe.steps
            result["snapshot"] = probe.snap
            if any(s["name"] == "login" and not s["ok"] for s in probe.steps):
                result["need_login"] = True
        result["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        if eng is not None:
            try:
                eng.close()
            except Exception:       # noqa: BLE001
                pass
        for p in (sp, bc, fw):
            try:
                Path(p).unlink()
            except OSError:
                pass


if __name__ == "__main__":
    main()
