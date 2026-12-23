"""A small website that exercises every inspector. Served on 127.0.0.1."""
from __future__ import annotations

import asyncio

from aiohttp import WSMsgType, web

PAGE = """<!doctype html><html lang="en"><head><title>Test page</title>
<link rel="stylesheet" href="/style.css"><style>.card { padding: 8px; color: rgb(1, 2, 3) }</style></head>
<body><h1 id="title" class="card" data-role="heading">Hello <em>DevTools</em></h1>
<ul id="list"><li>one</li><li>two</li><li>three</li></ul>
<img src="/pixel.png" alt=""><div id="host"></div>
<script>
  console.log('page ready', {answer: 42, nested: {list: [1, 2, 3]}});
  console.warn('careful'); console.error('bad thing');
  localStorage.setItem('theme', 'dark'); sessionStorage.setItem('step', '1');
  document.getElementById('host').attachShadow({mode: 'open'}).innerHTML = '<b>shadow</b>';
  window.db = new Promise(ok => { const r = indexedDB.open('shop', 1);
    r.onupgradeneeded = () => r.result.createObjectStore('items', {keyPath: 'id'}).put({id: 1, name: 'apple'});
    r.onsuccess = () => { r.result.close(); ok(true); }; });
  window.openSocket = () => new Promise(ok => { const s = new WebSocket('ws://' + location.host + '/socket');
    window.sock = s; s.onopen = () => { s.send('hello'); s.send(new Uint8Array([1, 2, 255])); };
    let n = 0; s.onmessage = () => { if (++n === 2) ok(n); }; });
</script></body></html>"""
PIXEL = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de0000000c49444154"
                      "08d763f8cfc000000301010018dd8db00000000049454e44ae426082")


def build() -> web.Application:
    async def page(_r):
        resp = web.Response(text=PAGE, content_type="text/html")
        resp.set_cookie("session", "s3cret", httponly=True)
        resp.set_cookie("lang", "en")
        return resp

    async def other(_r):
        return web.Response(text="<title>Second</title><p id=second>second page</p>", content_type="text/html")

    async def css(_r):
        return web.Response(text="h1 { color: green; margin: 4px }\n#title { font-weight: 700 }",
                            content_type="text/css")

    async def data(r):
        body = await r.text()
        return web.json_response({"ok": True, "got": body}, headers={"X-Test": "yes"})

    async def redirect(_r):
        raise web.HTTPFound("/data", headers={"X-Hop": "1"})

    async def slow(_r):
        await asyncio.sleep(3)
        return web.Response(text="late")

    async def missing(_r):
        raise web.HTTPNotFound(text="nope")

    async def pixel(_r):
        return web.Response(body=PIXEL, content_type="image/png")

    async def socket(r):
        ws = web.WebSocketResponse()
        await ws.prepare(r)
        async for m in ws:
            if m.type is WSMsgType.TEXT:
                await ws.send_str("echo:" + m.data)
            elif m.type is WSMsgType.BINARY:
                await ws.send_bytes(m.data)
        return ws

    app = web.Application()
    app.add_routes([web.get("/", page), web.get("/second", other), web.get("/style.css", css),
                    web.get("/pixel.png", pixel), web.get("/missing", missing),
                    web.route("*", "/data", data), web.get("/redirect", redirect),
                    web.get("/slow", slow), web.get("/socket", socket)])
    return app


if __name__ == "__main__":
    import sys
    web.run_app(build(), host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 20500)
