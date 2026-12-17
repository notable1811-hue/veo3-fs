"""
Nối 1–4 video (Tab 2) và lồng giọng đọc tiếng Thái -> xuất 1 file mp4 hoàn chỉnh.

Dùng moviepy (ffmpeg qua imageio-ffmpeg) giống `watermark.py`. Bọc tương thích
moviepy 1.x/2.x vì tên phương thức đổi giữa hai bản (with_audio/set_audio...).
"""

from __future__ import annotations

import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
OUTPUTS_DIR = BASE_DIR / "outputs"

# Mặc định TẮT tiếng nền: video Veo thường có tiếng môi trường, lấn giọng đọc.
DEFAULT_BG_VOLUME = 0.0
# Nhạc nền chạy DƯỚI giọng đọc nên phải nhỏ hẳn; 0.15 là mức nghe rõ nhạc mà
# không nuốt lời. Người dùng chỉnh được bằng thanh trượt ở Tab 3.
DEFAULT_MUSIC_VOLUME = 0.15
MUSIC_FADEOUT = 2.0      # giây vuốt nhỏ ở cuối cho khỏi cụt tiếng


def _log(msg: str):
    """In log AN TOÀN (console Windows cp1252 không encode được tiếng Việt)."""
    try:
        print(msg)
    except Exception:
        try:
            print(msg.encode("ascii", "replace").decode("ascii"))
        except Exception:
            pass


class ExportError(Exception):
    """Lỗi có thông báo tiếng Việt để hiện thẳng lên giao diện."""


def _call(obj, new_name, old_name, *args):
    """Gọi phương thức moviepy 2.x, tự lùi về tên cũ của 1.x nếu cần."""
    fn = getattr(obj, new_name, None) or getattr(obj, old_name, None)
    if fn is None:
        raise ExportError(f"moviepy không có '{new_name}'/'{old_name}'.")
    return fn(*args)


def total_duration(video_paths) -> float:
    """Tổng thời lượng các video (giây) — đây là mốc mà giọng đọc phải khớp."""
    from moviepy import VideoFileClip
    total = 0.0
    for p in video_paths or []:
        clip = None
        try:
            clip = VideoFileClip(str(p))
            total += float(clip.duration or 0.0)
        except Exception as e:
            _log(f"[export] Không đọc được '{p}': {e}")
        finally:
            try:
                if clip is not None:
                    clip.close()
            except Exception:
                pass
    return total


def audio_duration(path) -> float:
    """Thời lượng file ÂM THANH (giây).

    Phải dùng `AudioFileClip`: `VideoFileClip` không mở được file audio thuần
    (mp3/wav/m4a…) — nó báo 'failed to read the first frame of video file'.
    """
    from moviepy import AudioFileClip
    clip = None
    try:
        clip = AudioFileClip(str(path))
        return float(clip.duration or 0.0)
    except Exception as e:
        _log(f"[export] Không đọc được audio '{path}': {e}")
        return 0.0
    finally:
        try:
            if clip is not None:
                clip.close()
        except Exception:
            pass


