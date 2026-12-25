import os
from pathlib import Path
from typing import List, Dict, Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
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
def stream_audio(id: str = Query(..., description="YouTube video ID")):
    video_url = f"https://www.youtube.com/watch?v={id}"
    # Ưu tiên m4a (AAC) nhẹ ~45-55 MB/giờ và tương thích gốc 100% với Safari iOS
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "noplaylist": True,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(video_url, download=False)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Không lấy được luồng nhạc: {exc}")

    stream_url = info.get("url") if info else None
    if not stream_url:
        raise HTTPException(status_code=404, detail="Không tìm thấy link âm thanh")

    return RedirectResponse(url=stream_url, status_code=302)


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("server:app", host="0.0.0.0", port=port, reload=False)