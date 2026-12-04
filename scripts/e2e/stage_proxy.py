"""A stage reverse proxy like the prod vhost: /planningpoker/<x> -> http://127.0.0.1:<upstream>/<x> (HTTP and WebSocket). usage: stage_proxy.py LISTEN UPSTREAM"""
import sys, asyncio, aiohttp
from aiohttp import web
L, U = int(sys.argv[1]), int(sys.argv[2])
async def h(req):
    path = req.rel_url.raw_path_qs
    if path.startswith('/planningpoker'): path = path[len('/planningpoker'):] or '/'
    url = f'http://127.0.0.1:{U}{path}'
    hdr = {k: v for k, v in req.headers.items() if k.lower() not in ('host',)}
    hdr['Host'] = req.headers['Host']
    if req.headers.get('Upgrade', '').lower() == 'websocket':
        ws = web.WebSocketResponse(); await ws.prepare(req)
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(url.replace('http', 'ws', 1), headers={'Origin': req.headers.get('Origin', '')}) as up:
                async def a():
                    async for m in ws:
                        if m.type == aiohttp.WSMsgType.TEXT: await up.send_str(m.data)
                        elif m.type == aiohttp.WSMsgType.BINARY: await up.send_bytes(m.data)
                async def b():
                    async for m in up:
                        if m.type == aiohttp.WSMsgType.TEXT: await ws.send_str(m.data)
                        elif m.type == aiohttp.WSMsgType.BINARY: await ws.send_bytes(m.data)
                await asyncio.wait([asyncio.ensure_future(a()), asyncio.ensure_future(b())], return_when=asyncio.FIRST_COMPLETED)
        return ws
    async with aiohttp.ClientSession(auto_decompress=False) as s:
        async with s.request(req.method, url, headers=hdr, data=await req.read(), allow_redirects=False) as r:
            body = await r.read()
            out = {k: v for k, v in r.headers.items() if k.lower() not in ('transfer-encoding', 'connection', 'content-length')}
            return web.Response(status=r.status, body=body, headers=out)
app = web.Application(); app.router.add_route('*', '/{p:.*}', h)
web.run_app(app, host='127.0.0.1', port=L, print=None)