def _build_music(path: str, duration: float, volume: float, loop: bool):
    """Dựng rãnh nhạc nền dài đúng `duration`. Trả (clip, list clip cần đóng).

    - Ngắn hơn video + `loop` -> lặp cho đủ dài rồi cắt đúng mốc.
    - Dài hơn -> cắt ở cuối.
    - CỐ Ý không dùng `afx.AudioLoop`/`audio_loop`: API hiệu ứng đổi tên giữa
      moviepy 1.x và 2.x, còn `concatenate_audioclips` + subclip thì có ở cả hai.
    """
    from moviepy import AudioFileClip, concatenate_audioclips

    opened = []
    clip = AudioFileClip(str(path))
    opened.append(clip)
    src_dur = float(clip.duration or 0.0)
    if src_dur <= 0:
        raise ExportError("Không đọc được file nhạc nền.")

    if src_dur < duration and loop:
        # Mỗi vòng lặp mở một clip RIÊNG: dùng lại cùng một object trong
        # concatenate sẽ tranh nhau con trỏ đọc và ra tiếng lỗi.
        n = int(duration // src_dur) + 1
        parts = [clip] + [AudioFileClip(str(path)) for _ in range(n - 1)]
        opened.extend(parts[1:])
        clip = concatenate_audioclips(parts)
        opened.append(clip)

    if float(clip.duration or 0.0) > duration:
        clip = _call(clip, "subclipped", "subclip", 0.0, float(duration))
        opened.append(clip)

    clip = _call(clip, "with_volume_scaled", "volumex", float(volume))
    opened.append(clip)

    # Vuốt nhỏ cuối bài cho khỏi cụt tiếng. Không có hiệu ứng fade thì bỏ qua —
    # mất một chi tiết nhỏ còn hơn hỏng cả lượt xuất.
    try:
        from moviepy.audio.fx import AudioFadeOut
        fade = min(MUSIC_FADEOUT, float(clip.duration or 0.0) / 2)
        if fade > 0:
            clip = clip.with_effects([AudioFadeOut(fade)])
            opened.append(clip)
    except Exception as e:  # noqa: BLE001
        _log(f"[export] Bỏ qua vuốt nhỏ cuối nhạc nền: {e}")

    return clip, opened


def _match_sizes(clips) -> list:
    """Phóng đoạn nhỏ lên bằng đoạn lớn nhất nếu CÙNG tỉ lệ khung.

    `compose` đặt đoạn nhỏ vào giữa khung của đoạn lớn nhất, nên nối 720p với 1080p
    sẽ ra viền đen quanh đoạn 720p. Khác tỉ lệ thì giữ nguyên: ép cỡ là méo hình.
    Trả list MỚI để `clips` gốc vẫn được đóng đủ ở `finally`.
    """
    big = max(clips, key=lambda c: c.size[0] * c.size[1])
    bw, bh = big.size
    out = []
    for c in clips:
        w, h = c.size
        same_ratio = abs(w * bh - h * bw) <= 0.01 * bw * bh
        out.append(_call(c, "resized", "resize", (bw, bh))
                   if (w, h) != (bw, bh) and same_ratio else c)
    return out


def merge_with_voice(video_paths, voice_path: str | None = None,
                     bg_volume: float = DEFAULT_BG_VOLUME,
                     out_path: str | None = None,
                     trims: dict | None = None,
                     voice_trim=None,
                     music_path: str | None = None,
                     music_volume: float = DEFAULT_MUSIC_VOLUME,
                     music_loop: bool = True) -> str:
    """Nối các video rồi lồng giọng đọc (+ nhạc nền). Trả đường dẫn mp4 thành phẩm.

    - `bg_volume`: âm lượng tiếng gốc của video (0 = tắt hẳn, 1 = giữ nguyên).
    - `trims`: dict[path] -> list các khoảng (start, end) GIỮ LẠI của video đó.
      Nhiều khoảng = bỏ được cả khúc giữa; các khoảng nối liền nhau theo thứ tự
      đã cho. Path không có trong dict thì dùng nguyên video.
    - `voice_trim`: (start, end) cắt file âm thanh trước khi lồng.
    - `music_path`: nhạc nền TUỲ CHỌN, tự lặp/cắt cho khớp video (`_build_music`).
      Giọng đọc luôn giữ nguyên âm lượng, chỉ nhạc bị hạ xuống `music_volume`.
    - Giọng đọc được đặt từ giây 0; nếu ngắn hơn video thì phần sau là im lặng.

    Mọi tham số thêm đều mặc định None/giá trị cũ nên lời gọi cũ không đổi hành vi.
    """
    from moviepy import (AudioFileClip, CompositeAudioClip, VideoFileClip,
                         concatenate_videoclips)

    paths = [str(p) for p in (video_paths or []) if Path(p).exists()]
    if not paths:
        raise ExportError("Chưa có video nào để xuất.")

    trims = trims or {}
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    out = Path(out_path) if out_path else OUTPUTS_DIR / f"final_{int(time.time())}.mp4"

    clips, final, voice, mixed = [], None, None, None
    music_opened = []
    try:
        for p in paths:
            segs = trims.get(p)
            if not segs:
                clips.append(VideoFileClip(p))
                continue
            # MỖI khoảng mở một VideoFileClip riêng: subclip dùng chung reader
            # với clip cha, đóng cha ở finally sẽ làm hỏng các clip con.
            for s, e in segs:
                src = VideoFileClip(p)
                clips.append(_call(src, "subclipped", "subclip",
                                   float(s), float(e)))
        # 'compose' để chịu được video khác kích thước/tỉ lệ.
        final = clips[0] if len(clips) == 1 else concatenate_videoclips(
            _match_sizes(clips), method="compose")

        tracks = []
        if final.audio is not None and bg_volume > 0:
            tracks.append(_call(final.audio, "with_volume_scaled", "volumex",
                                float(bg_volume)))
        # Nhạc nền vào TRƯỚC giọng đọc để giọng nằm trên cùng khi trộn.
        if music_path and Path(music_path).exists() and music_volume > 0:
            music, music_opened = _build_music(
                music_path, float(final.duration), float(music_volume),
                bool(music_loop))
            tracks.append(music)
        if voice_path and Path(voice_path).exists():
            voice = AudioFileClip(str(voice_path))
            if voice_trim:
                vs, ve = voice_trim
                voice = _call(voice, "subclipped", "subclip", float(vs), float(ve))
            tracks.append(voice)

        if tracks:
            mixed = CompositeAudioClip(tracks)
            mixed = _call(mixed, "with_duration", "set_duration", final.duration)
            final = _call(final, "with_audio", "set_audio", mixed)
        else:
            final = _call(final, "without_audio", "without_audio")

        final.write_videofile(
            str(out), codec="libx264", audio_codec="aac",
            logger=None, threads=None,
        )
        _log(f"[export] Đã xuất: {out} ({final.duration:.2f}s)")
        return str(out)
    except ExportError:
        raise
    except Exception as e:
        raise ExportError(f"Xuất video thất bại: {e}")
    finally:
        for c in [mixed, voice, *music_opened, final, *clips]:
            try:
                if c is not None:
                    c.close()
            except Exception:
                pass
