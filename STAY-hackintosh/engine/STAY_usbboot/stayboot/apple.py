"""Gets macOS from Apple straight onto the user's machine. STAY-hackintosh never hosts, mirrors, or ships any Apple files.

Protocol: Apple Internet Recovery (osrecovery.apple.com), as implemented by OpenCorePkg's macrecovery.py
(Copyright (c) 2019, vit9696, BSD-3-Clause; the chunklist format and Apple's EFI ROM public key below come from
it, see NOTICE.md). The recovery image goes on a FAT32 USB at com.apple.recovery.boot/ next to the EFI, the only
installer layout Windows can write without an HFS+ driver. Recovery then installs macOS from Apple over the network.

The image and chunklist come over plain HTTP (Apple's URLs), so the transport isn't trusted. The chunklist is
RSA-signed with Apple's EFI ROM key and every chunk of the image is sha256-checked against it while it streams.
An unsigned chunklist (signature method 2) is refused.

Not importing macrecovery.py because its run_query calls sys.exit(1) on any HTTP error (which kills a GUI) and
get_session returns Ellipsis if Apple's first Set-Cookie isn't session=. Here errors raise with the reason.

    python3 -m stayboot.apple probe [darwin-major ...]   # metadata + signed chunklist + chunk 0, no multi-GB download
    python3 -m stayboot.apple --selftest
"""
import hashlib
import http.client
import os
import random
import re
import string
import socket
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
from . import transport as tls
tls.install()   # downloads verify against the OS certificate store + certifi

TIMEOUT = 60  # seconds per request
MLB_ZERO = "00000000000000000"  # the generic MLB: Apple serves that board's newest recovery image
UA = "InternetRecovery/1.0"

# Darwin major -> (macOS name, board-id). The board-ids are the ones Dortania's install guide uses. The selftest
# checks each against boards.json from the pinned OpenCore release in case a board stops getting that OS.
TARGETS = {
    25: ("macOS 26 Tahoe", "Mac-CFF7D910A743CAAF"),
    24: ("macOS 15 Sequoia", "Mac-937A206F2EE63C01"),
    23: ("macOS 14 Sonoma", "Mac-827FAC58A8FDFA22"),
    22: ("macOS 13 Ventura", "Mac-4B682C642B45593E"),
    21: ("macOS 12 Monterey", "Mac-FFE5EF870D7BA81A"),
    20: ("macOS 11 Big Sur", "Mac-42FD25EABCABB274"),
    19: ("macOS 10.15 Catalina", "Mac-00BE6ED71E35EB86"),
    18: ("macOS 10.14 Mojave", "Mac-7BA5B2D9E42DDD94"),
    17: ("macOS 10.13 High Sierra", "Mac-7BA5B2D9E42DDD94"),
    # Older releases (experimental targets). Board-ids and board serials are the ones in OpenCore's own
    # macrecovery list (Utilities/macrecovery/recovery_urls.txt). Mac OS X 10.6 has no recovery image at Apple.
    16: ("macOS 10.12 Sierra", "Mac-77F17D7DA9285301"),
    15: ("OS X 10.11 El Capitan", "Mac-FFE5EF870D7BA81A"),
    14: ("OS X 10.10 Yosemite", "Mac-E43C1C25D4880AD6"),
    13: ("OS X 10.9 Mavericks", "Mac-F60DEB81FF30ACF6"),
    12: ("OS X 10.8 Mountain Lion", "Mac-7DF2A3B5E5D671ED"),
    11: ("Mac OS X 10.7 Lion", "Mac-2E6FAB96566FE58C"),
}
MAJOR = {25: "26", 24: "15", 23: "14", 22: "13", 21: "12", 20: "11", 19: "10.15", 18: "10.14", 17: "10.13",
         16: "10.12", 15: "10.11", 14: "10.10", 13: "10.9", 12: "10.8", 11: "10.7"}
# Before Catalina the generic MLB returns that board's newest OS, not the one asked for: Apple picks the image from a
# real board serial with os=default (Dortania's macrecovery commands). WAS missing: 18 High Sierra builds in two days
# (Maxwell/Pascal cards) stopped at "no recovery target for Darwin 17".
OLD_MLB = {18: "00000000000KXPG00", 17: "00000000000J80300", 16: "00000000000J0DX00", 15: "00000000000GQRX00",
           14: "00000000000GDVW00", 13: "00000000000FNN100", 12: "00000000000F65100", 11: "00000000000F25Y00"}

# From macrecovery.py (zhangyoufu, gist MCJack123/943eaca762730ca4b7ae460b731b68e7, 2021-10-08): Apple EFI ROM key 1.
APPLE_EFI_ROM_KEY_1 = int(
    "C3E748CAD9CD384329E10E25A91E43E1A762FF529ADE578C935BDDF9B13F2179D4855E6FC89E9E29CA12517D17DFA1EDCE0BEBF0EA7B461FFE"
    "61D94E2BDF72C196F89ACD3536B644064014DAE25A15DB6BB0852ECBD120916318D1CCDEA3C84C92ED743FC176D0BACA920D3FCF3158AFF731"
    "F88CE0623182A8ED67E650515F75745909F07D415F55FC15A35654D118C55A462D37A3ACDA08612F3F3F6571761EFCCBCC299AEE99B3A4FD62"
    "12CCFFF5EF37A2C334E871191F7E1C31960E010A54E86FA3F62E6D6905E1CD57732410A3EB0C6B4DEFDABE9F59BF1618758C751CD56CEF851D"
    "1C0EAA1C558E37AC108DA9089863D20E2E7E4BF475EC66FE6B3EFDCF", 16)
HEADER = struct.Struct("<4sIBBBxQQQ")
CHUNK = struct.Struct("<I32s")


class AppleError(RuntimeError):
    pass


# Write failures on 6 machines in one day were Apple's servers dropping a connection once: osrecovery answered
# "RemoteDisconnected", oscdn reset the chunklist request (WinError 10054), or the image stream ended mid-chunk. Each
# was a whole failed stick. Transient connection errors are retried; HTTP errors (a refused token, a 404) are not.
OSRECOVERY_HTTP = "http://osrecovery.apple.com/"
RECOVERY_NETWORK = (" - this network cuts the connection to Apple's recovery server. Turn off web/HTTPS scanning in your "
                    "antivirus, or connect through a phone hotspot or a VPN, and press Next")
# A 1.15 write log: oscdn answered 403 mid-download on a network where osrecovery also failed over HTTP, and the
# stop showed only the bare 403 - not whether a fresh token had been tried, nor what to change.
CDN_REFUSED = (" Apple's download server refused this network. Connect through a phone hotspot or a VPN, or turn off "
               "web/HTTPS scanning in your antivirus, and press Next")
OPEN_TRIES = 6  # WAS 4: osrecovery answered 502 and timed out past 4 tries on 1.7 (10-10); 6 tries back off ~2 min in all
FORBIDDEN_TRIES = 3
# drops in a row with no new chunk verified. WAS 8 for the whole image: 78 writes in two days failed "after 8 resumed
# connections" while every resume was still making progress, on networks that drop a long stream every few minutes.
RESUMES = 8
RESUMES_TOTAL = 400
# After a network cuts the first stream, every later request asks for at most this many bytes. 1.3.0 logs (14 machines,
# 10-09): the first connection delivered exactly 1 MiB, then every resumed "bytes=N-" request (the ~887 MB rest of the
# image) delivered 0 bytes - a middlebox resetting large HTTP responses. Apple's CDN serves small ranges fine (measured
# 10-09: 206, byte-identical), so small windows get under the cap. Every chunk is still checked against the signed list.
WINDOW = 512 * 1024
# Once windowed, a network may hand out nothing for minutes before letting windows through again (1.5.0 logs 10-10: one
# write reached 8 MiB after 19 resumes, others gave up "after 9 resumed connections, 8 in a row with no progress" about
# 2.5 minutes in). In windowed mode allow this many empty connections in a row, backing off up to WINDOW_MAX_DELAY s each
# (about 15 minutes in all), and every REFRESH_EVERY empty connections ask osrecovery for a fresh image URL and token.
RESUMES_WINDOWED = 20
WINDOW_MAX_DELAY = 60
REFRESH_EVERY = 4


