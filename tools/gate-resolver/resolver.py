#!/usr/bin/env python3
"""Off-box resolver for protected.to gate links, for RLSBB+ on the Kodi box.

The box's Python cannot pass the Cloudflare check that protects the gate, and
it has no OCR runtime. A real Chrome can pass the check. This service keeps
the browser-approved cookies, reads the image captcha with ddddocr, posts the
form, follows the next gate page, and returns the hoster links as JSON.

By default it listens on this host's Tailscale IPv4 address when there is one,
else on its LAN address. Pass --bind to choose an address, or use the Docker
package (experimental), which binds 0.0.0.0 inside the container.

    ./run.sh                 # starts under Xvfb on the auto-detected address
    ./run.sh --bind 127.0.0.1 --port 8790
    curl 'http://127.0.0.1:8790/health'
    curl 'http://127.0.0.1:8790/resolve?url=https%3A%2F%2Fprotected.to%2Ff-...'

Response:
    {"ok": true, "links": ["https://rapidgator.net/file/..."], "seconds": 4.2}
    {"ok": false, "error": "captcha was not solved after 10 tries"}
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import socket
import subprocess
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import cv2
import numpy as np
import requests
from PIL import Image

HERE = Path(__file__).resolve().parent
PROFILE = Path(os.environ.get("GATE_CHROME_PROFILE", str(HERE / "chrome-profile")))
SESSION_FILE = Path(os.environ.get("GATE_SESSION_FILE", str(HERE / "session.json")))
CODES_FILE = Path(os.environ.get("GATE_CODES_FILE", str(HERE / "codes.json")))
DEBUG_DIR = Path(os.environ.get("GATE_DEBUG_DIR", str(HERE / "debug")))
DEFAULT_BIND = os.environ.get("GATE_RESOLVER_BIND") or "auto"
DEFAULT_PORT = int(os.environ.get("GATE_RESOLVER_PORT", "8790"))
CHROME_BINARY = os.environ.get("GATE_CHROME_BINARY", "").strip()

CHALLENGE_RE = re.compile(
    r"just a moment|cf-browser-verification|challenge-platform|cf-chl-", re.I)
GATE_RE = re.compile(r"^https?://(?:www\.)?protected\.to/f-[a-z0-9]+", re.I)
ASSET_RE = re.compile(
    r"\.(?:css|js|jpe?g|png|gif|webp|bmp|svg|ico|woff2?|ttf|eot)(?:\?|$)", re.I)
CAPTCHA_FORM_RE = re.compile(r'id="CaptchaImage"', re.I)
TOKEN_RE = re.compile(
    r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', re.I)
SLUG_RE = re.compile(r'name="Slug"[^>]*value="([^"]+)"', re.I)
CAPTCHA_ID_RE = re.compile(
    r'name="CaptchaDeText"[^>]*value="([^"]+)"', re.I)
CAPTCHA_IMG_RE = re.compile(r'<img[^>]+id="CaptchaImage"[^>]+src="([^"]+)"', re.I)
META_REFRESH_RE = re.compile(
    r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]*content=["\'][^"\']*?url=([^"\'>\s]+)',
    re.I)
JS_LOCATION_RE = re.compile(
    r'(?:window\.)?location(?:\.href)?\s*=\s*["\']([^"\']+)', re.I)

# Hosts the add-on can play. The resolver returns these, never the gate itself.
HOSTER_HOSTS = (
    "rapidgator.net", "nitroflare.com", "uploady.io", "frdl.io",
    "1fichier.com", "turbobit.net", "filespayout.com", "fileq.net",
    "mdiaload.com", "clicknupload", "usersdrive.com", "gofile.io",
    "ddownload.com", "katfile.com", "fikper.com", "mediafire.com",
    "mega.nz", "voesx.com", "uploadhaven.com", "uploadgig.com",
    "uploaded.net", "alfafile.net", "filefactory.com", "filesfly.com",
)
MEDIA_EXTS = (".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".flv",
              ".rar", ".zip", ".7z", ".iso", ".ts", ".m2ts")

MAX_CAPTCHA_TRIES = 10
MAX_GATE_DEPTH = 3
CACHE_TTL = 300
BROWSER_WAIT = int(os.environ.get("GATE_BROWSER_WAIT", "120"))
# Keep the browser session fresh before Cloudflare's cookies expire. The check
# is cheap; the browser refresh only runs when the session is old. Set
# GATE_WARM_AFTER=0 to turn the periodic refresh off.
WARM_CHECK = int(os.environ.get("GATE_WARM_CHECK", "300"))
WARM_AFTER = int(os.environ.get("GATE_WARM_AFTER", "1200"))


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def _is_ipv4(text: str) -> bool:
    parts = (text or "").split(".")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return False
    return all(0 <= int(p) <= 255 for p in parts)


def _is_tailnet(ip: str) -> bool:
    """Tailscale gives IPv4 addresses in 100.64.0.0/10."""
    try:
        first, second = (int(p) for p in ip.split(".")[:2])
    except ValueError:
        return False
    return first == 100 and 64 <= second <= 127


def _tailscale_ip() -> str:
    """This host's own Tailscale IPv4 address, or ''."""
    try:
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True,
                             text=True, timeout=5, check=False)
        for line in (out.stdout or "").splitlines():
            ip = line.strip()
            if _is_ipv4(ip) and _is_tailnet(ip):
                return ip
    except BaseException:
        pass
    # No CLI in PATH: the Linux interface is still named tailscale0.
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"],
                             capture_output=True, text=True, timeout=5,
                             check=False)
        for line in (out.stdout or "").splitlines():
            if "tailscale" not in line.lower():
                continue
            for token in line.split():
                ip = token.split("/", 1)[0]
                if _is_ipv4(ip) and _is_tailnet(ip):
                    return ip
    except BaseException:
        pass
    return ""


