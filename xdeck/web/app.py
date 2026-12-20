"""ボードの Web サーバー(aiohttp)の組み立て。"""
import ipaddress
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from ..config import DASHBOARD_LAN, ENT, FORTUNE, GALLERY_URL, PORT, PORT_ENT, PORT_ADULT, PORT_FORTUNE
from ..services import discord_link, status
from . import routes_accounts, routes_routine, routes_schedule, routes_works

STATIC_DIR = Path(__file__).parent / "static"


def favicon_svg() -> str:
    c1, c2 = ("#8a6cf0", "#4b2a9a") if FORTUNE else (("#ff8a5c", "#e0357a") if ENT else ("#4a82f2", "#1d4fd0"))  # アダルト=青 / エンタメ=オレンジ〜ピンク
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="100 100 824 824"><defs>'
            f'<linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{c1}"/>'
            f'<stop offset="1" stop-color="{c2}"/></linearGradient></defs>'
            '<rect x="100" y="100" width="824" height="824" rx="184" fill="url(#g)"/>'
            '<rect x="240" y="240" width="250" height="330" rx="44" fill="#fff"/>'
            '<rect x="534" y="240" width="250" height="196" rx="44" fill="#fff" fill-opacity=".92"/>'
            '<rect x="534" y="480" width="250" height="90" rx="40" fill="#fff" fill-opacity=".75"/>'
            '<rect x="240" y="614" width="544" height="170" rx="44" fill="#fff" fill-opacity=".6"/></svg>')


def page() -> str:
    """index.html のプレースホルダ(ボード名・ポート・現在のボード)を埋めて返す"""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace("__BN__", "(占い)" if FORTUNE else ("(エンタメ)" if ENT else "")).replace("__ENT__", "true" if ENT else "false").replace("__FORTUNE__", "true" if FORTUNE else "false")
    cur = 'aria-current="page"'
    return (html.replace("__P_A__", PORT_ADULT).replace("__P_E__", PORT_ENT)
            .replace("__P_U__", PORT_FORTUNE)
            .replace("__A_A__", "" if ENT or FORTUNE else cur).replace("__A_E__", cur if ENT else "")
            .replace("__A_U__", cur if FORTUNE else ""))


async def index(_):
    return web.Response(text=page(), content_type="text/html")


async def favicon(_):
    return web.Response(text=favicon_svg(), content_type="image/svg+xml")


async def api_discord(_):
    """サイドバーの「Discordを開く」の飛び先(Bot の接続前は空)"""
    return web.json_response({"url": discord_link.get_url()})


async def api_status(_):
    """右上の接続表示用: Discord Bot と Xdeck の接続状態"""
    return web.json_response({"discord": status.discord_state(), "xdeck": await status.xdeck_state()})


_TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def _ip(text: str):
    try:
        ip = ipaddress.ip_address(text.split("%")[0].strip("[]"))
    except ValueError:
        return None
    return ip.ipv4_mapped if getattr(ip, "ipv4_mapped", None) else ip


def lan_ok(addr: str) -> bool:
    """自分のPC・同じ Wi-Fi(家庭内のプライベートIP)・Tailscale のIPだけ True。インターネット上のIPは False"""
    ip = _ip(addr or "")
    if ip is None:
        return False
    if ip.is_loopback:
        return True
    if ip.version == 4:
        return ip in ipaddress.ip_network("10.0.0.0/8") or ip in ipaddress.ip_network("172.16.0.0/12") \
            or ip in ipaddress.ip_network("192.168.0.0/16") or ip in _TAILSCALE_V4
    return ip in _TAILSCALE_V6


def _host_ok_lan(req: web.Request) -> bool:
    """LAN 公開時の Host の確認(DNSリバインディング対策)。localhost・プライベート/Tailscale の IP・Tailscale の名前(*.ts.net)・*.local だけ"""
    sp = urlsplit("//" + req.host)
    host, port = sp.hostname or "", sp.port
    if port is not None and port != PORT:
        return False
    h = host.lower()
    return h == "localhost" or lan_ok(h) or h.endswith(".ts.net") or h.endswith(".local")


@web.middleware
async def _local_only(req: web.Request, handler):
    """ほかのサイトのページからボードを操作されないようにする(Host/Origin が自分のボードのときだけ通す)。
    DASHBOARD_LAN=1 のときは、同じ Wi-Fi と Tailscale のIPからの接続も通す(インターネットからは通さない)"""
    hosts = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
    if DASHBOARD_LAN:
        if not lan_ok(req.remote or ""):
            raise web.HTTPForbidden(text="forbidden client")
        if not _host_ok_lan(req):
            raise web.HTTPForbidden(text="forbidden host")
        hosts.add(req.host)
        # クリップボードへのコピーは、このPC上のブラウザからだけ(スマホから押すと、ミニPCのクリップボードが書き換わるため)
        if req.path.startswith(("/copytext/", "/copyurl/", "/copy/")) and not (_ip(req.remote or "") and _ip(req.remote).is_loopback):
            raise web.HTTPForbidden(text="このPC上でのみ使えます")
    elif req.host not in hosts:  # DNSリバインディング対策
        raise web.HTTPForbidden(text="forbidden host")
    origin = req.headers.get("Origin")
    if req.method not in ("GET", "HEAD") and origin and origin.removeprefix("http://") not in hosts:
        raise web.HTTPForbidden(text="forbidden origin")
    return await handler(req)


async def _no_stale_static(req: web.Request, resp: web.StreamResponse) -> None:
    """画面ファイル(css/js)を更新したあと、ブラウザに古い版を使わせない(毎回、更新の有無を確認させる)"""
    if req.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"


async def start_web() -> None:
    app = web.Application(middlewares=[_local_only])
    app.on_response_prepare.append(_no_stale_static)
    app.add_routes([web.get("/", index), web.get("/favicon.svg", favicon), web.get("/favicon.ico", favicon),
                    web.get("/api/discord", api_discord), web.get("/api/status", api_status)])
    app.add_routes(routes_works.routes)
    app.add_routes(routes_schedule.routes)
    app.add_routes(routes_routine.routes)
    app.add_routes(routes_accounts.routes)
    app.router.add_static("/static", STATIC_DIR)
    runner = web.AppRunner(app)
    await runner.setup()
    # コピー系は操作を伴うのでこのPC上からのみ受け付ける。DASHBOARD_LAN=1 のときだけ、全てのネットワークで待ち受ける
    # (接続元は上の _local_only で、同じ Wi-Fi と Tailscale のIPだけに絞る)
    await web.TCPSite(runner, "0.0.0.0" if DASHBOARD_LAN else "127.0.0.1", PORT).start()
    print(f"gallery: {GALLERY_URL}" + (" (同じWi-FiとTailscaleからも開けます)" if DASHBOARD_LAN else ""))