# 2.6.6 write logs, measured 11-02 over the raw uploads of 10-31..11-02 (780 write logs): 328 stops were
# "HTTP Error 406: Not Acceptable" from oscdn and 11 were "HTTP Error 405: Method Not Allowed" from
# osrecovery, and 333 of those 339 landed inside ONE UTC hour across six app
# versions back to 1.10.0, with zero in the other 61 hours of the window. That is Apple's side failing for
# an hour, not a per-network fault and not a per-version one - but 406, 405, 408 and 429 were all outside
# this test, so each was a single request with no back-off and no reroute, and 323 of the 328 had already
# erased the user's stick. A status Apple's own servers hand out for an hour is retried like a 5xx.
RETRY_STATUS = (405, 406, 408, 425, 429, 500, 502, 503, 504)


def _transient(e):
    if isinstance(e, urllib.error.HTTPError):
        return e.code in RETRY_STATUS
    return isinstance(e, (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError, socket.timeout))


# Public DNS-over-HTTPS resolvers, tried in order. Alibaba's answers inside China, where the others may not.
DOH = ("https://dns.google/resolve?name={}&type=A", "https://cloudflare-dns.com/dns-query?name={}&type=A",
       "https://dns.alidns.com/resolve?name={}&type=1", "https://doh.pub/dns-query?name={}&type=A")
# Apple's China download CDN is reached via this CNAME. On 12-16 an alidns/OS lookup of oscdn.apple.com
# was poisoned to 218.10.9.132 (ks-cdn.com / ksyuncdn.com) - a cache that serves only the first 1 MiB then
# sends empty 206 bodies. Resolving the CNAME target directly returned the genuine Apple edges from EVERY
# resolver, including alidns. It is only used as an ADDITIONAL source of IP candidates; Host/path/token stay
# Apple's and every byte is still checked against the signed chunklist.
CDN_CNAME = "appledownload.qtlcdn.com"
_doh_cache = {}


def _doh(host, fetch=None):
    """An IPv4 address for host from DNS-over-HTTPS, or None. The download still comes from Apple's own server."""
    if host in _doh_cache:
        return _doh_cache[host]
    import json  # noqa: PLC0415
    for tmpl in DOH:
        try:
            if fetch:
                body = fetch(tmpl.format(host))
            else:
                req = urllib.request.Request(tmpl.format(host), headers={"Accept": "application/dns-json", "User-Agent": UA})
                with urllib.request.urlopen(req, timeout=15) as r:
                    body = r.read(65536)
            for a in json.loads(body).get("Answer") or []:
                ip = str(a.get("data", ""))
                if a.get("type") == 1 and ip.count(".") == 3 and all(p.isdigit() and int(p) < 256 for p in ip.split(".")):
                    _doh_cache[host] = ip
                    return ip
        except Exception:  # noqa: BLE001 - the next resolver is tried; None means none answered
            continue
    return None


def _dns_failure(e):
    """The network could not reach the host by name or the connection was refused/reset before HTTP started."""
    r = getattr(e, "reason", e)
    return isinstance(r, (socket.gaierror, ConnectionRefusedError, ConnectionResetError))


def _open(url, headers, data=None, sleep=None, doh=None, timeout=TIMEOUT):
    # Write logs 10-10 (1.6-1.9): osrecovery.apple.com failed with getaddrinfo 11001, WinError 10061 (refused) and 10054
    # (reset) on networks whose DNS is broken or poisoned. Apple's recovery service and its CDN speak plain HTTP, so the
    # same request goes to the address DNS-over-HTTPS gives, with the real Host header; the image is still Apple's and is
    # still checked chunk by chunk against Apple's signed chunklist.
    req = urllib.request.Request(url, headers={"Connection": "close", "User-Agent": UA, **headers}, data=data)
    rerouted = secured = by_name_again = False
    by_name = req
    # +3: each reroute (HTTPS, DNS-over-HTTPS, back to the name) happens at most once and gets its own try. WAS
    # range(OPEN_TRIES): a reroute on the last try ended the loop and _open returned None ("'NoneType' object has no
    # attribute 'headers'", NM-SMXYWG2M). Back-off retries are still limited by OPEN_TRIES below.
    for attempt in range(OPEN_TRIES + 3):
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except Exception as e:  # keep the URL so the UI can show what failed
            # Write logs from 1.13 (two) and 1.15: every oscdn request sent to the DNS-over-HTTPS address answered
            # "HTTP Error 400: Bad Request" on that network, while the same three edge addresses served the file with the
            # same headers from elsewhere (measured 10-14, 200 OK each). Something on the network rejects a request
            # addressed by IP. In the 1.15 log DNS had worked for 99% of the image and failed once, so the name is asked
            # again before stopping.
            if (rerouted and not by_name_again and isinstance(e, urllib.error.HTTPError) and e.code == 400):
                by_name_again = True
                print("(the DNS-over-HTTPS address was refused on this network; asking by name again)", flush=True)
                req = by_name
                (sleep or time.sleep)(2)
                continue
            # 1.13 write logs 10-11: one PC got "HTTP Error 502: Bad Gateway" from http://osrecovery.apple.com/ six times
            # in 17 minutes while Apple answered 200 everywhere else: a proxy on that network breaks plain HTTP. osrecovery
            # also answers over HTTPS (measured 10-11: session, RecoveryImage and an HTTPS session cookie on HTTP all work),
            # which such a proxy cannot touch. oscdn has no valid HTTPS certificate, so the image itself stays on HTTP and
            # is checked against Apple's signed chunklist as before. A DNS failure keeps the DNS-over-HTTPS route below.
            # 2.6.3 write logs 10-28 (11 PCs): "HTTP Error 400: Bad Request" from osrecovery itself, the bare GET of
            # http://osrecovery.apple.com/ among them, which Apple answers 200 everywhere else. A 400 there comes from
            # something on the network rewriting plain HTTP, the same as its 403.
            # 405 and 406 join 400 and 403 here: osrecovery answered "Method Not Allowed" to the
            # RecoveryImage POST on 11 machines, and HTTPS is the one route a proxy rewriting plain HTTP
            # cannot touch. It costs one request and is the same reroute 400 already got.
            recovery_http_refused = isinstance(e, urllib.error.HTTPError) and e.code in (400, 403, 405, 406)
            if (not (secured or rerouted) and url.startswith(OSRECOVERY_HTTP)
                    and (_transient(e) or recovery_http_refused) and not _dns_failure(e)):
                secured = True
                print("(osrecovery.apple.com failed over HTTP on this network; asking it over HTTPS)", flush=True)
                req = urllib.request.Request("https://" + url[len("http://"):],
                                             headers={"Connection": "close", "User-Agent": UA, **headers}, data=data)
                continue
            # The image CDN has no HTTPS to fall back to. 1.14.2 write logs: oscdn answered "502 Bad Gateway" on every
            # try - the edge server (or a proxy in front of it) this network's DNS picked. After two 5xx in a row the
            # request goes to the address DNS-over-HTTPS gives, a different edge; Apple's signed chunklist still checks it.
            # 406 is in this set for the 11-01 09:00 hour: oscdn answered "Not Acceptable" to 328 chunklist
            # requests, which is an answer from one edge and not a broken connection, so another edge is
            # exactly what is worth trying. Apple's signed chunklist still checks whatever any edge serves.
            edge_5xx = (isinstance(e, urllib.error.HTTPError) and e.code in (406, 502, 503, 504) and attempt >= 1
                        and not url.startswith(OSRECOVERY_HTTP))
            if not rerouted and not secured and url.startswith("http://") and (_dns_failure(e) or edge_5xx):
                host = urlparse(url).hostname
                ip = (doh or _doh)(host)
                if ip:
                    rerouted = True
                    why = "answered %s" % e.code if edge_5xx else "could not be reached through this network's DNS"
                    print(f"({host} {why}; using {ip} from DNS-over-HTTPS)", flush=True)
                    req = urllib.request.Request(url.replace("//" + host, "//" + ip, 1),
                                                 headers={"Connection": "close", "User-Agent": UA, **headers, "Host": host}, data=data)
                    continue
            if attempt + 1 < OPEN_TRIES and _transient(e):
                (sleep or time.sleep)(2 ** (attempt + 1))
                continue
            # Eight write logs ended here with osrecovery cut off over HTTP and then over HTTPS too ("SSL:
            # UNEXPECTED_EOF_WHILE_READING" on every try): something between the PC and Apple drops both, and the bare
            # error left the user nothing to do.
            # A retried 4xx is Apple ANSWERING, so it does not take the "this network cuts the connection"
            # wording below: 9 of the 11 "HTTP Error 405" stops were in the same Apple-side hour as the 406s.
            answered_4xx = isinstance(e, urllib.error.HTTPError) and e.code in RETRY_STATUS and e.code < 500
            advice = RECOVERY_NETWORK if urlparse(url).hostname == "osrecovery.apple.com" and not answered_4xx and (_transient(e) or (isinstance(e, urllib.error.HTTPError) and e.code == 400)) else ""
            # 2.0.2 write logs 10-15 (3 PCs): oscdn reset the chunklist request on every try, at the DNS-over-HTTPS edge
            # too (WinError 10054), and the stop said only "ConnectionResetError" with nothing to do about it.
            # An HTTP status is an ANSWER, not a cut connection, and must not be described as one. 328 stops
            # in the 11-01 09:00 hour read "HTTP Error 406: Not Acceptable" and a bare URL: nothing told the
            # user that STAY-hackintosh had tried for two minutes, that their stick was untouched, or that waiting is
            # the thing to do. Apple's own servers answered this way to every version at once, so the advice
            # is to wait and try again - not to go hunting through an antivirus that was never the cause.
            if not advice and answered_4xx:
                advice = (f" - Apple's download server answered {e.code} to every try over about two minutes. This is "
                          "usually Apple's side, and it passes: wait a few minutes and press Next again. Nothing on "
                          "this PC and nothing on the USB stick was changed. If it keeps answering the same way, "
                          "connect through a phone hotspot or a VPN, or turn off web/HTTPS scanning in your antivirus.")
            if not advice and _transient(e):
                advice = (" - this network keeps cutting the connection to Apple's download server. Turn off web/HTTPS "
                          "scanning in your antivirus, or connect through a phone hotspot or a VPN, and press Next again.")
            if by_name_again:
                advice = (" - this network's DNS could not find Apple's download server and the network refused it by "
                          "address too. Connect through another network or a VPN (or a phone hotspot) and press Next again.")
            # 1.15 write log: oscdn answered 502 by name, then 502 again at the DNS-over-HTTPS address - two different
            # edge servers failing the same way points at a proxy or web scanner on this network, and the bare
            # "Bad Gateway" told the user nothing to do.
            elif rerouted and isinstance(e, urllib.error.HTTPError) and e.code in (502, 503, 504):
                advice = (f" - two different Apple download servers answered {e.code} through this network, so something "
                          "on the way (a proxy, or web/HTTP scanning in an antivirus) is breaking the download. Turn that "
                          "scanning off, or connect through a phone hotspot or a VPN, and press Next again.")
            raise AppleError(f"{url}: {type(e).__name__}: {e}{advice}") from e
    raise AppleError(f"{url}: no answer after {OPEN_TRIES + 3} tries")  # never return None to a caller