def _lan_ip() -> str:
    """The address of the interface that would reach the internet, or ''.
    A UDP connect sends no packet; it only asks the kernel for a route."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        ip = sock.getsockname()[0]
        return ip if _is_ipv4(ip) and not ip.startswith("127.") else ""
    except BaseException:
        return ""
    finally:
        sock.close()


def _auto_bind() -> tuple[str, str]:
    ip = _tailscale_ip()
    if ip:
        return ip, "tailnet"
    ip = _lan_ip()
    if ip:
        log("no Tailscale IPv4 address; using the LAN address")
        return ip, "LAN"
    log("no Tailscale or LAN address; using loopback")
    return "127.0.0.1", "loopback only"


def _clean_url(raw: str, base: str) -> str:
    raw = (str(raw or "").strip().replace("&amp;", "&").replace("\\/", "/")
           .replace("&#038;", "&").replace("&quot;", '"').replace("&#39;", "'"))
    try:
        return urljoin(base, raw)
    except BaseException:
        return ""


def _is_gate(url: str) -> bool:
    return bool(GATE_RE.match(url or ""))


def _is_hoster(url: str) -> bool:
    try:
        p = urlparse(url)
        host = (p.netloc or "").lower().split(":")[0]
        if host.startswith("www."):
            host = host[4:]
        if not host or host.endswith("protected.to") or "rlsbb." in host:
            return False
        if host.startswith("guard.") or host == "challenges.cloudflare.com":
            return False
        if ASSET_RE.search(p.path or ""):
            return False
        if any(host == h or host.endswith("." + h) for h in HOSTER_HOSTS):
            return True
        return (p.path or "").lower().endswith(MEDIA_EXTS)
    except BaseException:
        return False


def _score(url: str) -> int:
    try:
        p = urlparse(url)
        host = (p.netloc or "").lower().split(":")[0]
        if host.startswith("www."):
            host = host[4:]
        score = 0
        if any(host == h or host.endswith("." + h) for h in HOSTER_HOSTS):
            score += 4
        if (p.path or "").lower().endswith((".mkv", ".mp4", ".avi", ".m4v")):
            score += 3
        if (p.path or "").lower().endswith((".rar", ".zip", ".7z")):
            score += 2
        return score
    except BaseException:
        return 0


def _page_links(html: str, base: str) -> list[str]:
    raw = re.findall(r'href=["\']([^"\']+)["\']', html or "", re.I)
    raw += re.findall(r'"(https?://[^"]+)"', html or "")
    meta = META_REFRESH_RE.search(html or "")
    if meta:
        raw.insert(0, meta.group(1))
    js = JS_LOCATION_RE.search(html or "")
    if js:
        raw.insert(0, js.group(1))
    out, seen = [], set()
    for item in raw:
        u = _clean_url(item, base)
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


class GateError(Exception):
    pass


class GateSolver:
    def __init__(self) -> None:
        self.session: requests.Session | None = None
        self.user_agent = ""
        self.session_born = 0.0
        self.lock = threading.Lock()
        self.cache: dict[str, tuple[float, dict]] = {}
        import ddddocr
        self._ocrs = [ddddocr.DdddOcr(show_ad=False),
                      ddddocr.DdddOcr(show_ad=False, beta=True)]
        self.codes = self._load_codes()

    @staticmethod
    def _load_codes() -> dict[str, str]:
        try:
            data = json.loads(CODES_FILE.read_text())
            return {k: v for k, v in data.items() if isinstance(v, str)}
        except BaseException:
            return {}

    def _save_codes(self) -> None:
        try:
            CODES_FILE.write_text(json.dumps(self.codes, indent=1, sort_keys=True))
            os.chmod(CODES_FILE, 0o600)
        except BaseException as exc:
            log("could not save the codes: %s" % exc)

    # ---- browser cookie refresh -------------------------------------------
    def _browser_cookies(self, url: str) -> tuple[dict[str, str], str]:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options

        opts = Options()
        if CHROME_BINARY:
            opts.binary_location = CHROME_BINARY
        for arg in ("--no-sandbox", "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                    "--user-data-dir=" + str(PROFILE),
                    "--window-size=1366,900", "--lang=en-US"):
            opts.add_argument(arg)
        opts.add_experimental_option("excludeSwitches", ["enable-automation"])
        opts.add_experimental_option("useAutomationExtension", False)
        driver = webdriver.Chrome(options=opts)
        try:
            driver.execute_cdp_cmd(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"})
            started = time.time()
            driver.get(url)
            log("browser loaded: title=%r url=%s"
                % ((driver.title or "").strip()[:70], driver.current_url or ""))
            deadline = started + BROWSER_WAIT
            while time.time() < deadline:
                title = (driver.title or "").lower()
                final = driver.current_url or ""
                if "just a moment" not in title and "/guard." not in final:
                    break
                time.sleep(1)
            title = (driver.title or "").lower()
            final = driver.current_url or ""
            if "just a moment" in title or "/guard." in final:
                raise GateError("Cloudflare challenge did not pass in %ss" % BROWSER_WAIT)
            log("browser pass in %.1fs: title=%r url=%s"
                % (time.time() - started, (driver.title or "").strip()[:70], final))
            ua = driver.execute_script("return navigator.userAgent")
            cookies = {c["name"]: c["value"] for c in driver.get_cookies()}
            if not cookies:
                raise GateError("browser passed but returned no cookies")
            return cookies, ua
        finally:
            try:
                driver.quit()
            except BaseException:
                pass

    def _save_session(self) -> None:
        if not self.session:
            return
        try:
            SESSION_FILE.write_text(json.dumps({
                "ua": self.user_agent,
                "cookies": {c.name: c.value for c in self.session.cookies},
            }))
            os.chmod(SESSION_FILE, 0o600)
        except BaseException as exc:
            log("could not save the session: %s" % exc)

    def _load_session(self) -> bool:
        try:
            data = json.loads(SESSION_FILE.read_text())
            s = requests.Session()
            s.headers.update({"User-Agent": data.get("ua", ""),
                              "Accept-Language": "en-US,en;q=0.9",
                              "Accept": "text/html,application/xhtml+xml"})
            for name, value in (data.get("cookies") or {}).items():
                s.cookies.set(name, value, domain=".protected.to", path="/")
            r = s.get("https://protected.to/", timeout=20, allow_redirects=True)
            if r.status_code == 200 and not CHALLENGE_RE.search(r.text or ""):
                self.session, self.user_agent = s, data.get("ua", "")
                self.session_born = time.time()
                log("saved cookies still work")
                return True
            log("saved cookies no longer pass (HTTP %s)" % r.status_code)
        except FileNotFoundError:
            return False
        except BaseException as exc:
            log("saved session unreadable: %s" % exc)
        return False

    def _new_session(self, url: str) -> requests.Session:
        last = None
        for attempt in range(1, 4):
            try:
                cookies, ua = self._browser_cookies(url)
                s = requests.Session()
                s.headers.update({"User-Agent": ua,
                                  "Accept-Language": "en-US,en;q=0.9",
                                  "Accept": "text/html,application/xhtml+xml"})
                for name, value in cookies.items():
                    s.cookies.set(name, value, domain=".protected.to", path="/")
                r = s.get(url, timeout=30, allow_redirects=True)
                if r.status_code == 200 and not CHALLENGE_RE.search(r.text or ""):
                    self.session, self.user_agent = s, ua
                    self.session_born = time.time()
                    self._save_session()
                    log("browser cookies accepted by requests (attempt %d)" % attempt)
                    return s
                last = "requests got HTTP %s after the browser" % r.status_code
                log(last)
            except BaseException as exc:
                last = str(exc)
                log("browser attempt %d failed: %s" % (attempt, last))
            time.sleep(3)
        raise GateError("could not get a usable browser session: %s" % (last or "unknown"))

    def _refresh(self, url: str) -> requests.Session:
        self.session = None
        return self._new_session(url)

    # ---- HTTP with cookie refresh -----------------------------------------
    def _get(self, url: str, timeout: int = 30) -> requests.Response:
        if self.session is None and not self._load_session():
            self._refresh(url)
        r = self.session.get(url, timeout=timeout, allow_redirects=True)
        if (r.status_code == 403 or CHALLENGE_RE.search(r.text or "")
                or "/guard." in (r.url or "")):
            log("gate check expired, refreshing browser cookies")
            r = self._refresh(url).get(url, timeout=timeout, allow_redirects=True)
        return r

    # ---- captcha -----------------------------------------------------------
    @staticmethod
    def _form(html: str, base: str) -> dict | None:
        token = TOKEN_RE.search(html or "")
        slug = SLUG_RE.search(html or "")
        cap_id = CAPTCHA_ID_RE.search(html or "")
        img = CAPTCHA_IMG_RE.search(html or "")
        if not (token and slug and cap_id and img):
            return None
        return {"token": token.group(1), "slug": slug.group(1),
                "cap_id": cap_id.group(1),
                "cap_url": _clean_url(img.group(1), base)}

    @staticmethod
    def _compose(bw, boxes) -> bytes:
        crops = [255 - bw[y:y + h, x:x + w] for (x, y, w, h, _area) in boxes]
        scaled = []
        for crop in crops:
            h, w = crop.shape
            nw = max(1, int(w * 40 / h))
            scaled.append(cv2.resize(crop, (nw, 40),
                                     interpolation=cv2.INTER_LANCZOS4))
        gap, pad = 10, 10
        width = sum(c.shape[1] for c in scaled) + gap * (len(scaled) - 1) + pad * 2
        canvas = np.full((60, width), 255, np.uint8)
        x = pad
        for crop in scaled:
            canvas[10:50, x:x + crop.shape[1]] = crop
            x += crop.shape[1] + gap
        return cv2.imencode(".png", canvas)[1].tobytes()

    def _ocr_candidates(self, image: bytes) -> list[str]:
        """Many readings of one image: two models, upscales and several
        grid-removal thresholds. The best 5-digit reading is used."""
        raw_candidates = []
        payloads = [image]
        try:
            im = Image.open(io.BytesIO(image)).convert("RGB")
            for scale in (2, 3):
                b = io.BytesIO()
                im.resize((im.width * scale, im.height * scale),
                          Image.LANCZOS).save(b, "PNG")
                payloads.append(b.getvalue())
        except BaseException as exc:
            log("OCR upscale failed: %s" % exc)
        for payload in payloads:
            for ocr in self._ocrs:
                try:
                    raw_candidates.append(ocr.classification(payload))
                except BaseException as exc:
                    log("OCR model failed: %s" % exc)
        # The grid confuses a whole-image read. Cut the thick digits out of the
        # grid, give them one height, and read that line instead. Dark and
        # light backgrounds need different cut points, so try several.
        try:
            arr = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_GRAYSCALE)
            for threshold in (110, 120, 130, 140, 160, 180, 200, 220):
                _ok, bw = cv2.threshold(arr, threshold, 255, cv2.THRESH_BINARY_INV)
                count, _lab, stats, _cent = cv2.connectedComponentsWithStats(bw, 8)
                boxes = []
                for i in range(1, count):
                    x, y, w, h, area = stats[i]
                    if area >= 30 and h >= 14 and w >= 4:
                        boxes.append((x, y, w, h, area))
                boxes.sort()
                if not (2 <= len(boxes) <= 7):
                    continue
                normalized = self._compose(bw, boxes)
                for ocr in self._ocrs:
                    try:
                        raw_candidates.append(ocr.classification(normalized))
                    except BaseException as exc:
                        log("OCR normalized model failed: %s" % exc)
        except BaseException as exc:
            log("OCR segmentation failed: %s" % exc)
        confusions = str.maketrans({
            "o": "0", "O": "0", "l": "1", "I": "1", "|": "1",
            "z": "2", "Z": "2", "s": "5", "S": "5", "g": "9",
            "G": "9", "b": "6", "B": "8", "t": "7", "T": "7",
            "q": "9", "A": "4"})
        clean = []
        for raw in raw_candidates:
            text = re.sub(r"[^A-Za-z0-9]", "", raw or "").translate(confusions)
            text = re.sub(r"[^0-9]", "", text)
            if 3 <= len(text) <= 6:
                clean.append(text)
        log("OCR: %d readings, lengths %s"
            % (len(clean), sorted(set(len(c) for c in clean))))
        return clean

    @staticmethod
    def _best(candidates: list[str]) -> str:
        """One image's best reading. The code is 5 digits; a 4-digit reading
        lost a character, so a 5-digit candidate always wins."""
        if not candidates:
            return ""
        five = [c for c in candidates if len(c) == 5]
        pool = five or candidates
        return Counter(pool).most_common(1)[0][0]

    def _post_code(self, url: str, form: dict, code: str) -> requests.Response:
        return self.session.post(
            url,
            data={"__RequestVerificationToken": form["token"],
                  "Slug": form["slug"],
                  "CaptchaDeText": form["cap_id"],
                  "CaptchaInputText": code},
            timeout=30, allow_redirects=True)

    def _image(self, form: dict, attempt: int) -> bytes:
        try:
            cap = self.session.get(form["cap_url"], timeout=20)
        except BaseException as exc:
            raise GateError("captcha image fetch failed: %s" % exc)
        if cap.status_code != 200 or not cap.content:
            raise GateError("captcha image returned HTTP %s" % cap.status_code)
        try:
            DEBUG_DIR.mkdir(exist_ok=True)
            os.chmod(DEBUG_DIR, 0o700)
            (DEBUG_DIR / ("captcha-%d-%d.png" % (int(time.time()), attempt))
             ).write_bytes(cap.content)
        except BaseException:
            pass
        return cap.content

    def _solve_page(self, url: str, remember: bool = True) -> requests.Response:
        """The first gate's code is fixed and remembered; the later gates make
        a new code on every page load, so each try reads one fresh image."""
        r = self._get(url)
        for attempt in range(1, MAX_CAPTCHA_TRIES + 1):
            if not CAPTCHA_FORM_RE.search(r.text or ""):
                return r
            form = self._form(r.text, r.url)
            if not form:
                raise GateError("captcha page is missing its form fields")
            saved = self.codes.get(url) if remember else None
            if saved:
                p = self._post_code(r.url, form, saved)
                log("saved code -> HTTP %s" % p.status_code)
                if not CAPTCHA_FORM_RE.search(p.text or ""):
                    return p
                log("saved code no longer works for %s" % url)
                self.codes.pop(url, None)
                self._save_codes()
                r = p
                continue
            candidates = self._ocr_candidates(self._image(form, attempt))
            code = self._best(candidates)
            if not code:
                log("no readable code in this image, trying a fresh one")
                r = self._get(url)
                continue
            p = self._post_code(r.url, form, code)
            log("captcha try %d: %d digits -> HTTP %s (%d bytes)"
                % (attempt, len(code), p.status_code, len(p.text or "")))
            if not CAPTCHA_FORM_RE.search(p.text or ""):
                if remember:
                    self.codes[url] = code
                    self._save_codes()
                return p
            r = p
        raise GateError("captcha was not solved after %d tries" % MAX_CAPTCHA_TRIES)

    # ---- public API --------------------------------------------------------
    def resolve(self, url: str, fresh: bool = False) -> dict:
        started = time.time()
        if not _is_gate(url):
            return {"ok": False, "error": "not a protected.to gate URL"}
        now = time.time()
        if not fresh and url in self.cache:
            expires, saved = self.cache[url]
            if expires > now:
                saved = dict(saved)
                saved["cached"] = True
                return saved
        with self.lock:
            if not fresh and url in self.cache and self.cache[url][0] > time.time():
                saved = dict(self.cache[url][1])
                saved["cached"] = True
                return saved
            try:
                result = self._resolve_locked(url)
            except GateError as exc:
                result = {"ok": False, "error": str(exc)}
            except BaseException as exc:
                log("unexpected resolver error: %r" % exc)
                result = {"ok": False, "error": "resolver error: %s" % exc}
            result["seconds"] = round(time.time() - started, 2)
            result["url"] = url
            if result.get("ok"):
                self.cache[url] = (time.time() + CACHE_TTL, dict(result))
            return result

    def _resolve_locked(self, url: str) -> dict:
        queue: list[tuple[str, int]] = [(url, 0)]
        seen: set[str] = set()
        links: list[str] = []
        steps: list[str] = []
        while queue and len(seen) < 8:
            current, depth = queue.pop(0)
            if current in seen or depth > MAX_GATE_DEPTH:
                continue
            seen.add(current)
            log("opening gate %s (depth %d)" % (current, depth))
            r = self._solve_page(current, remember=(depth == 0))
            steps.append("%s -> %s" % (current, r.url))
            if _is_hoster(r.url):
                links.append(r.url)
            for link in _page_links(r.text or "", r.url):
                if _is_gate(link):
                    if depth < MAX_GATE_DEPTH and link not in seen:
                        queue.append((link, depth + 1))
                elif _is_hoster(link):
                    links.append(link)
            if not CAPTCHA_FORM_RE.search(r.text or ""):
                title = re.search(r"<title>(.*?)</title>", r.text or "", re.I | re.S)
                if title:
                    steps.append("title: " + re.sub(r"\s+", " ", title.group(1)).strip())
        links = sorted(set(links), key=lambda u: (-_score(u), u))
        if not links:
            return {"ok": False, "error": "no hoster link behind the gate",
                    "steps": steps, "links": []}
        return {"ok": True, "links": links, "steps": steps,
                "release": self._release_name(links, steps)}

    @staticmethod
    def _release_name(links: list[str], steps: list[str]) -> str:
        for step in steps:
            m = re.search(r"title: (.+)$", step)
            if m and m.group(1).lower() != "protected -ncrypt application":
                return m.group(1)
        for link in links:
            name = urlparse(link).path.rstrip("/").rsplit("/", 1)[-1]
            if name:
                return name
        return ""

    def warm(self) -> None:
        try:
            with self.lock:
                if self._load_session():
                    log("warm session ready from the saved cookies")
                    return
                log("warming the browser session")
                self._new_session("https://protected.to/")
                log("warm session ready")
        except BaseException as exc:
            log("warm-up failed: %s" % exc)

    def keep_warm(self) -> None:
        """Refresh the browser session before the gate cookies expire.

        The first Chrome run after a pause can take 1-3 minutes. Doing that
        refresh on a timer keeps the box's gate request on the fast path. The
        lock is held while Chrome runs, so a request that lands in this window
        waits and the add-on falls back to its one retry; every other request
        is warm.
        """
        if WARM_AFTER <= 0:
            log("periodic warm-up disabled")
            return
        while True:
            time.sleep(max(1, WARM_CHECK))
            try:
                with self.lock:
                    if (self.session is not None
                            and time.time() - self.session_born < WARM_AFTER):
                        continue
                    log("periodic warm-up: refreshing the browser session")
                    self._new_session(next(iter(self.codes),
                                           "https://protected.to/"))
                log("periodic warm-up ready")
            except BaseException as exc:
                log("periodic warm-up failed: %s" % exc)


class Handler(BaseHTTPRequestHandler):
    solver: GateSolver

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._send(200, {"ok": True, "service": "rlsbb-gate-resolver"})
            return
        if parsed.path != "/resolve":
            self._send(404, {"ok": False, "error": "use /resolve?url=..."})
            return
        query = parse_qs(parsed.query or "")
        url = (query.get("url") or [""])[0].strip()
        fresh = (query.get("fresh") or ["0"])[0] == "1"
        if not url:
            self._send(400, {"ok": False, "error": "missing url parameter"})
            return
        if not _is_gate(url):
            self._send(400, {"ok": False, "error": "only protected.to/f-... URLs"})
            return
        log("request %s%s" % (url, " (fresh)" if fresh else ""))
        self._send(200, self.solver.resolve(url, fresh=fresh))

    def log_message(self, fmt: str, *args) -> None:
        log("%s - %s" % (self.address_string(), fmt % args))


def main() -> None:
    ap = argparse.ArgumentParser(description="RLSBB+ protected.to gate resolver")
    ap.add_argument("--bind", default=DEFAULT_BIND,
                    help="IPv4 address to listen on, or 'auto' (Tailscale, then LAN)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--no-warm", action="store_true")
    ap.add_argument("--url", help="resolve one URL, print JSON, and exit")
    args = ap.parse_args()
    if not 1 <= args.port <= 65535:
        raise SystemExit("--port must be 1-65535")
    bind, scope = args.bind, ""
    if bind == "auto":
        bind, scope = _auto_bind()
    if not os.environ.get("DISPLAY"):
        raise SystemExit("no DISPLAY: start with ./run.sh (it uses xvfb-run)")
    os.umask(0o077)
    solver = GateSolver()
    Handler.solver = solver
    if args.url:
        print(json.dumps(solver.resolve(args.url, fresh=True), indent=2))
        return
    try:
        srv = ThreadingHTTPServer((bind, args.port), Handler)
    except OSError as exc:
        raise SystemExit("cannot listen on %s:%d: %s" % (bind, args.port, exc))
    log("listening on http://%s:%d (%s)" % (bind, args.port,
                                              scope or "chosen address"))
    if bind == "127.0.0.1":
        log("WARNING: loopback only - use --bind auto on a host the box can reach")
    else:
        log("set RLSBB+ > Settings > Gate resolver URL to http://%s:%d"
            % (bind, args.port))
        log("the service has no login; keep this port on your own LAN or tailnet")
        lan = _lan_ip()
        if scope == "tailnet" and lan:
            log("tailnet only; LAN address %s is not bound (use --bind %s for a "
                "LAN-only box)" % (lan, lan))
    if not args.no_warm:
        threading.Thread(target=solver.warm, daemon=True).start()
        threading.Thread(target=solver.keep_warm, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
