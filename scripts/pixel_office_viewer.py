from __future__ import annotations

import argparse
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
import webbrowser


VIEWER_ROOT = (
    Path(__file__).resolve().parents[1]
    / "plugins"
    / "opencode"
    / "pixel-office"
    / "viewer"
)


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except json.JSONDecodeError:
        return default


def _read_jsonl_tail(path: Path, limit: int) -> list[dict[str, Any]]:
    if limit <= 0:
        return []

    try:
        with path.open("r", encoding="utf-8") as handle:
            lines = deque(handle, maxlen=limit)
    except FileNotFoundError:
        return []

    records: list[dict[str, Any]] = []
    for line in lines:
        text = line.strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            records.append(payload)
    return records


def _discover_output_dir(explicit: str | None) -> Path:
    candidates: list[Path] = []

    if explicit:
        return Path(explicit).expanduser().resolve()

    env_dir = os.environ.get("WE0_PIXEL_OFFICE_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    root = Path.home() / ".we0claw" / "pixel-office"
    if root.exists():
        candidates.extend(
            sorted(
                (path for path in root.iterdir() if path.is_dir()),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
        )

    for candidate in candidates:
        if candidate.exists() and candidate.is_dir():
            return candidate.resolve()

    raise FileNotFoundError(
        "No pixel office output directory found. Set WE0_PIXEL_OFFICE_DIR or pass --dir."
    )


def _build_state(output_dir: Path) -> dict[str, Any]:
    state = _read_json(output_dir / "state.json", default={})
    if state:
        return state
    return {
        "version": 1,
        "updatedAt": None,
        "sequence": 0,
        "project": {},
        "directory": str(output_dir),
        "worktree": str(output_dir),
        "agents": [],
    }


def _build_manifest(output_dir: Path) -> dict[str, Any]:
    manifest = _read_json(output_dir / "manifest.json", default={})
    if manifest:
        return manifest
    return {
        "version": 1,
        "generatedAt": None,
        "project": {},
        "directory": str(output_dir),
        "worktree": str(output_dir),
        "eventsPath": str(output_dir / "events.jsonl"),
        "statePath": str(output_dir / "state.json"),
    }


def _safe_static_path(root: Path, request_path: str) -> Path | None:
    relative = request_path.removeprefix("/static/").strip("/")
    if not relative:
        return None
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate


def _make_handler(output_dir: Path, viewer_root: Path):
    class PixelOfficeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return

        def _write_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _write_bytes(
            self,
            payload: bytes,
            *,
            content_type: str,
            status: HTTPStatus = HTTPStatus.OK,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def _serve_static(self, path: Path) -> None:
            if not path.exists() or not path.is_file():
                self._write_json(
                    {"error": "not found", "path": str(path)},
                    status=HTTPStatus.NOT_FOUND,
                )
                return
            content_type, _ = mimetypes.guess_type(path.name)
            self._write_bytes(
                path.read_bytes(),
                content_type=content_type or "application/octet-stream",
            )

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)

            if parsed.path in {"/", "/index.html"}:
                self._serve_static(viewer_root / "index.html")
                return

            if parsed.path.startswith("/static/"):
                static_path = _safe_static_path(viewer_root, parsed.path)
                if static_path is None:
                    self._write_json(
                        {"error": "invalid static path", "path": parsed.path},
                        status=HTTPStatus.BAD_REQUEST,
                    )
                    return
                self._serve_static(static_path)
                return

            if parsed.path == "/api/state":
                self._write_json(_build_state(output_dir))
                return

            if parsed.path == "/api/manifest":
                self._write_json(_build_manifest(output_dir))
                return

            if parsed.path == "/api/events":
                raw_limit = query.get("limit", ["80"])[0]
                try:
                    limit = max(1, min(300, int(raw_limit)))
                except ValueError:
                    limit = 80
                self._write_json(_read_jsonl_tail(output_dir / "events.jsonl", limit))
                return

            self._write_json(
                {"error": "not found", "path": parsed.path},
                status=HTTPStatus.NOT_FOUND,
            )

    return PixelOfficeHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve a local viewer for We0 pixel office bridge output.")
    parser.add_argument("--dir", dest="output_dir", help="Explicit pixel office output directory.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host. Default: 127.0.0.1")
    parser.add_argument("--port", type=int, default=8765, help="Bind port. Default: 8765")
    parser.add_argument("--open", action="store_true", help="Open the viewer in the default browser.")
    args = parser.parse_args()

    if not VIEWER_ROOT.exists():
        raise FileNotFoundError(f"Pixel office viewer assets not found: {VIEWER_ROOT}")

    output_dir = _discover_output_dir(args.output_dir)
    handler = _make_handler(output_dir, VIEWER_ROOT)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    url = f"http://{args.host}:{args.port}"

    print(f"Pixel office output: {output_dir}")
    print(f"Viewer assets: {VIEWER_ROOT}")
    print(f"Viewer URL: {url}")

    if args.open:
        webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