def _hex(n):
    return "".join(random.choices(string.hexdigits[:16].upper(), k=n))


def session():
    r = _open("http://osrecovery.apple.com/", {"Host": "osrecovery.apple.com"})
    for k, v in r.headers.items():
        if k.lower() == "set-cookie":
            for c in v.split("; "):
                if c.startswith("session="):
                    return c
    raise AppleError(f"osrecovery gave no session cookie (headers: {dict(r.headers)})")


def image_info(darwin_major, sess=None):
    """Asks Apple which recovery image serves this macOS. Returns URLs + tokens; downloads nothing."""
    if darwin_major not in TARGETS:
        raise AppleError(f"no recovery target for Darwin {darwin_major}")
    name, board = TARGETS[darwin_major]
    old = darwin_major in OLD_MLB
    # 403 here is osrecovery refusing that one session (23 Sequoia writes in two days, while 108 others passed):
    # ask again with a new session and new client ids before giving up
    for attempt in range(FORBIDDEN_TRIES):
        post = {"cid": _hex(16), "sn": OLD_MLB.get(darwin_major, MLB_ZERO), "bid": board, "k": _hex(64), "fg": _hex(64),
                "os": "default" if old else "latest"}
        try:
            r = _open("http://osrecovery.apple.com/InstallationPayload/RecoveryImage",
                      {"Host": "osrecovery.apple.com", "Cookie": (sess if attempt == 0 and sess else session()),
                       "Content-Type": "text/plain"},
                      "\n".join(f"{k}={v}" for k, v in post.items()).encode())
            break
        except AppleError as e:
            if "HTTP Error 403" not in str(e) or attempt + 1 == FORBIDDEN_TRIES:
                raise
            time.sleep(3 * (attempt + 1))
    info = dict(l.split(": ", 1) for l in r.read().decode().splitlines() if ": " in l)
    missing = [k for k in ("AP", "AU", "AH", "AT", "CU", "CH", "CT") if k not in info]
    if missing:
        raise AppleError(f"Apple's answer for {board} lacks {missing}")
    return {"name": name, "board": board, "product": info["AP"], "image_url": info["AU"], "image_token": info["AT"],
            "chunklist_url": info["CU"], "chunklist_token": info["CT"]}


def _asset(url, token, extra=None, timeout=TIMEOUT):
    return _open(url, {"Host": urlparse(url).hostname, "Cookie": "AssetToken=" + token, **(extra or {})},
                 timeout=timeout)


def _doh_ips(host, fetch=None, refresh=False):
    """Every IPv4 edge for host, merged from ALL resolvers plus the OS resolver, deduplicated.

    2.7.0 write log (12-16): oscdn.apple.com resolved to ONE address 218.10.9.132, a caching proxy
    (X-Cache: HIT KS-CLOUD) that keeps only the first 1 MiB of the image and answers every later range
    with an empty 206. The old code broke after the FIRST resolver that answered and cached the result
    forever, so download() rotated between [by-name, that one bad IP] - both the same node - for 20
    connections and stopped at 0% while the header X-Responding-Server never changed. Measured 12-16:
    the same host returned 218.60.173.166 / 220.194.76.155 / 125.38.4.104 from the OS resolver, and a
    range past 1 MiB came back with 65536 real bytes from each. Merging every source is what gives
    download() a node that is not the bad cache. refresh=True clears the cached list after a stalled
    round, because these DNS answers rotate and a node that was bad minutes ago may be healthy now."""
    key = "ips:" + host
    if not refresh and key in _doh_cache:
        return _doh_cache[key]
    import json as _json  # noqa: PLC0415
    out = []

    def add(ip):
        ip = str(ip or "")
        if (ip.count(".") == 3 and all(p.isdigit() and int(p) < 256 for p in ip.split("."))
                and ip not in out):
            out.append(ip)

    def from_resolvers(name):
        # Every resolver, not just the first that answers: 12-16 alidns gave one bad node while doh.pub
        # gave three good ones. Alibaba answers China; doh.pub (Tencent) is the second China resolver.
        for tmpl in (DOH[3], DOH[2], DOH[0], DOH[1]):
            try:
                if fetch:
                    body = fetch(tmpl.format(name))
                else:
                    req = urllib.request.Request(tmpl.format(name),
                                                 headers={"Accept": "application/dns-json", "User-Agent": UA})
                    with urllib.request.urlopen(req, timeout=8) as r:
                        body = r.read(65536)
                for a in _json.loads(body).get("Answer") or []:
                    if a.get("type") == 1:
                        add(a.get("data"))
            except Exception:  # noqa: BLE001 - next resolver still contributes its own answers
                continue

    from_resolvers(host)
    # The OS resolver is a separate source: 12-16 it sometimes returned three working edges while alidns
    # returned one bad node. getaddrinfo is local and cheap, so include it unconditionally.
    try:
        import socket as _socket  # noqa: PLC0415
        for res in _socket.getaddrinfo(host, 80):
            add(res[4][0])
    except Exception:  # noqa: BLE001 - DoH answers alone may still be enough
        pass
    # Strongest source: resolve Apple's real China CDN CNAME. 12-16 the host itself was poisoned to the
    # 1 MiB KS-CLOUD cache on alidns AND the OS resolver, but this CNAME returned the genuine Apple edges
    # from every resolver (alidns included). Resolving it by name is safe: the Host header, path, token and
    # signed-chunklist checks are unchanged; these are only candidate IPs to connect to.
    if host.startswith("oscdn"):
        from_resolvers(CDN_CNAME)
        try:
            import socket as _socket  # noqa: PLC0415
            for res in _socket.getaddrinfo(CDN_CNAME, 80):
                add(res[4][0])
        except Exception:  # noqa: BLE001
            pass
    _doh_cache[key] = out
    return out


