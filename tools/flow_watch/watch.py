"""Điều phối agent theo dõi Flow — MỖI TUẦN MỘT LẦN (run_watch.bat).

Task Scheduler thức dậy 7:00 mỗi ngày với `--every-days 7`: chỉ kiểm thật khi đã
đủ 7 ngày từ lần KIỂM ĐƯỢC gần nhất (`state/last_check.json`). Tuần đó máy tắt hay
app chiếm profile thì hôm sau tự kiểm bù, không phải chờ thêm một tuần.

1. DÒ (không AI, không credit): `probe.py` cho từng profile watcher (VI + EN) và
   kiểm model Gemini. Bước hỏng thì dò lại một lần để loại lỗi nhất thời.
2. SO với bản chụp lần trước (menu model ảnh/video, tên miền, model Gemini TTS).
3. Có vấn đề -> tạo NHÁNH `flow-update/<ngày>` trong git worktree cạnh repo, gọi
   Claude Code headless với agent `flow-watcher` (.claude/agents/flow-watcher.md)
   để sửa + kiểm lại + cập nhật CLAUDE.md + commit. Agent KHÔNG gộp vào main.
4. Dò lại bằng code của nhánh để xác nhận, rồi ghi báo cáo `reports/flow-watch/
   <ngày>.md` và `status.json` (sidebar của app đọc file này).

Duyệt bản sửa: `python tools/flow_watch/approve.py` (gộp) hoặc `--reject`.

    python tools/flow_watch/watch.py [--no-agent] [--every-days 7] [--profiles User1,User2]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PY = ROOT / ".venv" / "Scripts" / "python.exe"
REPORTS = ROOT / "reports" / "flow-watch"
STATE = REPORTS / "state"
STATUS = REPORTS / "status.json"
LAST_CHECK = STATE / "last_check.json"
LOCK = REPORTS / ".lock"
WORKTREE = ROOT.parent / f"{ROOT.name}-flowwatch"
AGENT_MD = ROOT / ".claude" / "agents" / "flow-watcher.md"
AGENT_SETTINGS = HERE / "agent_settings.json"
sys.path.insert(0, str(ROOT))      # browser_common (safe_name) cho profile_busy

PROBE_TIMEOUT_S = 25 * 60
AGENT_TIMEOUT_S = 90 * 60
BUSY_WAIT_S = 30 * 60        # profile đang bị app giữ thì chờ tối đa chừng này
KEEP_REPORTS = 60


# ------------------------------------------------------------------ tiện ích
def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        REPORTS.mkdir(parents=True, exist_ok=True)
        with open(REPORTS / "watch.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def git(*args, check=True, cwd=ROOT) -> str:
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:400]}")
    return r.stdout.strip()


def load_json(p: Path, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def write_status(**kw) -> dict:
    kw["updated"] = time.strftime("%Y-%m-%d %H:%M")
    save_json(STATUS, kw)
    return kw


# ------------------------------------------------------------------ dò
def profile_busy(profile: str) -> bool:
    """Chrome của app đang giữ profile này? (một profile chỉ một tiến trình Chrome).

    Dò bằng dòng lệnh của chrome.exe. KHÔNG nối CDP vào Chrome của app: hai kết
    nối Playwright cùng một Chrome mà một bên đứng im thì bên kia treo điều hướng
    (xem CLAUDE.md, mục chạy song song)."""
    import browser_common as bc
    needle = str(ROOT / "profiles" / bc.safe_name(profile)).lower()
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
          "ForEach-Object { $_.CommandLine }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any(needle in (ln or "").lower().replace('"', "") for ln in r.stdout.splitlines())


def wait_profile_free(profile: str) -> bool:
    deadline = time.time() + BUSY_WAIT_S
    while profile_busy(profile):
        if time.time() > deadline:
            return False
        log(f"  {profile}: app đang dùng profile — chờ thêm")
        time.sleep(120)
    return True


def run_probe(profile: str, code_dir: Path, tag: str) -> dict:
    if not wait_profile_free(profile):
        log(f"  {profile}: app dùng profile suốt {BUSY_WAIT_S // 60} phút — bỏ qua lượt này")
        return {"busy": True, "_file": None}
    out = STATE / f"probe_{profile}_{tag}.json"
    out.unlink(missing_ok=True)
    cmd = [str(PY), str(HERE / "probe.py"), "--profile", profile, "--out", str(out),
           "--code-dir", str(code_dir)]
    log(f"Dò {profile} ({tag}) bằng code tại {code_dir}")
    try:
        subprocess.run(cmd, cwd=str(code_dir), timeout=PROBE_TIMEOUT_S,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        log(f"  {profile}: quá {PROBE_TIMEOUT_S // 60} phút")
    res = load_json(out) or {"fatal": "probe không ghi được kết quả (treo hoặc crash)"}
    res["_file"] = str(out)
    return res


def run_gemini(code_dir: Path) -> dict:
    out = STATE / "gemini.json"
    out.unlink(missing_ok=True)
    try:
        subprocess.run([str(PY), str(HERE / "probe.py"), "--gemini", "--out", str(out),
                        "--code-dir", str(code_dir)], cwd=str(code_dir), timeout=180,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        pass
    return (load_json(out) or {}).get("gemini") or {"ok": None, "error": "không chạy được"}


def failed_steps(res: dict) -> list:
    return [s for s in res.get("steps", []) if not s.get("ok")]


def probe_ok(res: dict) -> bool:
    return not res.get("fatal") and bool(res.get("steps")) and not failed_steps(res)


def probe_all(profiles, code_dir: Path, tag: str) -> dict:
    """Dò mọi profile; profile nào hỏng (mà không phải chưa đăng nhập) thì dò lại
    một lần — Flow chậm/popup lạ một lần không đáng gọi agent."""
    out = {}
    for p in profiles:
        r = run_probe(p, code_dir, tag)
        if not probe_ok(r) and not r.get("need_login") and not r.get("busy"):
            log(f"  {p}: có bước hỏng — dò lại để loại lỗi nhất thời")
            r2 = run_probe(p, code_dir, tag + "_retry")
            r2["_first_try_failed"] = [s["name"] for s in failed_steps(r)] or [r.get("fatal")]
            r = r2
        out[p] = r
    return out


# ------------------------------------------------------------------ so sánh
SNAP_KEYS = ("url_host", "image_model_menu", "video_model_menu")


def analyze(results: dict, gemini: dict, prev: dict) -> dict:
    """-> {'failures': [...], 'changes': [...], 'need_login': [...]}"""
    failures, changes, need_login = [], [], []
    for prof, r in results.items():
        if r.get("busy"):
            continue
        if r.get("need_login"):
            need_login.append(prof)
            continue
        if r.get("fatal"):
            failures.append(f"{prof}: {r['fatal']}")
        for s in failed_steps(r):
            failures.append(f"{prof} · {s['name']}: {s.get('error', '')[:300]}")
        snap, old = r.get("snapshot") or {}, (prev.get(prof) or {})
        for k in SNAP_KEYS:
            a, b = old.get(k), snap.get(k)
            if a is None or b is None:
                continue
            if isinstance(a, list) and isinstance(b, list):
                add, rem = sorted(set(b) - set(a)), sorted(set(a) - set(b))
                if add or rem:
                    changes.append(f"{prof} · {k}: thêm {add or '—'}, mất {rem or '—'}")
            elif a != b:
                changes.append(f"{prof} · {k}: {a!r} → {b!r}")
    if gemini.get("ok") is False:
        failures.append(f"Gemini: model app dùng không còn — văn bản {gemini.get('missing_text')}, "
                        f"TTS {gemini.get('missing_tts')}")
    old_tts, new_tts = prev.get("_gemini_tts"), gemini.get("available_tts")
    if old_tts is not None and new_tts is not None and set(old_tts) != set(new_tts):
        changes.append(f"Gemini TTS: thêm {sorted(set(new_tts) - set(old_tts)) or '—'}, "
                       f"mất {sorted(set(old_tts) - set(new_tts)) or '—'}")
    return {"failures": failures, "changes": changes, "need_login": need_login}


def save_baseline(results: dict, gemini: dict) -> None:
    base = load_json(STATE / "baseline.json", {}) or {}
    for prof, r in results.items():
        if r.get("snapshot") and not r.get("need_login") and not r.get("busy"):
            base[prof] = r["snapshot"]
    if gemini.get("available_tts") is not None:
        base["_gemini_tts"] = gemini["available_tts"]
    base["_saved"] = time.strftime("%Y-%m-%d %H:%M")
    save_json(STATE / "baseline.json", base)


# ------------------------------------------------------------------ worktree + agent
def branch_exists(name: str) -> bool:
    return bool(git("branch", "--list", name, check=False))


def ensure_worktree(status: dict) -> tuple[str, Path]:
    br = status.get("branch")
    if status.get("state") == "pending_review" and br and branch_exists(br) and WORKTREE.exists():
        return br, WORKTREE
    if WORKTREE.exists():                    # worktree mồ côi từ lượt trước
        git("worktree", "remove", "--force", str(WORKTREE), check=False)
        shutil.rmtree(WORKTREE, ignore_errors=True)
    git("worktree", "prune", check=False)
    base = f"flow-update/{time.strftime('%Y-%m-%d')}"
    br, i = base, 2
    while branch_exists(br):
        br, i = f"{base}-{i}", i + 1
    git("worktree", "add", "-b", br, str(WORKTREE), "main")
    log(f"Tạo nhánh {br} tại {WORKTREE}")
    return br, WORKTREE


def drop_worktree(branch: str) -> None:
    git("worktree", "remove", "--force", str(WORKTREE), check=False)
    shutil.rmtree(WORKTREE, ignore_errors=True)
    git("worktree", "prune", check=False)
    if branch:
        git("branch", "-D", branch, check=False)


def find_claude() -> str:
    for c in (shutil.which("claude.cmd"), shutil.which("claude"),
              str(Path(os.environ.get("APPDATA", "")) / "npm" / "claude.cmd")):
        if c and Path(c).exists():
            return c
    raise RuntimeError("Không tìm thấy lệnh claude (Claude Code CLI)")


def run_agent(branch: str, wt: Path, report: Path, results: dict, profiles) -> dict:
    # Agent định nghĩa ở repo chính; worktree chỉ có nó nếu đã commit — chép vào cho chắc.
    dst = wt / ".claude" / "agents" / "flow-watcher.md"
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(AGENT_MD, dst)
    result_file = STATE / "AGENT_RESULT.json"
    result_file.unlink(missing_ok=True)
    probe_cmds = "\n".join(
        f'  python "{(HERE / "probe.py").as_posix()}" --profile {p} '
        f'--out "{(STATE / f"agent_{p}.json").as_posix()}" --code-dir .'
        for p in profiles)
    files = "\n".join(f"  - {p}: {r.get('_file')}" for p, r in results.items())
    prompt = f"""Bước dò tự động sáng nay phát hiện Flow/Gemini có thay đổi.
