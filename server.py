import os
import urllib.request
from pathlib import Path
from typing import List, Dict, Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
import yt_dlp

app = FastAPI(title="Personal MP3 YouTube Audio Proxy")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = Path(__file__).resolve().parent


def _prepare_cookies() -> str | None:
    cookies_path = BASE_DIR / "cookies.txt"
    env_cookies = os.environ.get("YOUTUBE_COOKIES", "").strip()
    if env_cookies:
        try:
            cookies_path.write_text(env_cookies, encoding="utf-8")
        except Exception:
            pass
    return str(cookies_path) if cookies_path.exists() else None


def _pick_audio_url(info: Dict[str, Any]) -> str | None:
    if info.get("url"):
        return info["url"]
    fmts = [fm for fm in (info.get("formats") or []) if fm.get("url")]
    if not fmts:
        return None
    # Ưu tiên luồng chỉ có âm thanh m4a/mp4 nhẹ nhất & tương thích Safari iOS
    audio_only = [fm for fm in fmts if fm.get("vcodec") == "none" and fm.get("acodec") != "none"]
    m4a_audio = [fm for fm in audio_only if fm.get("ext") in ("m4a", "mp4")]
    if m4a_audio:
        return m4a_audio[-1]["url"]
    if audio_only:
        return audio_only[-1]["url"]
    with_audio = [fm for fm in fmts if fm.get("acodec") != "none"]
    if with_audio:
        return with_audio[-1]["url"]
    return fmts[-1]["url"]


def _extract_stream_info(video_id: str) -> tuple[Dict[str, Any] | None, str | None, str | None]:
    video_url = f"https://www.youtube.com/watch?v={video_id}"
    cookiefile = _prepare_cookies()

    base_opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "geo_bypass": True,
        "ignore_no_formats_error": True,
    }
    if cookiefile:
        base_opts["cookiefile"] = cookiefile

    client_profiles = [
        {"extractor_args": {"youtube": {"player_client": ["web_embedded"]}}},
        {"extractor_args": {"youtube": {"player_client": ["android_vr"]}}},
        {"extractor_args": {"youtube": {"player_client": ["ios"]}}},
        {"extractor_args": {"youtube": {"player_client": ["tv"]}}},
        {},
    ]
    last_err = None
    for extra in client_profiles:
        opts = dict(base_opts)
        opts.update(extra)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(video_url, download=False)
            if info:
                url = _pick_audio_url(info)
                if url:
                    return info, url, None
        except Exception as exc:
            last_err = str(exc)
    return None, None, last_err


@app.get("/")
def serve_player():
    for name in ("index.html", "cassette_mp3_player.html"):
        html_path = BASE_DIR / name
        if html_path.exists():
            return FileResponse(html_path)
    return {"status": "ok", "message": "MP3 Audio Server is running"}


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/debug")
def debug_video(id: str = Query(...)):
    info, url, err = _extract_stream_info(id)
    fmts = info.get("formats") if info else []
    return {
        "has_url": bool(url),
        "format_count": len(fmts or []),
        "error": err,
        "sample_exts": list({f.get("ext") for f in (fmts or []) if f.get("ext")})[:10],
    }


@app.get("/api/playlist")
def get_playlist(url: str = Query(..., description="YouTube playlist or video URL")) -> Dict[str, Any]:
    cookiefile = _prepare_cookies()
    ydl_opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "ignoreerrors": True,
    }
    if cookiefile:
        ydl_opts["cookiefile"] = cookiefile
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Không đọc được link YouTube: {exc}")

    if not info:
        raise HTTPException(status_code=404, detail="Không tìm thấy playlist hoặc video")

    title = info.get("title") or "Playlist YouTube"
    raw_entries = info.get("entries") if "entries" in info else [info]

    tracks: List[Dict[str, Any]] = []
    for entry in raw_entries or []:
        if not entry:
            continue
        vid_id = entry.get("id")
        if not vid_id:
            continue
        track_title = entry.get("title") or f"Video {vid_id}"
        if track_title in ("[Deleted video]", "[Private video]"):
            continue
        artist = entry.get("uploader") or entry.get("channel") or "YouTube Audio"
        duration = int(entry.get("duration") or 0)
        tracks.append({
            "id": vid_id,
            "title": track_title,
            "artist": artist,
            "duration": duration,
        })

    if not tracks:
        raise HTTPException(status_code=404, detail="Playlist này trống hoặc đang ở chế độ riêng tư")

    return {"title": title, "count": len(tracks), "tracks": tracks}


@app.get("/api/stream")
def stream_audio(request: Request, id: str = Query(..., description="YouTube video ID")):
    info, stream_url, err = _extract_stream_info(id)
    if not stream_url:
        raise HTTPException(status_code=400, detail=f"Không lấy được luồng nhạc: {err or 'no formats'}")

    req_headers = {
        "User-Agent": (info or {}).get("http_headers", {}).get(
            "User-Agent",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        )
    }
    range_header = request.headers.get("range")
    if range_header:
        req_headers["Range"] = range_header

    req = urllib.request.Request(stream_url, headers=req_headers)
    try:
        upstream = urllib.request.urlopen(req, timeout=20)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Không phát được luồng âm thanh: {exc}")

    status_code = getattr(upstream, "status", 200)
    resp_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
    }
    for h in ("Content-Length", "Content-Range"):
        val = upstream.headers.get(h)
        if val:
            resp_headers[h] = val
    content_type = upstream.headers.get("Content-Type", "audio/mp4")

    def iter_bytes():
        try:
            while True:
                chunk = upstream.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            upstream.close()

    return StreamingResponse(
        iter_bytes(),
        status_code=status_code,
        media_type=content_type,
        headers=resp_headers,
    )


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("server:app", host="0.0.0.0", port=port, reload=False)