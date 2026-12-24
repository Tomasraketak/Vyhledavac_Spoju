"""Odolný a ohleduplný asynchronní HTTP klient.

Většinu dopravců vůbec nemusíme scrapovat prohlížečem – jejich vlastní
frontend volá JSON API a to samé umíme zavolat i my. Klient přitom:

* drží cookies napříč požadavky, takže se chová jako jedna relace;
* omezuje souběh a rozestup požadavků na dopravce – **společně pro všechna
  hledání v procesu** (``shared_limiter``), ne pro každé zvlášť;
* pozná odmítnutí (403, captcha, stránka Cloudflare/DataDome) a **neopakuje
  ho**: dřív se tentýž dotaz poslal třikrát s jinou identitou, což dopravce
  jen zatěžovalo. Po druhém odmítnutí v řadě si od hostitele dá pauzu
  (``CoolDown``), která se s každým dalším odmítnutím prodlužuje;
* dočasné chyby (síť, 5xx, 429) opakuje s exponenciálním backoffem
  a respektuje ``Retry-After``.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
import weakref
from dataclasses import dataclass, field
from typing import Any, Mapping
from urllib.parse import urlsplit

import httpx

from .errors import BlockedError, RateLimitedError, TransientProviderError

log = logging.getLogger(__name__)

try:            # httpx rozbalí „br“ jen s balíčkem brotli – jinak ho nenabízet
    import brotli  # noqa: F401
    ACCEPT_ENCODING = "gzip, deflate, br"
except ImportError:
    try:
        import brotlicffi  # noqa: F401
        ACCEPT_ENCODING = "gzip, deflate, br"
    except ImportError:
        ACCEPT_ENCODING = "gzip, deflate"

# Konzistentní profily prohlížečů. Míchat UA z jednoho a sec-ch-ua z jiného
# je klasický způsob, jak se prozradit – proto jsou svázané dohromady.
BROWSER_PROFILES: list[dict[str, str]] = [
    {
        "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "sec_ch_ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "platform": '"Windows"',
    },
    {
        "user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "sec_ch_ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "platform": '"macOS"',
    },
    {
        "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) "
                      "Gecko/20100101 Firefox/133.0",
        "sec_ch_ua": "",
        "platform": '"Windows"',
    },
]

# Otisky v těle odpovědi, které znamenají "chytila nás ochrana".
BLOCK_MARKERS = (
    "captcha",
    "are you a robot",
    "attention required",
    "cf-browser-verification",
    "cf_chl_opt",
    "datadome",
    "px-captcha",
    "just a moment",
    "access denied",
    "request unsuccessful",
    "incapsula",
    "zugriff vorübergehend eingeschränkt",   # ÖBB
    "sicherheitsüberprüfung wird durchgeführt",  # Cloudflare (německy)
    "nur einen moment",
    "access temporarily restricted",
)


@dataclass
class RetryPolicy:
    """Pravidla opakování. Jitter brání tomu, aby se všichni klienti
    strefili do stejné vteřiny."""

    attempts: int = 3
    base_delay: float = 0.8
    max_delay: float = 12.0
    jitter: float = 0.4

    def delay_for(self, attempt: int) -> float:
        raw = min(self.base_delay * (2 ** attempt), self.max_delay)
        return raw * (1.0 + random.uniform(-self.jitter, self.jitter))


@dataclass
class HostLimiter:
    """Minimální rozestup mezi požadavky na jeden host + strop souběhu."""

    min_interval: float = 0.35
    concurrency: int = 4
    _last: float = field(default=0.0, init=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _sem: asyncio.Semaphore | None = field(default=None, init=False)

    def semaphore(self) -> asyncio.Semaphore:
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.concurrency)
        return self._sem

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            gap = now - self._last
            if gap < self.min_interval:
                await asyncio.sleep(self.min_interval - gap + random.uniform(0, 0.12))
            self._last = time.monotonic()


#: Limity sdílené všemi hledáními: smyčka → jméno dopravce → ``HostLimiter``.
#: (Zámky asyncio patří jedné smyčce, proto se dělí i podle ní.)
_LIMITERS: "weakref.WeakKeyDictionary[Any, dict[str, HostLimiter]]" = weakref.WeakKeyDictionary()


def shared_limiter(name: str, *, min_interval: float, concurrency: int) -> HostLimiter:
    """Jeden limit na dopravce pro celý proces – dvě karty prohlížeče nebo
    kalendář cen spolu s hledáním tak dopravce nezatíží dvojnásobně."""
    try:
        loop: Any = asyncio.get_running_loop()
    except RuntimeError:
        return HostLimiter(min_interval=min_interval, concurrency=concurrency)
    return _LIMITERS.setdefault(loop, {}).setdefault(
        name, HostLimiter(min_interval=min_interval, concurrency=concurrency))


class CoolDown:
    """Přestávka po odmítnutí. Druhé odmítnutí v řadě hostitele na minutu
    odstaví, každé další přestávku zdvojnásobí (nejvýš čtvrt hodiny); první
    úspěšná odpověď počítadlo vynuluje. Odstavený hostitel nedostane **žádný**
    dotaz – uživatel se hned dozví proč a dopravce má klid."""

    THRESHOLD = 2
    BASE = 60.0
    MAX = 15 * 60.0

    def __init__(self) -> None:
        self._strikes: dict[tuple[str, str], int] = {}
        self._until: dict[tuple[str, str], float] = {}

    def remaining(self, provider: str, host: str) -> float:
        return max(0.0, self._until.get((provider, host), 0.0) - time.monotonic())

    def refused(self, provider: str, host: str) -> None:
        key = (provider, host)
        strikes = self._strikes[key] = self._strikes.get(key, 0) + 1
        if strikes >= self.THRESHOLD:
            self.pause(provider, host, self.BASE * 2 ** (strikes - self.THRESHOLD))

    def pause(self, provider: str, host: str, seconds: float) -> None:
        key = (provider, host)
        until = time.monotonic() + min(max(seconds, 1.0), self.MAX)
        self._until[key] = max(until, self._until.get(key, 0.0))
        log.info("%s: %s má pauzu %.0f s", provider, host, until - time.monotonic())

    def ok(self, provider: str, host: str) -> None:
        self._strikes.pop((provider, host), None)
        self._until.pop((provider, host), None)

    def paused(self) -> dict[str, float]:
        """Dopravci, kteří mají právě přestávku → kolik sekund ještě."""
        out: dict[str, float] = {}
        for provider, host in list(self._until):
            left = self.remaining(provider, host)
            if left > 0:
                out[provider] = max(left, out.get(provider, 0.0))
        return out

    def clear(self) -> None:
        self._strikes.clear()
        self._until.clear()


#: Přestávky dopravců společné pro celý proces.
COOL_DOWN = CoolDown()


def build_headers(
    profile: Mapping[str, str],
    *,
    language: str = "cs",
    json_api: bool = True,
    referer: str | None = None,
    plain: bool = False,
) -> dict[str, str]:
    """Hlavičky, které spolu drží – tak, jak je posílá skutečný prohlížeč.

    ``plain`` = obyčejný klient bez hlaviček prohlížeče. Některá API (SJ)
    odmítnou právě „Chrome“, který se jako Chrome nechová, a poctivému
    klientovi normálně odpoví.
    """
    accept_language = {
        "cs": "cs-CZ,cs;q=0.9,sk;q=0.8,en;q=0.7",
        "sk": "sk-SK,sk;q=0.9,cs;q=0.8,en;q=0.7",
        "de": "de-AT,de;q=0.9,en;q=0.7",
        "en": "en-US,en;q=0.9",
    }.get(language, "cs-CZ,cs;q=0.9,en;q=0.7")

    if plain:
        return {"Accept": "application/json, text/plain, */*" if json_api else "*/*",
                "Accept-Language": accept_language, "Accept-Encoding": ACCEPT_ENCODING}

    headers = {
        "User-Agent": profile["user_agent"],
        "Accept": "application/json, text/plain, */*" if json_api
                  else "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": accept_language,
        "Accept-Encoding": ACCEPT_ENCODING,
        "Connection": "keep-alive",
        "Sec-Fetch-Dest": "empty" if json_api else "document",
        "Sec-Fetch-Mode": "cors" if json_api else "navigate",
        "Sec-Fetch-Site": "same-origin" if json_api else "none",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    if profile.get("sec_ch_ua"):
        headers["sec-ch-ua"] = profile["sec_ch_ua"]
        headers["sec-ch-ua-mobile"] = "?0"
        headers["sec-ch-ua-platform"] = profile.get("platform", '"Windows"')
    if referer:
        headers["Referer"] = referer
        headers["Origin"] = "/".join(referer.split("/")[:3])
    return headers


def looks_blocked(status: int, body: str) -> bool:
    """Rozpozná antibot stránku i tam, kde server vrací 200."""
    if status in (401, 403, 405, 406, 409, 418, 451):
        return True
    if status == 200 and body:
        low = body[:4000].lower()
        # Krátká HTML odpověď na JSON endpoint je typicky challenge stránka.
        if any(marker in low for marker in BLOCK_MARKERS):
            return True
    return False


#: Tyto kódy ``looks_blocked`` hlásí jako blokaci, ale často jde o vypršelou
#: relaci nebo změnu API – přestávku kvůli nim nenařizujeme.
_NOT_A_REFUSAL = frozenset({401, 405, 409})


def _duration(seconds: float) -> str:
    return f"{seconds:.0f} s" if seconds < 90 else f"{seconds / 60:.0f} min"


class HttpClient:
    """Obálka nad ``httpx.AsyncClient`` s retry, limity a detekcí blokace."""

    def __init__(
        self,
        provider: str = "http",
        *,
        language: str = "cs",
        timeout: float = 25.0,
        retry: RetryPolicy | None = None,
        limiter: HostLimiter | None = None,
        proxy: str | None = None,
        profile: Mapping[str, str] | None = None,
        verify: bool | str = True,
        plain: bool = False,
        accept_encoding: str | None = None,
        cool_down: CoolDown | None = None,
    ) -> None:
        self.provider = provider
        self.language = language
        self.retry = retry or RetryPolicy()
        self.limiter = limiter or HostLimiter()
        self.profile = dict(profile or random.choice(BROWSER_PROFILES))
        self._timeout = timeout
        self._proxy = proxy
        self._verify = verify
        self.plain = plain
        self.accept_encoding = accept_encoding
        self.cool_down = cool_down if cool_down is not None else CoolDown()
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "HttpClient":
        await self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def start(self) -> None:
        if self._client is None:
            # httpx.AsyncClient je synchronní konstruktor – stačí zkontrolovat před i bez zámku,
            # ale při souběžném startu se žádný starý klient nezahodí.
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout, connect=10.0),
                follow_redirects=True,
                headers=self._headers(),
                proxy=self._proxy,
                verify=self._verify,
                # http2 vyžaduje balíček h2; bez něj httpx spadne při startu.
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
            )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _headers(self, *, json_api: bool = True, referer: str | None = None) -> dict[str, str]:
        headers = build_headers(self.profile, language=self.language, json_api=json_api,
                                referer=referer, plain=self.plain)
        if self.accept_encoding:
            headers["Accept-Encoding"] = self.accept_encoding
        return headers

    def new_session(self) -> None:
        """Zahodí cookies – další dotaz začne novou relaci."""
        if self._client is not None:
            self._client.cookies.clear()

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        data: Any = None,
        referer: str | None = None,
        expect_json: bool = True,
        attempts: int | None = None,
    ) -> httpx.Response:
        """Provede požadavek s opakováním. Vyhazuje ``ProviderError`` potomky.

        ``attempts`` přebije počet pokusů (API, kde 5xx znamená „nic nenalezeno“)."""
        attempts = max(1, attempts or self.retry.attempts)
        await self.start()
        assert self._client is not None

        host = urlsplit(url).netloc
        left = self.cool_down.remaining(self.provider, host)
        if left > 0:
            raise BlockedError(self.provider, f"dopravce teď dotazy odmítá – dáváme mu pauzu, další pokus "
                                              f"nejdřív za {_duration(left)}")
        merged = self._headers(json_api=expect_json, referer=referer)
        if headers:
            merged.update(headers)

        last_exc: Exception | None = None
        slept_for_retry = False
        for attempt in range(attempts):
            if attempt and not slept_for_retry:
                delay = self.retry.delay_for(attempt - 1)
                log.debug("%s: pokus %d/%d za %.1fs", self.provider,
                          attempt + 1, attempts, delay)
                await asyncio.sleep(delay)
            slept_for_retry = False

            try:
                async with self.limiter.semaphore():
                    await self.limiter.wait()
                    response = await self._client.request(
                        method, url, headers=merged, params=params,
                        json=json_body, data=data,
                    )
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                last_exc = TransientProviderError(self.provider, f"síť: {exc!r}")
                continue
            except httpx.HTTPError as exc:
                raise TransientProviderError(self.provider, f"HTTP chyba: {exc!r}") from exc

            if response.status_code == 429:
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                last_exc = RateLimitedError(self.provider, "rate limit (429)", retry_after)
                if retry_after is not None and retry_after > self.retry.max_delay:
                    # řekli si o delší pauzu, než má smysl čekat – dodržíme ji
                    self.cool_down.pause(self.provider, host, retry_after)
                    raise last_exc
                if attempt + 1 < attempts:
                    wait = retry_after if retry_after is not None else self.retry.delay_for(attempt)
                    await asyncio.sleep(wait)
                    slept_for_retry = True
                continue

            body_preview = ""
            if response.status_code >= 400 or expect_json:
                try:
                    body_preview = response.text[:4000]
                except Exception:
                    body_preview = ""

            if looks_blocked(response.status_code, body_preview):
                # Odmítnutí se neopakuje: stejný dotaz dopadne stejně a jen přidá zátěž.
                if response.status_code not in _NOT_A_REFUSAL:
                    self.cool_down.refused(self.provider, host)
                raise BlockedError(self.provider, f"blokováno ochranou (HTTP {response.status_code})")

            if response.status_code >= 500:
                last_exc = TransientProviderError(
                    self.provider, f"server vrátil {response.status_code}"
                )
                continue

            if response.status_code >= 400:
                # 4xx mimo blokaci je chyba dotazu – opakování nepomůže.
                raise TransientProviderError(
                    self.provider,
                    f"HTTP {response.status_code}: {body_preview[:200]}",
                )

            self.cool_down.ok(self.provider, host)
            return response

        raise last_exc or TransientProviderError(self.provider, "vyčerpány pokusy")

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        response = await self.request("GET", url, **kwargs)
        return _decode_json(self.provider, response)

    async def post_json(self, url: str, json_body: Any, **kwargs: Any) -> Any:
        response = await self.request("POST", url, json_body=json_body, **kwargs)
        return _decode_json(self.provider, response)

    async def get_text(self, url: str, **kwargs: Any) -> str:
        kwargs.setdefault("expect_json", False)
        response = await self.request("GET", url, **kwargs)
        return response.text


def _decode_json(provider: str, response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        snippet = response.text[:200].replace("\n", " ")
        if looks_blocked(200, response.text):
            raise BlockedError(provider, "místo JSON přišla ochranná stránka") from exc
        raise TransientProviderError(provider, f"nevalidní JSON: {snippet!r}") from exc


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        import datetime as dt

        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt.timezone.utc)
        return max(0.0, (when - dt.datetime.now(dt.timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None