Thư mục làm việc là git worktree của nhánh `{branch}` (tách từ main).

Báo cáo: {report.as_posix()}
Kết quả dò từng profile (JSON, có traceback + đường dẫn ảnh chụp):
{files}
Bản chụp lần trước: {(STATE / 'baseline.json').as_posix()}

Lệnh chạy lại probe bằng code của nhánh này (chạy trong thư mục làm việc):
{probe_cmds}
Ảnh chụp khi probe chạy trong worktree nằm ở outputs/debug/ của thư mục làm việc.

Ghi kết quả cuối cùng vào: {result_file.as_posix()}
Làm theo đúng quy trình và ranh giới trong định nghĩa agent của bạn."""
    env = dict(os.environ)
    env["PATH"] = str(PY.parent) + os.pathsep + env.get("PATH", "")
    env.pop("ELECTRON_RUN_AS_NODE", None)
    cmd = [find_claude(), "-p", "--agent", "flow-watcher",
           "--settings", str(AGENT_SETTINGS),
           "--add-dir", str(REPORTS), "--add-dir", str(ROOT / "outputs" / "debug"),
           "--add-dir", str(HERE),
           "--permission-mode", "acceptEdits", "--output-format", "text"]
    log(f"Gọi agent flow-watcher (tối đa {AGENT_TIMEOUT_S // 60} phút)")
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=str(wt), input=prompt, env=env, timeout=AGENT_TIMEOUT_S,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        transcript = (r.stdout or "") + ("\n[stderr]\n" + r.stderr if r.stderr.strip() else "")
    except subprocess.TimeoutExpired as e:
        transcript = f"(agent quá giờ)\n{e.stdout or ''}"
    (STATE / "agent_output.txt").write_text(transcript, encoding="utf-8")
    log(f"Agent xong sau {int(time.time() - t0)} giây")
    res = load_json(result_file) or {"status": "cannot_fix",
                                     "summary_vi": "Agent không ghi kết quả (xem agent_output.txt)."}
    res["_transcript_tail"] = transcript[-3000:]
    return res


# ------------------------------------------------------------------ báo cáo
def _step_table(r: dict) -> str:
    if r.get("busy"):
        return "_App đang dùng profile này suốt thời gian chờ — lượt này bỏ qua._\n"
    if r.get("need_login"):
        return "_Phiên Flow của user này đã hết — đăng nhập lại trong app (thanh bên: 'Mở & đăng nhập Flow')._\n"
    rows = ["| Bước | Kết quả | Giây |", "|---|---|---|"]
    for s in r.get("steps", []):
        mark = "OK" if s.get("ok") else f"**HỎNG** — {s.get('error', '')[:200]}"
        rows.append(f"| {s['name']} | {mark} | {s.get('secs', '')} |")
    if r.get("fatal"):
        rows.append(f"| (toàn bộ) | **HỎNG** — {r['fatal'][:200]} | |")
    return "\n".join(rows) + "\n"


def write_report(path: Path, results: dict, gemini: dict, ana: dict,
                 agent: dict | None, verify: dict | None, final: dict) -> None:
    L = [f"# Theo dõi Flow — {time.strftime('%d/%m/%Y %H:%M')}", "",
         f"**Kết luận:** {final['state']} — {final.get('summary_vi', '')}", ""]
    if final.get("branch"):
        L += [f"**Nhánh sửa:** `{final['branch']}` (worktree `{WORKTREE}`)",
              "", "Duyệt: `.venv\\Scripts\\python.exe tools\\flow_watch\\approve.py` "
              "(gộp vào main, rồi khởi động lại app) — hoặc `approve.py --reject`.", ""]
    if ana["failures"]:
        L += ["## Bước hỏng", *[f"- {x}" for x in ana["failures"]], ""]
    if ana["changes"]:
        L += ["## Thay đổi so với lần trước", *[f"- {x}" for x in ana["changes"]], ""]
    if ana["need_login"]:
        L += ["## Cần đăng nhập", *[f"- {p}: đăng nhập lại trong app (thanh bên → 'Mở & đăng nhập Flow')"
                                    for p in ana["need_login"]], ""]
    for p, r in results.items():
        snap = r.get("snapshot") or {}
        L += [f"## Profile {p} (ngôn ngữ trang: {snap.get('html_lang', '?')})", "",
              _step_table(r),
              f"- Tên miền: `{snap.get('url_host')}`",
              f"- Menu model ảnh: {snap.get('image_model_menu')}",
              f"- Menu model video: {snap.get('video_model_menu')}",
              f"- Chip ảnh: `{snap.get('image_chip')}` · chip video: `{snap.get('video_chip')}`", ""]
        if r.get("_first_try_failed"):
            L.append(f"- Lần dò đầu hỏng ở: {r['_first_try_failed']} (đã dò lại)\n")
    L += ["## Gemini", f"- ok: {gemini.get('ok')} · thiếu văn bản: {gemini.get('missing_text')} "
          f"· thiếu TTS: {gemini.get('missing_tts')}",
          f"- Model TTS hiện có: {gemini.get('available_tts')}",
          f"- {gemini.get('error', '')}", ""]
    if agent:
        L += ["## Agent flow-watcher", f"- Trạng thái: {agent.get('status')}",
              f"- Tóm tắt: {agent.get('summary_vi')}", f"- File sửa: {agent.get('files')}",
              f"- Việc người cần làm: {agent.get('needs_human') or '—'}", ""]
    if verify:
        L += ["## Dò lại bằng code của nhánh sửa"]
        for p, r in verify.items():
            L += [f"### {p}", _step_table(r)]
    path.write_text("\n".join(L), encoding="utf-8")


def prune_reports() -> None:
    reps = sorted(REPORTS.glob("20*.md"))
    for p in reps[:-KEEP_REPORTS]:
        p.unlink(missing_ok=True)


# ------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-agent", action="store_true", help="chỉ dò + báo cáo")
    ap.add_argument("--every-days", type=float, default=0,
                    help="chỉ chạy nếu lần kiểm được gần nhất đã cách >= N ngày (0 = luôn chạy)")
    ap.add_argument("--profiles", default=os.environ.get("FLOW_WATCH_PROFILES",
                                                         "User1,User2"))
    args = ap.parse_args()
    profiles = [p.strip() for p in args.profiles.split(",") if p.strip()]
    STATE.mkdir(parents=True, exist_ok=True)
    if args.every_days > 0:
        last = (load_json(LAST_CHECK, {}) or {}).get("at", 0)
        # Trừ 2 giờ: tác vụ hôm nay chạy sớm hơn tuần trước vài phút vẫn tính là đủ hạn.
        if time.time() - last < args.every_days * 86400 - 2 * 3600:
            log(f"Chưa tới hạn kiểm (lần gần nhất {time.strftime('%d/%m %H:%M', time.localtime(last))})"
                f" — bỏ qua.")
            return 0

    if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 3 * 3600:
        log("Đang có lượt khác chạy — bỏ qua.")
        return 0
    LOCK.write_text(str(os.getpid()))
    try:
        return _run(profiles, args.no_agent)
    except Exception as e:      # noqa: BLE001
        log(f"LỖI watch.py: {type(e).__name__}: {e}")
        write_status(state="watch_error", summary_vi=f"Bộ theo dõi Flow tự lỗi: {e}"[:300])
        return 1
    finally:
        LOCK.unlink(missing_ok=True)


def _run(profiles, no_agent: bool) -> int:
    status = load_json(STATUS, {}) or {}
    pending = (status.get("state") == "pending_review" and status.get("branch")
               and branch_exists(status["branch"]) and WORKTREE.exists())
    # Đang có nhánh sửa chờ duyệt -> dò bằng CODE CỦA NHÁNH đó: nếu vẫn qua thì
    # không có gì mới; nếu hỏng thì agent sửa tiếp trên chính nhánh đó.
    code_dir = WORKTREE if pending else ROOT
    stamp = time.strftime("%Y-%m-%d_%H%M")
    report = REPORTS / f"{stamp}.md"
    prev = load_json(STATE / "baseline.json", {}) or {}

    results = probe_all(profiles, code_dir, "main")
    gemini = run_gemini(code_dir)
    ana = analyze(results, gemini, prev)
    problems = bool(ana["failures"] or ana["changes"])
    busy = [p for p, r in results.items() if r.get("busy")]
    login_note = (f" Cần đăng nhập lại Flow cho: {', '.join(ana['need_login'])}."
                  if ana["need_login"] else "")
    if busy:
        login_note += f" Chưa kiểm được {', '.join(busy)} (app đang dùng)."
    checked = [p for p in profiles if p not in busy and p not in ana["need_login"]]
    agent = verify = None
    if checked:
        save_json(LAST_CHECK, {"at": time.time(), "profiles": checked})

    if not problems:
        save_baseline(results, gemini)
        if not checked:
            final = write_status(state="need_login" if ana["need_login"] else "skipped",
                                 report=str(report),
                                 summary_vi="Lượt kiểm Flow chưa kiểm được user nào." + login_note)
        elif pending:
            base = status.get("summary_base", status.get("summary_vi", ""))
            final = write_status(state="pending_review", branch=status["branch"],
                                 report=status.get("report", str(report)),
                                 summary_base=base, summary_vi=base + login_note)
        else:
            final = write_status(state="ok", report=str(report),
                                 summary_vi="Flow không đổi, mọi bước chuẩn bị vẫn chạy." + login_note)
    elif no_agent:
        final = write_status(state="broken", report=str(report),
                             summary_vi=f"Phát hiện {len(ana['failures'])} bước hỏng, "
                                        f"{len(ana['changes'])} thay đổi (chưa gọi agent).")
    else:
        branch, wt = ensure_worktree(status)
        write_report(report, results, gemini, ana, None, None,
                     {"state": "đang sửa", "branch": branch})
        agent = run_agent(branch, wt, report, results, profiles)
        ok_profiles = [p for p in profiles if p not in ana["need_login"]
                       and not results[p].get("busy")]
        verify = probe_all(ok_profiles, wt, "verify")
        v_gem = run_gemini(wt)
        v_ok = all(probe_ok(r) for r in verify.values()) and v_gem.get("ok") is not False
        commits = int(git("rev-list", "--count", f"main..{branch}", check=False) or 0)
        summary = agent.get("summary_vi") or ""
        if commits and v_ok:
            save_baseline(verify, v_gem)
            final = write_status(state="pending_review", branch=branch, report=str(report),
                                 summary_base=summary, summary_vi=summary + login_note)
        elif not commits and v_ok:
            # Không cần sửa (lỗi nhất thời / chỉ thêm model mà agent thấy không cần đụng).
            if not pending:
                drop_worktree(branch)
            save_baseline(verify, v_gem)
            final = write_status(state="pending_review" if pending else "ok",
                                 branch=status.get("branch") if pending else None,
                                 report=str(report),
                                 summary_vi=(summary or "Lỗi nhất thời, dò lại đã qua.") + login_note)
        else:
            final = write_status(state="broken", branch=branch if commits else None,
                                 report=str(report),
                                 summary_vi=(summary or "Agent chưa sửa được.") +
                                 " Bản dò lại vẫn còn bước hỏng — cần người kiểm tra." + login_note)
            if not commits and not pending:
                drop_worktree(branch)

    write_report(report, results, gemini, ana, agent, verify, final)
    prune_reports()
    log(f"Kết luận: {final['state']} — báo cáo {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