def _asset_via(url, token, ip, extra=None, timeout=TIMEOUT):
    """Like _asset(), but connect to `ip` while keeping Apple's Host header and path.

    Used when the network's DNS/transparent proxy serves an empty body: a direct connection to a genuine edge IP
    bypasses that cache. The AssetToken cookie, Host and every byte check are unchanged."""
    host = urlparse(url).hostname
    ip_url = url.replace("//" + host + "/", "//" + ip + "/", 1)
    headers = {"Host": host, "Cookie": "AssetToken=" + token, **(extra or {})}
    return _open(ip_url, headers, timeout=timeout)


# A mainland caching proxy (X-Cache: KS-CLOUD, 218.10.9.132 on 12-16) answers a big range with a correct
# 206 + Content-Length header but an EMPTY body, so a successful open proves nothing: the header lies. The
# proxy keeps only the first ~1 MiB of the image - that is why preflight (bytes=0-65535) passes and the stick
# is erased, then the real download stalls at 1 MiB. A node that can serve a byte PAST that prefix can serve
# the whole image, so test-read one byte there before trusting any node. Verified 12-16: the bad IP returned
# 0 bytes for bytes=1048576-1114111 while three other edges returned all 65536.
PROBE_OFFSET = 2 * 1024 * 1024   # past the ~1 MiB cached prefix; a healthy edge serves it, the bad cache sends nothing
PROBE_TIMEOUT = 12               # a dead/empty node must be rejected fast, not after the full 60 s TIMEOUT


def _node_works(info, ip, offset=PROBE_OFFSET, want=4096):
    """True only if connecting via `ip` really delivers bytes at `offset` (past the cached prefix).

    `ip` is an IPv4 edge, or None for the ordinary by-name connection. Never trust a 206 header: read the
    body. A cache that answers 206 + Content-Length with an empty/short body, a reset, or a timeout fails.
    The bytes are discarded; the signed chunklist still guards every byte of the real download."""
    url = info["image_url"]
    token = info["image_token"]
    rng = f"bytes={offset}-{offset + want - 1}"
    try:
        r = (_asset(url, token, {"Range": rng}, timeout=PROBE_TIMEOUT) if ip is None
             else _asset_via(url, token, ip, {"Range": rng}, timeout=PROBE_TIMEOUT))
        try:
            if getattr(r, "status", None) != 206:
                return False
            # 12-16 verification: a healthy Apple edge returned only 2152 of a requested 4096 bytes on one
            # connection (normal short read - the download loop resumes the rest). The bad KS-CLOUD cache
            # returns exactly ZERO. Requiring a full read mis-rejects healthy nodes, so accept any real byte.
            return len(r.read(want)) > 0
        finally:
            r.close()
    except Exception:  # noqa: BLE001 - any failure (empty body, reset, timeout) means this node is unusable now
        return False


def _pick_nodes(info, offset=PROBE_OFFSET, refresh=False):
    """Ordered, de-duplicated candidate edges with the ones that actually serve bytes first.

    Returns (good, all): `good` are nodes that passed the test read at `offset`; `all` is the full candidate
    list (by-name first) so download() still has something to try if every probe fails (a network can be
    briefly slow during probing yet fine for the real stream)."""
    host = urlparse(info["image_url"]).hostname
    all_nodes = [None] + _doh_ips(host, refresh=refresh)   # None = by-name; then every resolver's A records
    seen, ordered = set(), []
    for ip in all_nodes:
        key = ip or host
        if key not in seen:
            seen.add(key)
            ordered.append(ip)
    good = [ip for ip in ordered if _node_works(info, ip, offset)]
    return good, ordered


def parse_chunklist(data):
    """Signed chunklist bytes -> [(size, sha256)]. Raises unless Apple's EFI ROM key signed exactly these bytes."""
    if len(data) < HEADER.size:
        raise AppleError("chunklist truncated")
    magic, hsize, ver, cmethod, smethod, count, coff, soff = HEADER.unpack_from(data)
    if (magic, hsize, ver, cmethod, coff) != (b"CNKL", HEADER.size, 1, 1, HEADER.size) or count <= 0 \
            or soff != coff + CHUNK.size * count:
        raise AppleError(f"not an Apple chunklist (magic={magic!r} version={ver} chunks={count})")
    if smethod != 1:
        # method 2 is a bare sha256 anyone can compute: it proves nothing about who made the image
        raise AppleError(f"chunklist signature method {smethod} is not Apple-signed - refused")
    body = data[:soff]
    sig = data[soff:]
    if len(sig) != 256:
        raise AppleError(f"chunklist signature is {len(sig)} bytes, want 256")
    digest = hashlib.sha256(body).digest()
    want = int("1" + "f" * 404 + "003031300d060960864801650304020105000420" + "0" * 64, 16) | int.from_bytes(digest, "big")
    if pow(int.from_bytes(sig, "little"), 0x10001, APPLE_EFI_ROM_KEY_1) != want:
        raise AppleError("chunklist signature does not verify against Apple's EFI ROM key - refused")
    return [CHUNK.unpack_from(data, coff + i * CHUNK.size) for i in range(count)]


def unwrap_chunklist(data, limit=1 << 20):
    """A chunklist some networks deliver gzip-compressed although STAY-hackintosh asks for none (eight 1.14.7 write logs:
    "not an Apple chunklist (magic=b'\\x1f\\x8b\\x08\\x00' ...)"). Unpacked here, up to 1 MB; parse_chunklist still
    refuses anything Apple did not sign, so this cannot let another file through."""
    if data[:2] != b"\x1f\x8b":
        return data
    import zlib  # noqa: PLC0415
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = d.decompress(data, limit)
    if d.unconsumed_tail:
        raise AppleError("compressed chunklist unpacks to more than 1 MB - refused")
    return out


def fetch_chunklist(info):
    # 2.6.5 write logs NM-M4GJC038, NM-P2K5TB61, NM-1W7TC6BA (one PC, 10-31): oscdn answered 403 to the chunklist and the
    # stop was the bare "HTTP Error 403: Forbidden" - the image request already gets one fresh token on a 403, the
    # chunklist did not, and the stop said nothing about what to change.
    fetch = lambda: _asset(info["chunklist_url"], info["chunklist_token"])  # noqa: E731
    try:
        r = fetch()
    except AppleError as e:
        if "HTTP Error 403" not in str(e):
            raise
        r = _after_403(info, e, fetch, key="chunklist_token")
    return _not_a_web_page(unwrap_chunklist(r.read()))


def _not_a_web_page(data):
    """A chunklist that is an HTML page was not sent by Apple: 2.6.5 write log NM-M3T3QXFK stopped on "not an Apple
    chunklist (magic=b'<!DO' ...)", which named neither the page nor what to do. A network that answers plain HTTP with
    its own page (a hotel or school sign-in page, a web filter, a proxy login) does that. The page title is shown so the
    user and the report can tell which; parse_chunklist would refuse it anyway."""
    head = data[:4096].lstrip().lower()
    if not (head.startswith(b"<!doctype html") or head.startswith(b"<html")):
        return data
    m = re.search(rb"<title[^>]*>([^<]{0,120})", data[:65536], re.I)
    title = m.group(1).decode("utf-8", "replace").strip() if m else ""
    raise AppleError("this network answered Apple's download server with its own web page"
                     + (f' ("{title}")' if title else "") + " instead of the file - a sign-in page (hotel, school, "
                     "office Wi-Fi), a web filter or a proxy. Open any http:// site in a browser and sign in, or connect "
                     "through a phone hotspot or a VPN, and press Next")


PREFLIGHT_BYTES = 64 * 1024  # enough to prove the CDN serves a range of the image; not a download


