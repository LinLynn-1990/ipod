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


@app.get("/api/playlist")
def get_playlist(url: str = Query(..., description="YouTube playlist or video URL")) -> Dict[str, Any]:
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "ignoreerrors": True,
    }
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
    video_url = f"https://www.youtube.com/watch?v={id}"
    # Ưu tiên m4a (AAC) nhẹ ~45-55 MB/giờ và tương thích gốc 100% với Safari iOS
    cookies_path = BASE_DIR / "cookies.txt"
    env_cookies = os.environ.get("YOUTUBE_COOKIES", "").strip()
    if env_cookies:
        try:
            cookies_path.write_text(env_cookies, encoding="utf-8")
        except Exception:
            pass

    base_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "geo_bypass": True,
    }
    if cookies_path.exists():
        base_opts["cookiefile"] = str(cookies_path)

    # Thử từ định dạng audio nhẹ nhất đến tự chọn bất kỳ định dạng nào YouTube trả về
    attempts = [
        {"format": "bestaudio[ext=m4a]/bestaudio/best"},
        {"format": "bestaudio/best/worst"},
        {"format": "best/worst", "extractor_args": {"youtube": {"player_client": ["web"]}}},
        {"extractor_args": {"youtube": {"player_client": ["android", "web"]}}},
    ]
    info = None
    last_err = None
    for extra in attempts:
        opts = dict(base_opts)
        opts.update(extra)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(video_url, download=False)
            if info and info.get("url"):
                break
            if info and info.get("formats"):
                # Tự chọn luồng audio tốt nhất có URL trực tiếp
                fmts = [fm for fm in info["formats"] if fm.get("url")]
                audio_fmts = [fm for fm in fmts if fm.get("acodec") != "none"]
                chosen = audio_fmts[-1] if audio_fmts else (fmts[-1] if fmts else None)
                if chosen:
                    info = dict(info)
                    info["url"] = chosen["url"]
                    break
        except Exception as exc:
            last_err = exc
            info = None

    if not info or not info.get("url"):
        raise HTTPException(
            status_code=400,
            detail=f"YouTube chặn bot trên IP máy chủ Render. Hãy thêm cookies.txt hoặc chạy server.py trên MacBook. Chi tiết: {last_err}",
        )

    stream_url = info.get("url") if info else None
    if not stream_url:
        raise HTTPException(status_code=404, detail="Không tìm thấy link âm thanh")

    # Proxy trực tiếp dữ liệu âm thanh qua server.py để tránh lỗi 403 khác IP từ YouTube
    req_headers = {
        "User-Agent": info.get("http_headers", {}).get(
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