"""A pretend WordPress on this computer with a Single frames page like andrewchewcc.com's, so tests
never talk to the real website. Records every request; only what a real upload needs is answered."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse


def image(mid, name):
    return (f'<!-- wp:image {{"id":{mid},"sizeSlug":"large","linkDestination":"none"}} -->\n'
            f'<figure class="wp-block-image size-large"><img src="https://example.com/wp-content/uploads/2024/03/{name}-1024x683.jpg" '
            f'alt="" class="wp-image-{mid}"/></figure>\n<!-- /wp:image -->')


PAGE = ('<!-- wp:paragraph -->\n<p>Pictures that stand on their own, each stamped with the minute it was made.</p>\n'
        '<!-- /wp:paragraph -->\n\n<!-- wp:gallery {"linkTo":"none"} -->\n'
        '<figure class="wp-block-gallery has-nested-images columns-default is-cropped">'
        + "\n\n".join([image(42, "23-04-05-14-56-56-IG"), image(50, "23-06-08-16-45-23-IG"),
                       image(43, "23-04-12-17-31-45-5-IG")])
        + '</figure>\n<!-- /wp:gallery -->')


class FakeWP:
    def __init__(self, page=PAGE):
        self.raw, self.media, self.calls, self.cached, self.reject, self.posts = page, {}, [], None, False, {}
        wp = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def out(self, code, body, kind="application/json"):
                b = (body if isinstance(body, str) else json.dumps(body)).encode()
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def handle_one(self, method):
                path = urlparse(self.path).path
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                wp.calls.append((method, path))
                if path == "/single-frames/":
                    names = [m["source_url"] for i, m in wp.media.items() if f"wp-image-{i}" in wp.raw]
                    return self.out(200, wp.cached if wp.cached is not None else " ".join(names), "text/html")
                if wp.reject or not self.headers.get("Authorization"):
                    return self.out(401, {"code": "rest_not_logged_in", "message": "You are not currently logged in."})
                page = {"id": 1652, "title": {"raw": "Single frames"}, "link": wp.url + "/single-frames/",
                        "content": {"raw": wp.raw}}
                if path == "/wp-json/wp/v2/users/me":
                    return self.out(200, {"name": "Andrew", "capabilities": {"upload_files": True, "edit_posts": True}})
                if path == "/wp-json/wp/v2/categories":
                    return self.out(200, [{"id": 14, "name": "Stories", "count": 3}])
                if path == "/wp-json/wp/v2/posts" and method == "POST":
                    pid = 900 + len(wp.posts)
                    wp.posts[pid] = {**json.loads(body), "id": pid, "link": f"{wp.url}/?p={pid}", "date": "2026-12-12T10:00:00"}
                    return self.out(201, wp.posts[pid])
                if path == "/wp-json/wp/v2/posts":
                    return self.out(200, [{k: p[k] for k in ("id", "status", "link", "date")} for p in wp.posts.values()])
                if path == "/wp-json/wp/v2/pages" and method == "GET":
                    return self.out(200, [page])
                if path == "/wp-json/wp/v2/pages/1652" and method == "POST":
                    wp.raw = json.loads(body)["content"]
                    return self.out(200, page)
                if path == "/wp-json/wp/v2/media" and method == "POST":
                    name = unquote(re.search(r'filename="([^"]+)"', self.headers["Content-Disposition"]).group(1))
                    mid = 2000 + len(wp.media)
                    wp.media[mid] = {"id": mid, "source_url": f"{wp.url}/wp-content/uploads/{name}", "bytes": body,
                                     "media_details": {"sizes": {"large": {"source_url": f"{wp.url}/wp-content/uploads/"
                                                                           + name.replace(".jpg", "-1024x683.jpg")}}}}
                    return self.out(201, {k: v for k, v in wp.media[mid].items() if k != "bytes"})
                m = re.fullmatch(r"/wp-json/wp/v2/media/(\d+)", path)
                if m and method == "POST":
                    wp.media[int(m.group(1))].update(json.loads(body))
                    return self.out(200, {})
                self.out(404, {"code": "rest_no_route", "message": "No route"})

            def do_GET(self):
                self.handle_one("GET")

            def do_POST(self):
                self.handle_one("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