def _gave_up(e, resumes, stalled, got, total, seconds, trail):
    """The stop after the resumes run out, worded from what was observed rather than from a guess.

    WAS: "Something on this network cuts Apple's download: turn off web/HTTP scanning in your antivirus,
    or connect through a phone hotspot or a VPN, and press Next." That asserted the cause, and the
    measurement of 11-02 (the 100 resume give-ups in the raw write logs of 10-31..11-02) says we do not
    know it. In those logs the connections that delivered nothing were not cut at all: 343 of them
    answered a well-formed HTTP 206 with Content-Length exactly 524288 - the window STAY-hackintosh asked for - and
    then sent no body. A scanner cutting a stream does not answer 206 and promise a length first. Server
    was nginx on 48 of the 49 machines that recorded it and dlb/1.0.2 on one, and Via was absent on all
    343, so nothing in front announced itself either. Whether that is Apple's own edge or an interposer
    cannot be told from these logs, because no log has ever recorded who answers a download that WORKS -
    which _answered_by now fixes.

    So this says what happened, offers both routes without claiming which applies, and - because the
    stick is erased by the time the image is being fetched - says plainly what state it is in. The
    thresholds are NOT changed: all 100 give-ups stopped at exactly 20 stalled connections, but every one
    of those logs is a FAILURE, so they cannot show how often 20 would have recovered. The code's own
    history records a write that reached 8 MiB after 19 resumes, which is why the limit is 20 and not 8."""
    pct = got * 100 // total if total else 0
    return (f"{e} (after {resumes} resumed connections, {stalled} in a row that delivered no data, "
            f"over {seconds / 60:.0f} minutes, at {pct}% of the download). The download server kept "
            f"accepting the request and then sending nothing. That is either something between this PC "
            f"and Apple, or Apple's own download server: STAY-hackintosh cannot tell which from here, so try the "
            f"cheaper fix first. Turn off web/HTTP scanning in your antivirus and press Next again; if it "
            f"stops here again, try a phone hotspot or a VPN; if it still stops, Apple is likely busy - "
            f"wait an hour and press Next again. If no network here gets through, download the recovery "
            f"image on any other computer (macrecovery from OpenCorePkg makes BaseSystem.dmg and "
            f"BaseSystem.chunklist), copy that folder to this PC and choose \"Use a macOS recovery image I "
            f"downloaded\": STAY-hackintosh checks every part of it against Apple's signed chunklist, so it needs no "
            f"download here. The USB stick was erased and is not a working installer "
            f"yet, so leave it plugged in and press Next rather than reusing it elsewhere. Nothing else on "
            f"this PC was changed. Last connections: {'; '.join(trail)}")


def _answered_by(r):
    """Which server answered, for the log. Never raises and never carries a URL, a token or a cookie: only
    the headers that say who is on the other end."""
    try:
        h = getattr(r, "headers", None)
        if h is None:
            return "the download server sent no headers to identify itself"
        got = [f"{k}={str(h.get(k))[:60]}" for k in ("Server", "Via", "X-Cache", "X-Responding-Server")
               if h.get(k) is not None]
        # Deliberately not "Apple's server": whether it is Apple's edge or something in front of it is the
        # very thing these lines exist to settle, so the log states what answered and claims nothing.
        return "the download server answered: " + (", ".join(got) or "it named itself in no header")
    except Exception:  # noqa: BLE001 - a description only; nothing downstream depends on it
        return "the download server could not be identified"


def preflight(info):
    """Proves Apple will serve this download BEFORE anything is erased: the signed chunklist, verified, and a
    small range of the image itself. Returns the chunklist bytes, which download() then reuses rather than
    asking twice.

    Why this exists, measured 11-02 over the raw write logs of 10-31..11-02: of 328 stops that read
    "HTTP Error 406: Not Acceptable" from oscdn, 323 came AFTER "OK erased the stick and made one FAT32
    partition". The chunklist is about a megabyte and is the first thing the download asks for, so every one
    of those users lost whatever was on their stick to learn that Apple would not serve them. Asking first
    costs one small request and turns that into a stop that changed nothing.

    It is not a guarantee: a download that starts can still be cut later, and that is still handled where it
    happens. This only moves the failure that was ALREADY certain before the erase to before the erase."""
    cl = fetch_chunklist(info)
    chunks = parse_chunklist(cl)          # raises unless Apple's EFI ROM key signed exactly these bytes
    total = sum(s for s, _ in chunks)
    want = min(PREFLIGHT_BYTES, chunks[0][0])
    r = _asset(info["image_url"], info["image_token"], {"Range": f"bytes=0-{want - 1}"})
    try:
        got = len(_read_exact(r, want))
    finally:
        r.close()
    info["chunklist_bytes"] = cl
    return {"chunklist": cl, "chunks": len(chunks), "bytes": total, "sampled": got}


