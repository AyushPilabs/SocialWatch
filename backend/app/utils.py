"""HTTP Range support for serving a downloaded media file, ported from
socialwatch.dashboard's own `send_file` so a <video> tag in the React app can seek.
"""
from fastapi import Response
from fastapi.responses import StreamingResponse

CHUNK = 1 << 20


def ranged_response(path, mime, range_header):
    size = path.stat().st_size
    start, end, status = 0, size - 1, 200
    if range_header and range_header.startswith("bytes="):
        rng = range_header[6:].split(",")[0]
        a, _, b = rng.partition("-")
        try:
            if a:
                start, end = int(a), (int(b) if b else size - 1)
            else:
                start = max(0, size - int(b))
        except ValueError:
            pass
        end = min(end, size - 1)
        if start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        status = 206

    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=86400",
               "Content-Length": str(end - start + 1)}
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"

    def stream():
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield chunk

    return StreamingResponse(stream(), status_code=status, media_type=mime, headers=headers)