def download(info, usb_root, progress=None):
    """Streams the recovery image into <usb_root>/com.apple.recovery.boot/, checking every chunk as it arrives.
    Writes to .part files and only renames them after the last chunk checks out, so a half image never looks done."""
    dest = os.path.join(usb_root, "com.apple.recovery.boot")
    os.makedirs(dest, exist_ok=True)
    # preflight() already fetched and verified this before the stick was erased; asking oscdn for it a second
    # time is one more chance for an edge to refuse after the disk is already gone.
    cl = info.get("chunklist_bytes") or fetch_chunklist(info)
    chunks = parse_chunklist(cl)
    total = sum(s for s, _ in chunks)
    img = os.path.join(dest, os.path.basename(urlparse(info["image_url"]).path))
    cnk = os.path.splitext(img)[0] + ".chunklist"
    done = 0
    resumes = stalled = 0
    window = 0       # 0 = ask for the rest of the image; WINDOW once the network has cut a stream
    conn_start = 0   # image offset where the current connection started
    # Mainland networks sometimes point oscdn.apple.com at a caching proxy (X-Cache: HIT KS-CLOUD) that answers
    # 206 with correct headers but an EMPTY body past its ~1 MiB cached prefix. Retrying the same node never helps.
    # 2.7.0 (12-16): the old code rotated between [by-name, one bad IP] because its resolver list held only one IP,
    # and it trusted the 206 header - so it burned 20 empty connections at 0% while X-Responding-Server never
    # changed. Now test-read a byte PAST the cached prefix on every candidate edge first and only use nodes that
    # really deliver. Every chunk is still checked against Apple's signed chunklist.
    probe_off = min(PROBE_OFFSET, max(0, total - 4096))
    good, nodes = _pick_nodes(info, probe_off)
    if good:
        # Put non-bad nodes first, starting with the healthy by-name route if it passed.
        nodes = good + [n for n in nodes if n not in good]
    node_i = 0
    if good:
        print(f"(checked {len(nodes)} Apple CDN node(s): {len(good)} can serve the image; starting with "
              f"{'the direct route' if good[0] is None else good[0]})", flush=True)
    # What each connection did, for the STOP line. 1.9.0 logs (10-10, 15 writes): "stream ended at 1048576 ... 20 in a row
    # with no progress" reported only the first drop, so nobody could tell whether the resumes got empty 206s, resets
    # or refusals.
    trail, t0 = [], time.monotonic()
    def note(s):
        trail.append(f"{time.monotonic() - t0:.0f}s {s}")
        del trail[1:-7]  # the first cut (how much one full stream got) plus the last seven
    first_ip = nodes[0] if nodes else None
    def open_image():
        # Start on a node the probe proved serves bytes past the cached prefix. A by-name route (None) that
        # failed the probe is never tried first; only if every probe failed do we fall back to by-name.
        if first_ip is None:
            return _asset(info["image_url"], info["image_token"])
        return _asset_via(info["image_url"], info["image_token"], first_ip)
    try:
        r = open_image()
    except AppleError as e:
        # A 1.15 write log: "HTTP Error 403: Forbidden" on the very first image request, before any byte. The
        # resume path already swaps in a fresh URL and token on a 403; the first request now does the same, once.
        if "HTTP Error 403" not in str(e):
            raise
        r = _after_403(info, e, open_image)
    # Who answered the connection that WORKED. Measured 11-02 over the 100 resume give-ups in the raw write
    # logs of 10-31..11-02: 49 of them recorded the headers of an empty answer (Server nginx on 48 machines,
    # dlb/1.0.2 on 1) and 51 recorded nothing - but NO log, failed or successful, has ever recorded who
    # answers a download that works. Without that baseline it cannot be said whether "nginx" is Apple's own
    # edge or something between the PC and Apple, so the stop below must not claim either. One line here
    # makes the next support cycle able to tell them apart.
    print("OK " + _answered_by(r), flush=True)
    # WAS: fh was first bound inside the with, so a stick that refused the file made the finally raise
    # UnboundLocalError and hid the real error (1.9.0 write log, 10-10)
    fh = None
    try:
        with _open_part(img + ".part", dest) as fh:
            for i, (size, sha) in enumerate(chunks, 1):
                part = bytearray()
                while True:
                    before = len(part)
                    try:
                        _read_into(r, part, size)
                        break
                    except MemoryError:
                        # 1.13 (10-11, NM-XPA7EXBN): a bare "MemoryError:" at 10 %, while one chunk (~10 MB) is held
                        # at a time. The stop now says how much memory Windows had, which tells a full PC from a
                        # 32-bit process.
                        raise AppleError("Windows ran out of memory while downloading macOS recovery (" + _memory_note()
                                         + "). Close other programs (browsers, games, other USB tools) and press Next; "
                                         "if it happens again, restart the PC first.") from None
                    except (AppleError, OSError, http.client.HTTPException) as e:
                        pos = done + len(part)
                        if not (window and pos - conn_start >= window):
                            note(f"connection at {conn_start} gave {pos - conn_start} B, then {type(e).__name__}"
                                 + (_empty_answer(r) if pos == conn_start else ""))
                        if window and pos - conn_start >= window:
                            # windowed mode: this connection delivered its whole window - normal, open the next one
                            r.close()
                            r = _resume(info, pos, window, delay=0)
                            conn_start, stalled = pos, 0
                            continue
                        # The stream dropped: ask for the rest from the last byte received. Every byte is still
                        # checked against Apple's signed chunklist, so a resumed stream cannot change the image.
                        # WAS: resumed from the start of the chunk. Some networks close every connection after 1 MiB
                        # (1.2.0 logs: "stream ended at 1048576/10485760", 9 resumes), so each retry fetched the same
                        # first MiB of a 10 MiB chunk and the download never moved.
                        stalled = 1 if len(part) > before else stalled + 1  # a connection that added bytes is progress
                        r.close()
                        while True:
                            resumes += 1
                            limit = RESUMES_WINDOWED if window else RESUMES
                            if stalled > limit or resumes > RESUMES_TOTAL:
                                raise AppleError(_gave_up(e, resumes - 1, stalled - 1, done + len(part), total,
                                                          time.monotonic() - t0, trail)) from None
                            if window and stalled > 1 and (stalled - 1) % REFRESH_EVERY == 0:
                                _refresh(info)
                            # Say something while this is happening. Measured 11-02 over the 100 resume
                            # give-ups in the raw write logs of 10-31..11-02: 83 of them never printed a
                            # single PROGRESS line, and the recorded connections spanned a median of 1084 s
                            # (min 968 s, max 3935 s) - so for 16 to 65 minutes the window showed a bar at
                            # zero and no text at all, and users had nothing to tell them whether to wait.
                            # Every stalled connection prints one line; a healthy windowed download never
                            # reaches here, so this cannot spam a working write.
                            print(f"(no data from the download server on {stalled} connection(s) in a row at "
                                  f"{(done + len(part)) * 100 // total}% - still trying, up to "
                                  f"{limit} before stopping; each wait is up to {WINDOW_MAX_DELAY} s)", flush=True)
                            window = WINDOW  # from now on never ask for more than one window per connection
                            # A caching proxy that answers 206 with an empty body never recovers on the same
                            # node, so switch immediately on the FIRST empty connection (2.7.0: waiting for
                            # stalled>=2 and reusing node 0 burned 20 tries on one bad edge). Rotate across
                            # every candidate; a full lap with none working refreshes DNS and re-probes, since
                            # these DNS answers rotate and a bad node can become healthy within minutes.
                            via_ip = None
                            if len(nodes) > 1:
                                switched = True
                                node_i = (node_i + 1) % len(nodes)
                                if node_i == 0 and stalled > 1:
                                    # Back to the start: force a fresh DNS lookup and re-probe the edges.
                                    print("(all Apple CDN nodes stalled; resolving fresh nodes)", flush=True)
                                    fresh_good, fresh_all = _pick_nodes(info, probe_off, refresh=True)
                                    nodes = (fresh_good + [n for n in fresh_all if n not in fresh_good]) or nodes
                                    node_i = 0
                                via_ip = nodes[node_i]
                                print(f"(switching to Apple CDN node {via_ip if via_ip else 'by name'} "
                                      "after empty response)", flush=True)
                            else:
                                switched = False
                            try:
                                # back off only when we have nowhere new to go; a different node gets no wait
                                r = _resume(info, pos, window,
                                            delay=0 if switched else min(2 ** stalled, WINDOW_MAX_DELAY),
                                            via_ip=via_ip)
                                break
                            except (AppleError, OSError, http.client.HTTPException) as again:
                                if "(status 200)" in str(again):
                                    raise  # the server ignores ranges: no retry can resume, so refuse at once
                                # 416 means the byte we are asking for is past the end of the object this
                                # server holds, and Apple's SIGNED chunklist says the image is longer than
                                # that - so whatever is being served is not the image, and no retry can ever
                                # satisfy the range. One 2.6.6 write log spent 20 resumes over 15 minutes on
                                # exactly this: "connection at 0 gave 1048576 B", then 416 to every
                                # bytes=1048576- request. Refuse at once and say what it means.
                                # It arrives wrapped in an AppleError through _open, but urllib.error.HTTPError
                                # is itself an OSError and so can reach this handler unwrapped: match on both,
                                # or the fix is dead on the path that actually fails.
                                if getattr(again, "code", None) == 416 or "HTTP Error 416" in str(again):
                                    raise AppleError(
                                        f"the download server stopped serving Apple's image after {pos} bytes and then "
                                        f"refused every request for the rest of it (HTTP 416), while Apple's signed "
                                        f"chunklist says the image is {total} bytes. Something on this network is "
                                        f"serving its own short file in place of Apple's download: connect through a "
                                        f"phone hotspot or a VPN, or turn off web/HTTP scanning in your antivirus, and "
                                        f"press Next. Nothing was written to the stick from it.") from None
                                # WAS: a resume whose own request failed (reset, refused range) ended the whole
                                # download; it is one more empty connection
                                note(f"resume at {pos} refused: {type(again).__name__} {str(again)[-80:]}")
                                e, stalled = again, stalled + 1
                        conn_start = pos
                buf = bytes(part)
                if hashlib.sha256(buf).digest() != sha:
                    # A chunk can arrive whole but wrong with no dropped connection before it (six 1.15 write logs, one
                    # chunk of 85 each). That chunk is asked for once more on its own connection and checked again;
                    # the stream already in progress carries on after it. Bytes that are still wrong stop the download.
                    note(f"chunk {i} failed Apple's hash, fetched again")
                    try:
                        again = _resume(info, done, size, delay=0)
                        try:
                            buf = _read_exact(again, size)
                        finally:
                            again.close()
                    except (AppleError, OSError, http.client.HTTPException):
                        buf = b""
                    if hashlib.sha256(buf).digest() != sha:
                        raise AppleError(f"chunk {i}/{len(chunks)} of {info['product']} fails Apple's hash twice - download "
                                         f"refused. Something on this network or computer changes the download: turn off "
                                         f"web/HTTP scanning in your antivirus, or connect through a phone hotspot or a VPN, "
                                         f"and press Next")
                fh = _write_settled(fh, img + ".part", done, buf)
                done += size
                stalled = 0
                if progress:
                    progress(done, total)
            if r.read(1):
                raise AppleError("image is larger than its signed chunklist - refused")
    finally:
        r.close()
        if fh is not None:
            fh.close()  # the handle may be a reopened one (_write_settled); the with only closed the first
    with _open_part(cnk + ".part", dest) as fh:
        fh.write(cl)
    os.replace(img + ".part", img)
    os.replace(cnk + ".part", cnk)
    return {"image": img, "chunklist": cnk, "bytes": total, "chunks": len(chunks)}


def _read_uncached(path, block=1 << 20):
    """The file's bytes as the stick holds them. On Windows the read bypasses the file cache (FILE_FLAG_NO_BUFFERING),
    so a stick that lost or changed data after taking it is seen, not the copy still in RAM. Elsewhere: a plain read."""
    if os.name != "nt":
        with open(path, "rb") as fh:
            for b in iter(lambda: fh.read(block), b""):
                yield b
        return
    import ctypes  # noqa: PLC0415 - Windows only
    from ctypes import wintypes  # noqa: PLC0415
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.VirtualAlloc.restype = ctypes.c_void_p
    h = k32.CreateFileW(path, 0x80000000, 0x1, None, 3, 0x20000000 | 0x08000000, None)  # GENERIC_READ, NO_BUFFERING|SEQUENTIAL
    if h in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error(), "could not open the image on the stick for checking")
    buf = k32.VirtualAlloc(None, block, 0x3000, 0x04)  # page-aligned, as unbuffered reads require
    try:
        n = wintypes.DWORD()
        while True:
            if not k32.ReadFile(h, ctypes.c_void_p(buf), block, ctypes.byref(n), None):
                # WinError, not OSError(code): a Windows error number passed as errno was shown as a POSIX error -
                # Windows 21 "device not ready" (the stick stopped answering) read as "IsADirectoryError [Errno 21]"
                raise ctypes.WinError(ctypes.get_last_error(), "reading the image back from the stick failed")
            if not n.value:
                return
            yield ctypes.string_at(buf, n.value)
    finally:
        k32.VirtualFree(ctypes.c_void_p(buf), 0, 0x8000)
        k32.CloseHandle(h)


def verify_written(img, chunks, read=None):
    """Read the written image back from the stick and check it chunk by chunk against Apple's signed chunklist.
    Returns the 1-based numbers of the chunks that differ (a missing tail counts as one). Startup logs on 1.0.22 and 1.2.0
    sticks said "OCB: DMG has been altered" / "Failed to retrieve boot file from DMG": the image had checked out while
    downloading and changed on the stick, so the stick looked ready and could not boot."""
    stream = (read or _read_uncached)(img)
    bad, pending = [], b""
    for i, (size, sha) in enumerate(chunks, 1):
        while len(pending) < size:
            more = next(stream, None)
            if more is None:
                break
            pending += more
        part, pending = pending[:size], pending[size:]
        if len(part) != size or hashlib.sha256(part).digest() != sha:
            bad.append(i)
            if len(part) != size:
                break
    if not bad and (pending or next(stream, None)):
        bad.append(len(chunks) + 1)  # more bytes than the chunklist signs (in the last read or after it)
    return bad


def repair_written(info, img, chunks, bad, fetch=None, read=None):
    """Writes the chunks that read back different once more, in place, and checks the whole image again. Returns the
    chunks that still differ. Twenty-four 1.15 write logs in two days stopped on "changed the macOS image after it was
    written", most with 1-8 of 85 chunks wrong: a stick that misses a write now and then gets one more try per chunk,
    and a stick that keeps losing data (or is smaller than it claims) still stops. Every rewritten chunk comes again from
    Apple (a byte range) or from the local image, and is checked against Apple's signed chunklist before it is written.
    A tail longer than the chunklist is not repaired."""
    if not bad or any(i > len(chunks) for i in bad):
        return bad
    offsets = [0]
    for size, _ in chunks:
        offsets.append(offsets[-1] + size)

    def from_source(offset, size):
        if info.get("local"):
            with open(info["image_path"], "rb") as src:
                src.seek(offset)
                return src.read(size)
        r = _resume(info, offset, size, delay=0)
        try:
            return _read_exact(r, size)
        finally:
            r.close()

    fetch = fetch or from_source
    with open(img, "r+b") as fh:
        for i in bad:
            size, sha = chunks[i - 1]
            buf = fetch(offsets[i - 1], size)
            if hashlib.sha256(buf).digest() != sha:
                raise AppleError(f"chunk {i}/{len(chunks)} fetched again fails Apple's hash - refused")
            fh.seek(offsets[i - 1])
            fh.write(buf)
        fh.flush()
        os.fsync(fh.fileno())
    return verify_written(img, chunks, read)


def local_image(folder):
    """A recovery image the user downloaded elsewhere (BaseSystem.dmg + BaseSystem.chunklist, e.g. macrecovery on another
    network), as an info dict for copy_local, or None. Apple refuses some networks outright (HTTP 403 on every session,
    1.2.0 logs), and one user asked for an offline installer: this is it. Nothing is trusted - copy_local checks every
    chunk against Apple's signed chunklist, exactly like a download."""
    if not folder or not os.path.isdir(folder):
        return None
    for cl in sorted(n for n in os.listdir(folder) if n.lower().endswith(".chunklist")):
        img = os.path.join(folder, os.path.splitext(cl)[0] + ".dmg")
        if os.path.isfile(img):
            return {"local": True, "image_path": img, "chunklist_path": os.path.join(folder, cl),
                    "image_url": "file:///" + os.path.basename(img), "name": "recovery image from " + folder,
                    "product": os.path.basename(img)}
    return None


def verify_local_image(info, progress=None):
    """Preflight for a user-supplied local recovery image, BEFORE any disk is touched.

    copy_local() checks every chunk against Apple's signed chunklist, but it runs AFTER the
    stick has been erased. A damaged or mismatched local BaseSystem.dmg (e.g. one chunk
    corrupted on the source disk, or a dmg paired with a chunklist from another macOS build)
    therefore used to wipe the user's stick and only fail at ~89% -- leaving a half-written
    stick and lost data (one user's log: "chunk 83/92 of BaseSystem.dmg fails Apple's hash").

    This proves the whole local image is intact up front, so copy_local() can never fail on
    bad input after the erase. It reuses the very same checks copy_local() performs; the
    verified chunklist bytes are cached in info so copy_local() need not re-read them.
    """
    with open(info["chunklist_path"], "rb") as fh:
        cl = fh.read()
    chunks = parse_chunklist(cl)             # raises unless Apple's EFI ROM key signed these bytes
    total = sum(s for s, _ in chunks)
    size = os.path.getsize(info["image_path"])
    if size != total:
        raise AppleError(
            f"{os.path.basename(info['image_path'])} is {size} bytes; its signed chunklist says {total}"
        )
    done = 0
    with open(info["image_path"], "rb") as src:
        for i, (chunk_size, digest) in enumerate(chunks, 1):
            buf = src.read(chunk_size)
            if hashlib.sha256(buf).digest() != digest:
                raise AppleError(
                    f"local recovery image {os.path.basename(info['image_path'])} is damaged: "
                    f"chunk {i}/{len(chunks)} fails Apple's signed hash. "
                    f"Re-download BaseSystem.dmg and BaseSystem.chunklist together "
                    f"(they must be from the same macOS build), or clear this folder "
                    f"to use Apple's built-in download instead."
                )
            done += len(buf)
            if progress:
                progress(done, total)
    info["chunklist_bytes"] = cl
    info["chunks"] = len(chunks)
    info["bytes"] = total
    return {"chunklist": cl, "chunks": len(chunks), "bytes": total}


def copy_local(info, usb_root, progress=None):
    """Like download(), from local files: the chunklist must carry Apple's signature and every chunk its hash."""
    dest = os.path.join(usb_root, "com.apple.recovery.boot")
    os.makedirs(dest, exist_ok=True)
    cl = info.get("chunklist_bytes")
    if not cl:
        with open(info["chunklist_path"], "rb") as fh:
            cl = fh.read()
    chunks = parse_chunklist(cl)
    total = sum(s for s, _ in chunks)
    if os.path.getsize(info["image_path"]) != total:
        raise AppleError(f"{os.path.basename(info['image_path'])} is {os.path.getsize(info['image_path'])} bytes; its signed chunklist says {total}")
    img = os.path.join(dest, os.path.basename(info["image_path"]))
    cnk = os.path.splitext(img)[0] + ".chunklist"
    done = 0
    with open(info["image_path"], "rb") as src, open(img + ".part", "wb") as fh:
        for i, (size, digest) in enumerate(chunks, 1):
            buf = src.read(size)
            if hashlib.sha256(buf).digest() != digest:
                raise AppleError(f"chunk {i}/{len(chunks)} of {os.path.basename(info['image_path'])} fails Apple's hash - refused")
            fh.write(buf)
            done += size
            if progress:
                progress(done, total)
    with open(cnk + ".part", "wb") as fh:
        fh.write(cl)
    os.replace(img + ".part", img)
    os.replace(cnk + ".part", cnk)
    return {"image": img, "chunklist": cnk, "bytes": total, "chunks": len(chunks)}


def _open_part(path, dest, tries=6, sleep=None):
    """Creates a .part file in dest, making dest again if the stick's volume dropped it. 1.15 write log: the folder was
    made on the freshly erased stick, the chunklist arrived, and opening the image file then failed "No such file or
    directory" because Windows had re-mounted the stick in between and the new volume did not have the folder."""
    sleep = sleep or time.sleep
    for attempt in range(tries):
        try:
            return open(path, "wb")
        except FileNotFoundError:
            if attempt == tries - 1:
                raise
            print("(the stick's folder disappeared; making it again)", flush=True)
            for _ in range(20):
                if os.path.isdir(os.path.dirname(dest)):
                    break
                sleep(1)
            sleep(2)
            # Only the folder is made again: a stick whose volume never came back must still fail, not get a new root.
            if os.path.isdir(os.path.dirname(dest)) and not os.path.isdir(dest):
                try:
                    os.mkdir(dest)
                except OSError:
                    pass


def _write_settled(fh, path, offset, buf, tries=6, sleep=time.sleep):
    """Writes buf at offset, surviving the stick's volume blinking out under the open file: 1.5.0 log 10-10, Windows
    re-mounted a just-formatted stick mid-download and the next write failed "PermissionError: [Errno 13]". The partial
    image is reopened at the same offset and the write repeated; every chunk is still hash-checked before this."""
    for attempt in range(tries):
        try:
            fh.write(buf)
            return fh
        except OSError as error:
            if attempt == tries - 1:
                raise
            print(f"(the stick was busy: {type(error).__name__}; writing that piece again)", flush=True)
            try:
                fh.close()
            except OSError:
                pass
            for _ in range(20):
                if os.path.isfile(path):
                    break
                sleep(1)
            sleep(2)
            try:
                fh = open(path, "r+b")
                fh.seek(offset)
                fh.truncate()
            except OSError:
                fh = _Broken()
    return fh


class _Broken:
    """A handle that could not be reopened yet: its write fails, so the retry loop tries again."""
    def write(self, b):
        raise OSError("the stick's file could not be reopened")

    def close(self):
        pass


def _refresh(info):
    """Swaps in a fresh image URL and token for the same image from osrecovery. Any failure keeps the old ones: this only
    helps when a token or edge was the problem, and every byte is still checked against the signed chunklist."""
    major = next((k for k, (name, board) in TARGETS.items() if board == info.get("board") and name == info.get("name")), None)
    if major is None:
        return
    try:
        fresh = image_info(major)
    except (AppleError, OSError, http.client.HTTPException):
        return
    if fresh.get("product") == info.get("product"):
        info["image_url"], info["image_token"] = fresh["image_url"], fresh["image_token"]
        info["chunklist_url"], info["chunklist_token"] = fresh["chunklist_url"], fresh["chunklist_token"]


def _after_403(info, e, fetch, key="image_token"):
    """oscdn refused the image (or chunklist) token: ask osrecovery for a fresh one once and fetch again. The stop says
    which of the two failed, so a report tells a token that could not be renewed from a network that refuses every token."""
    old = info.get(key)
    _refresh(info)
    if info.get(key) == old:
        raise AppleError(f"{e} - osrecovery gave no fresh token to try again.{CDN_REFUSED}") from e
    try:
        return fetch()
    except AppleError as e2:
        if "HTTP Error 403" not in str(e2):
            raise
        raise AppleError(f"{e2} - refused again with a fresh token.{CDN_REFUSED}") from e2


def _resume(info, offset, window=0, delay=2, via_ip=None):
    if delay:
        time.sleep(delay)
    rng = f"bytes={offset}-{offset + window - 1}" if window else f"bytes={offset}-"

    def fetch():
        if via_ip:
            return _asset_via(info["image_url"], info["image_token"], via_ip, {"Range": rng})
        return _asset(info["image_url"], info["image_token"], {"Range": rng})

    try:
        r = fetch()
    except AppleError as e:
        # 1.13 write log 10-11 (NM-QFQE7G16): a long windowed download got "HTTP Error 403: Forbidden" from oscdn when the
        # next window opened - the image token had run out - and the write stopped. Ask osrecovery for a fresh URL and
        # token once and try that window again; every byte is still checked against Apple's signed chunklist.
        if "HTTP Error 403" not in str(e):
            raise
        r = _after_403(info, e, fetch)
    got = (r.headers.get("Content-Range") or "") if getattr(r, "headers", None) else ""
    if getattr(r, "status", None) != 206 or not got.startswith(f"bytes {offset}-"):
        r.close()
        raise AppleError(f"Apple's server would not resume the image at byte {offset} (status {getattr(r, 'status', '?')})")
    return r


def _empty_answer(r):
    """What a connection that delivered no byte answered, for the STOP line. 27 write logs on 2.6.5 (10-30..31) end with
    every windowed request answered 206 with the right Content-Range and then no body, while the same request from
    elsewhere returns all 524288 bytes from Apple's server (measured 10-31). The headers say who answered: Apple's
    edge names itself (Server, X-Responding-Server), a proxy or scanner usually adds Via or its own Server. Never raises."""
    try:
        h = getattr(r, "headers", None)
        if h is None:
            return ""
        keep = ("Content-Length", "Transfer-Encoding", "Server", "Via", "X-Cache", "X-Responding-Server", "Connection")
        got = [f"{k}={str(h.get(k))[:60]}" for k in keep if h.get(k) is not None]
        return f" [status {getattr(r, 'status', '?')}; {', '.join(got) or 'no headers'}]"
    except Exception:  # noqa: BLE001 - only a description; the download decides what happens next
        return ""


def _memory_note():
    """Free/total physical memory and this process's pointer width, for a MemoryError stop. Never raises."""
    import struct  # noqa: PLC0415
    bits = struct.calcsize("P") * 8
    try:
        import ctypes  # noqa: PLC0415

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(m)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            mb = 1 << 20
            return (f"free memory {m.ullAvailPhys // mb} of {m.ullTotalPhys // mb} MB, page file {m.ullAvailPageFile // mb}"
                    f" MB free, {bits}-bit")
    except Exception:  # noqa: BLE001 - only a description; the stop must still be raised
        pass
    return f"{bits}-bit"


def _read_into(r, part, n):
    """Appends to `part` until it holds n bytes; what arrived before a drop stays in `part`."""
    while len(part) < n:
        b = r.read(min(n - len(part), 1 << 20))
        if not b:
            raise AppleError(f"stream ended at {len(part)}/{n} bytes of a chunk")
        part += b


def _read_exact(r, n):
    parts, got = [], 0
    while got < n:
        b = r.read(min(n - got, 1 << 20))
        if not b:
            raise AppleError(f"stream ended at {got}/{n} bytes of a chunk")
        parts.append(b)
        got += len(b)
    return b"".join(parts)


def probe(darwin_major, sess=None):
    """Quick end-to-end check: Apple's metadata, the signed chunklist, and chunk 0 of the real image (~10 MB, not GBs)."""
    info = image_info(darwin_major, sess)
    # 之前这里 fetch 两次：第二次失败会让第一次白做，还多一次网络往返。
    chunklist_bytes = fetch_chunklist(info)
    chunks = parse_chunklist(chunklist_bytes)
    size0, sha0 = chunks[0]
    with _asset(info["image_url"], info["image_token"], {"Range": f"bytes=0-{size0 - 1}"}) as r:
        c0 = _read_exact(r, size0)
    return {**info, "chunks": len(chunks), "bytes": sum(s for s, _ in chunks),
            "chunk0_ok": hashlib.sha256(c0).digest() == sha0, "chunk0": c0,
            "chunklist": chunklist_bytes}
