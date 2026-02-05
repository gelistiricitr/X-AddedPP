"""TLS Client oturumları için yapılandırma temelli yardımcı araçlar (rnet)."""
from __future__ import annotations

import asyncio
import inspect
import logging
import math
import re
from datetime import timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, Mapping, Optional, Tuple

from http.cookiejar import CookieJar

from requests.cookies import RequestsCookieJar, cookiejar_from_dict
from requests.structures import CaseInsensitiveDict
from requests.utils import dict_from_cookiejar

try:  # pragma: no cover - isteğe bağlı bağımlılık
    from rnet import Client as _RNETAsyncClient, Emulation, Method, Proxy
    try:  # EmulationOS may not exist in every rnet version
        from rnet import EmulationOS
    except ImportError:
        EmulationOS = None  # type: ignore[assignment]
    from rnet.blocking import Client as _RNETClient

    _RNET_AVAILABLE = True
except ImportError:  # pragma: no cover - ortamda rnet yok
    EmulationOS = None  # type: ignore[assignment]
    Emulation = Method = Proxy = _RNETClient = _RNETAsyncClient = None  # type: ignore[assignment]
    _RNET_AVAILABLE = False


SessionType = Any

_LOGGER = logging.getLogger(__name__)


def _stringify_config(value: Any) -> Any:
    """Log çıktısı için yapılandırma değerlerini serileştir."""
    basic_types = (str, int, float, bool, type(None))
    if isinstance(value, basic_types):
        return value
    if isinstance(value, dict):
        return {str(key): _stringify_config(val) for key, val in value.items()}
    if isinstance(value, (list, tuple, set)):
        return type(value)(_stringify_config(item) for item in value)
    return repr(value)


class TLSClientConfigError(RuntimeError):
    """TLS istemcisi hazırlanırken oluşan hataları temsil eder."""


# ---- Varsayılan emülasyon: Chrome141 (UA otomatik emülasyondan gelir) ----
_DEFAULT_EMULATION_VALUE: Optional[Any]
_DEFAULT_EMULATION_LABEL: Optional[str]
if _RNET_AVAILABLE and Emulation is not None:
    _DEFAULT_EMULATION_VALUE = getattr(Emulation, "Chrome141", None)
    _DEFAULT_EMULATION_LABEL = "Chrome141" if _DEFAULT_EMULATION_VALUE is not None else None
else:  # pragma: no cover - rnet emülasyonu bulunamadı
    _DEFAULT_EMULATION_VALUE = None
    _DEFAULT_EMULATION_LABEL = None

_DEFAULT_EMULATION_OS: Optional[Any] = None
if _RNET_AVAILABLE and EmulationOS is not None:
    _DEFAULT_EMULATION_OS = getattr(EmulationOS, "Windows", None)


# ---- User-Agent'tan emülasyon çıkaran yardımcı ----
_CHROME_VERSION_PATTERN = re.compile(r"(?:Chrome|CriOS)/(\\d+)", re.IGNORECASE)


def resolve_emulation_from_user_agent(user_agent: str) -> Tuple[Optional[Any], Optional[str]]:
    """Kullanıcı ajanındaki Chrome sürümünü yakalayarak uygun emülasyonu döndür."""

    if not user_agent or not isinstance(user_agent, str):
        return None, None
    if not (_RNET_AVAILABLE and Emulation is not None):  # pragma: no cover - rnet mevcut değil
        return None, None

    match = _CHROME_VERSION_PATTERN.search(user_agent)
    if not match:
        return None, None

    major_version = match.group(1)
    attr_name = f"Chrome{major_version}"
    emulation_value = getattr(Emulation, attr_name, None)
    if emulation_value is None:
        return None, None

    return emulation_value, attr_name


# ============================ Yardımcı Proxy Sınıfları ============================

class _AsyncStringProxy(str):
    """String benzeri veriler için asenkron/senkron köprü."""

    def __new__(
        cls,
        sync_getter: Callable[[], str],
        async_getter: Callable[[], Awaitable[str]],
    ) -> "_AsyncStringProxy":
        value = sync_getter()
        obj = super().__new__(cls, value)
        obj._sync_getter = sync_getter  # type: ignore[attr-defined]
        obj._async_getter = async_getter  # type: ignore[attr-defined]
        return obj

    def __call__(self) -> Awaitable[str]:
        return self._async_getter()  # type: ignore[attr-defined]

    def __await__(self):  # type: ignore[override]
        return self._async_getter().__await__()  # type: ignore[attr-defined]


class _AsyncBytesProxy(bytes):
    """Bytes verileri için asenkron/senkron köprü."""

    def __new__(
        cls,
        sync_getter: Callable[[], bytes],
        async_getter: Callable[[], Awaitable[bytes]],
    ) -> "_AsyncBytesProxy":
        value = sync_getter()
        obj = super().__new__(cls, value)
        obj._sync_getter = sync_getter  # type: ignore[attr-defined]
        obj._async_getter = async_getter  # type: ignore[attr-defined]
        return obj

    def __call__(self) -> Awaitable[bytes]:
        return self._async_getter()  # type: ignore[attr-defined]

    def __await__(self):  # type: ignore[override]
        return self._async_getter().__await__()  # type: ignore[attr-defined]


# ============================== Response Adaptörü ===============================

class RNetResponseAdapter:
    """rnet ``Response`` nesnesini requests yanıtı ile uyumlu hale getir."""

    def __init__(self, response: Any, *, url: str) -> None:
        self._response = response
        self.url = getattr(response, "url", url)
        self.status_code = self._extract_status_code(response)
        self.headers = CaseInsensitiveDict(self._extract_headers(response))
        self.history = list(getattr(response, "history", []) or [])
        self.cookies: RequestsCookieJar = self._extract_cookies(response)
        self._text: Optional[str] = None
        self._content: Optional[bytes] = None

        # requests.Response ile uyumluluk için nitelikler
        self.reason = None
        self.ok = self.status_code is not None and 200 <= self.status_code < 400

    @staticmethod
    def _extract_status_code(response: Any) -> Optional[int]:
        status = getattr(response, "status", None)
        if status is None:
            return getattr(response, "status_code", None)
        as_int = getattr(status, "as_int", None)
        if callable(as_int):
            try:
                return int(as_int())
            except Exception:
                return None
        try:
            return int(status)
        except Exception:
            return None

    @staticmethod
    def _extract_headers(response: Any) -> Dict[str, str]:
        """
        rnet yanıtındaki başlıkları güvenle normalize eder.
        - HeaderMap gibi C-extended tipler 'items()' sağlamayabilir.
        - bytes anahtar/değer -> str'e (latin-1, fallback utf-8) normalize edilir.
        - get_all() bazı anahtarlar için iterator döndürebilir -> tüm iterable'lar tüketilip join edilir.
        """
        from collections.abc import Iterable, Mapping

        def _b2s(x: Any) -> str:
            if isinstance(x, (bytes, bytearray)):
                try:
                    return x.decode("latin-1")
                except Exception:
                    return x.decode("utf-8", "replace")
            return str(x)

        def _flatten_vals(vals: Any) -> str:
            # Tekil str/bytes ise direkt stringle
            if isinstance(vals, (str, bytes, bytearray)):
                return _b2s(vals)
            # Iterable ise (iterator/generator/list/tuple vs) tüket ve join et
            try:
                if isinstance(vals, Iterable):
                    items = list(vals)
                    if not items:
                        return ""
                    return ", ".join(_b2s(x) for x in items)
            except Exception:
                pass
            # Diğer tipler için fallback
            return _b2s(vals)

        def _iter_header_pairs_from_raw(resp: Any):
            # Ham çiftler (en sağlam yol): raw_headers / header_pairs / pairs / _pairs
            for attr in ("raw_headers", "header_pairs", "pairs", "_pairs"):
                pairs = getattr(resp, attr, None)
                if pairs:
                    try:
                        for k, v in list(pairs):
                            yield k, v
                        return True
                    except Exception:
                        pass
            return False

        def _iter_header_pairs(header_map: Any):
            # 1) Eğer Mapping ise ve .items() varsa (saf Python tipleri için)
            if isinstance(header_map, Mapping):
                try:
                    for k, v in header_map.items():  # type: ignore[attr-defined]
                        yield k, v
                    return
                except Exception:
                    pass

            # 2) keys() + get_all/get/[]  (HeaderMap'ler için güvenli yol)
            keys_fn = getattr(header_map, "keys", None)
            if callable(keys_fn):
                try:
                    keys = list(keys_fn())
                except Exception:
                    keys = None

                def _fetch_values(hm, key_raw):
                    key_str = _b2s(key_raw)
                    get_all = getattr(hm, "get_all", None)
                    get = getattr(hm, "get", None)

                    # Önce str anahtar ile dene
                    if callable(get_all):
                        try:
                            vals = get_all(key_str)
                            if vals is not None:
                                return vals
                        except Exception:
                            pass
                    if callable(get):
                        try:
                            vals = get(key_str)
                            if vals is not None:
                                return vals
                        except Exception:
                            pass
                    try:
                        return hm[key_str]
                    except Exception:
                        pass

                    # Son çare: orijinal anahtar ile dene (bazı uç implementasyonlar için)
                    if callable(get_all):
                        try:
                            vals = get_all(key_raw)
                            if vals is not None:
                                return vals
                        except Exception:
                            pass
                    if callable(get):
                        try:
                            vals = get(key_raw)
                            if vals is not None:
                                return vals
                        except Exception:
                            pass
                    try:
                        return hm[key_raw]
                    except Exception:
                        pass
                    return None

                if keys:
                    for k in keys:
                        vals = _fetch_values(header_map, k)
                        if vals is None:
                            continue
                        yield k, vals
                    return

            # 3) Doğrudan iterable (k, v)
            try:
                it = iter(header_map)
                for item in it:
                    if isinstance(item, tuple) and len(item) == 2:
                        yield item[0], item[1]
                return
            except Exception:
                return

        normalised: Dict[str, str] = {}

        # Önce ham çiftler varsa onlardan oku
        if _iter_header_pairs_from_raw(response):
            for attr in ("raw_headers", "header_pairs", "pairs", "_pairs"):
                pairs = getattr(response, attr, None)
                if not pairs:
                    continue
                try:
                    for k, v in list(pairs):
                        name = _b2s(k)
                        val = _b2s(v)
                        normalised[name] = (normalised[name] + ", " + val) if name in normalised else val
                    return normalised
                except Exception:
                    # bir sonrakine bırak
                    pass

        # Aksi halde response.headers üzerinden oku
        header_map = getattr(response, "headers", None)
        if header_map is None:
            return normalised

        for k, v in _iter_header_pairs(header_map):
            name = _b2s(k)
            val = _flatten_vals(v)
            normalised[name] = (normalised[name] + ", " + val) if name in normalised else val

        return normalised

    @staticmethod
    def _extract_cookies(response: Any) -> RequestsCookieJar:
        jar = RequestsCookieJar()
        cookies = getattr(response, "cookies", None)
        if not cookies:
            return jar
        for cookie in cookies:
            try:
                name = getattr(cookie, "name", None)
                value = getattr(cookie, "value", None)
            except Exception:
                continue
            if name is None or value is None:
                continue

            kwargs: Dict[str, Any] = {}
            domain = getattr(cookie, "domain", None)
            if domain is not None:
                kwargs["domain"] = str(domain)
            path = getattr(cookie, "path", None)
            if path is not None:
                kwargs["path"] = str(path)

            jar.set(name, value, **kwargs)
        return jar

    def json(self) -> Any:
        json_fn = getattr(self._response, "json", None)
        if callable(json_fn):
            return json_fn()
        raise AttributeError("JSON yanıtı okunamadı")

    @property
    def text(self) -> _AsyncStringProxy:
        return _AsyncStringProxy(self._get_text_sync, self._get_text_async)

    async def text_async(self) -> str:
        return await self._get_text_async()

    @property
    def content(self) -> _AsyncBytesProxy:
        return _AsyncBytesProxy(self._get_content_sync, self._get_content_async)

    async def content_async(self) -> bytes:
        return await self._get_content_async()

    def close(self) -> None:
        close_fn = getattr(self._response, "close", None)
        if callable(close_fn):
            close_fn()

    def _call_member(self, name: str) -> Any:
        member = getattr(self._response, name, None)
        if callable(member):
            return member()
        return member

    @staticmethod
    async def _await_value(value: Any) -> Any:
        if inspect.isawaitable(value):
            return await value
        return value

    @staticmethod
    def _await_value_sync(value: Any) -> Any:
        if inspect.isawaitable(value):
            async def _consume() -> Any:
                return await value  # type: ignore[misc]

            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return asyncio.run(_consume())
            raise RuntimeError(
                "Asenkron yanıtı senkron olarak okumaya çalıştınız. "
                "Lütfen 'await response.text()' veya 'await response.content()' kullanın."
            )
        return value

    def _get_text_sync(self) -> str:
        if self._text is not None:
            return self._text
        value = self._call_member("text")
        value = self._await_value_sync(value)
        if isinstance(value, str):
            self._text = value
        elif value is None:
            self._text = self._get_content_sync().decode("utf-8", "replace")
        else:
            self._text = str(value)
        return self._text

    async def _get_text_async(self) -> str:
        if self._text is not None:
            return self._text
        value = self._call_member("text")
        value = await self._await_value(value)
        if isinstance(value, str):
            self._text = value
        elif value is None:
            content = await self._get_content_async()
            self._text = content.decode("utf-8", "replace")
        else:
            self._text = str(value)
        return self._text

    def _get_content_sync(self) -> bytes:
        if self._content is not None:
            return self._content
        value = self._call_member("bytes")
        value = self._await_value_sync(value)
        if isinstance(value, (bytes, bytearray)):
            self._content = bytes(value)
        elif value is None:
            self._content = b""
        else:
            self._content = bytes(str(value), "utf-8")
        return self._content

    async def _get_content_async(self) -> bytes:
        if self._content is not None:
            return self._content
        value = self._call_member("bytes")
        value = await self._await_value(value)
        if isinstance(value, (bytes, bytearray)):
            self._content = bytes(value)
        elif value is None:
            self._content = b""
        else:
            self._content = bytes(str(value), "utf-8")
        return self._content


# ============================== Request Hazırlayıcı ===============================

# Otomatik enjeksiyon yapan "browser default" başlıkları
_AUTO_BROWSER_HEADERS = {
    "sec-fetch-site",
    "sec-fetch-mode",
    "sec-fetch-dest",
    "sec-fetch-user",
    "priority",
    "sec-ch-ua",
    "sec-ch-ua-mobile",
    "sec-ch-ua-platform",
}

def _strip_auto_headers(merged: CaseInsensitiveDict[str], provided_keys_lc: set[str]) -> None:
    """
    Kullanıcı özellikle vermediyse, emülasyonun eklediği 'browser default' başlıklarını kaldır.
    provided_keys_lc: bu istekte kullanıcı tarafından açıkça verilen header anahtarlarının (lower-case) kümesi.
    """
    remove_keys = []
    for k in merged.keys():
        kl = k.lower()
        if kl in _AUTO_BROWSER_HEADERS and kl not in provided_keys_lc:
            remove_keys.append(k)
    for k in remove_keys:
        merged.pop(k, None)

def _prepare_request_arguments(
    session: Any, method: str, url: str, kwargs: Mapping[str, Any]
) -> Tuple[Any, Dict[str, Any]]:
    if not method:
        raise ValueError("HTTP method belirtilmelidir")
    if not url:
        raise ValueError("URL belirtilmelidir")

    method_enum = session._METHOD_MAP.get(method.upper())
    if method_enum is None:
        raise ValueError(f"Desteklenmeyen HTTP methodu: {method}")

    options = dict(kwargs)

    params = options.pop("params", None)
    data = options.pop("data", None)
    json_data = options.pop("json", None)
    headers = options.pop("headers", None)
    cookies = options.pop("cookies", None)
    allow_redirects = options.pop("allow_redirects", True)
    max_redirects = options.pop("max_redirects", None)

    # isteğe özel override anahtarları
    strict_headers = bool(options.pop("strict_headers", getattr(session, "_strict_headers", False)))
    strip_auto_headers = bool(options.pop("strip_auto_headers", getattr(session, "_strip_auto_headers", True)))

    timeout_seconds = options.pop("timeout_seconds", None)
    timeout = options.pop("timeout", None)
    timeout_value: Optional[Any] = None
    if timeout_seconds is None and timeout is not None:
        if isinstance(timeout, timedelta):
            timeout_value = timeout
        else:
            timeout_seconds = session._normalise_timeout(timeout)
    if timeout_seconds is not None:
        try:
            timeout_seconds = int(math.ceil(float(timeout_seconds)))
        except (TypeError, ValueError):
            timeout_seconds = None
        else:
            timeout_value = timedelta(seconds=timeout_seconds)

    # TLS doğrulama parametreleri
    insecure_skip_verify = bool(options.pop("insecure_skip_verify", False))
    verify = options.pop("verify", True)
    verify_param = session._resolve_verify(verify, insecure_skip_verify)

    # Kullanılmayanları temizle
    options.clear()

    # default_headers=False -> emülasyonun otomatik header enjeksiyonu kapalı (yine de bazı profiller ekleyebiliyor)
    request_kwargs: Dict[str, Any] = {
        "allow_redirects": bool(allow_redirects),
        "default_headers": False,
    }
    if max_redirects is not None:
        try:
            request_kwargs["max_redirects"] = int(max_redirects)
        except Exception:
            pass

    # Header birleştirme
    merged_headers = CaseInsensitiveDict(session.headers)
    provided_keys_lc: set[str] = set()
    if headers:
        # Kullanıcının bu istekte açıkça verdiği anahtarları takip et
        provided_keys_lc = {str(k).lower() for k in getattr(headers, "keys", lambda: [])()}
        merged_headers.update(headers)

    # Otomatik browser başlıklarını sök (kullanıcı özellikle vermediyse)
    if strip_auto_headers:
        _strip_auto_headers(merged_headers, provided_keys_lc)

    if merged_headers:
        request_kwargs["headers"] = dict(merged_headers.items())
        if strict_headers:
            # header beyaz listesi ve sırasını kilitle
            request_kwargs["orig_headers"] = list(merged_headers.keys())
        elif session._orig_headers:
            request_kwargs["orig_headers"] = list(session._orig_headers)

    # Cookies
    cookie_jar = session._merge_cookies(session.cookies, cookies)
    if cookie_jar:
        request_kwargs["cookies"] = dict_from_cookiejar(cookie_jar)

    # Proxy
    proxy_obj = session._build_proxy()
    if proxy_obj is not None:
        request_kwargs["proxy"] = proxy_obj

    # Parametreler & gövde
    if params:
        request_kwargs["query"] = dict(params) if isinstance(params, Mapping) else params
    if json_data is not None:
        request_kwargs["json"] = json_data
    if data is not None:
        if isinstance(data, Mapping):
            request_kwargs["form"] = dict(data)
        else:
            request_kwargs["body"] = data

    # Timeouts & Verify
    if timeout_value is not None:
        request_kwargs["timeout"] = timeout_value
    if verify_param is not None:
        request_kwargs["verify"] = verify_param

    return method_enum, request_kwargs


# ============================== Session Adaptörleri ===============================

class RNetSessionAdapter:
    """rnet ``Client`` nesnesini requests benzeri API ile uyumlu hale getir."""

    _METHOD_MAP = {
        "GET": Method.GET if Method else None,
        "POST": Method.POST if Method else None,
        "PUT": Method.PUT if Method else None,
        "DELETE": Method.DELETE if Method else None,
        "HEAD": Method.HEAD if Method else None,
        "OPTIONS": Method.OPTIONS if Method else None,
        "PATCH": Method.PATCH if Method else None,
        "TRACE": Method.TRACE if Method else None,
    }

    def __init__(self, client: Any, *, orig_headers: Optional[Iterable[str]] = None, strict_headers: bool = False, strip_auto_headers: bool = True) -> None:
        self._client = client
        self.headers: CaseInsensitiveDict[str] = CaseInsensitiveDict()
        self.proxies: Dict[str, str] = {}
        self.cookies: RequestsCookieJar = RequestsCookieJar()
        self._orig_headers = list(orig_headers or [])
        self._strict_headers = bool(strict_headers)
        self._strip_auto_headers = bool(strip_auto_headers)

    # -- requests tarzı API -------------------------------------------------
    def request(self, method: str, url: str, **kwargs: Any) -> RNetResponseAdapter:
        method_enum, request_kwargs = _prepare_request_arguments(self, method, url, kwargs)
        response = self._client.request(method_enum, url, **request_kwargs)
        return self._adapt_response(response, url)

    # -- requests tarzı kısayollar -----------------------------------------
    def get(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return self.request("PUT", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return self.request("DELETE", url, **kwargs)

    def head(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return self.request("HEAD", url, **kwargs)

    def options(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return self.request("OPTIONS", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return self.request("PATCH", url, **kwargs)

    def close(self) -> None:
        close_fn = getattr(self._client, "close", None)
        if callable(close_fn):
            close_fn()

    def _adapt_response(self, response: Any, url: str) -> RNetResponseAdapter:
        adapted = RNetResponseAdapter(response, url=url)
        self.cookies.update(adapted.cookies)
        return adapted

    # -- Yardımcılar --------------------------------------------------------
    @staticmethod
    def _normalise_timeout(timeout: Any) -> Optional[float]:
        if timeout is None:
            return None
        if isinstance(timeout, (list, tuple)):
            numeric = [value for value in timeout if isinstance(value, (int, float))]
            if not numeric:
                return None
            return max(numeric)
        if isinstance(timeout, (int, float)):
            return float(timeout)
        return None

    @staticmethod
    def _merge_cookies(base: CookieJar, extra: Any) -> RequestsCookieJar:
        merged = RequestsCookieJar()
        merged.update(base)
        if not extra:
            return merged
        if isinstance(extra, RequestsCookieJar):
            merged.update(extra)
            return merged
        try:
            data = dict(extra)
        except Exception:
            return merged
        merged.update(cookiejar_from_dict(data))
        return merged

    def _build_proxy(self) -> Optional[Any]:
        if not self.proxies:
            return None
        proxy_url = self.proxies.get("https") or self.proxies.get("http")
        if not proxy_url or Proxy is None:
            return None
        try:
            # Tek uçtan tüm protokoller için uygun temsil
            return Proxy.all(str(proxy_url))
        except Exception:
            return None

    @staticmethod
    def _resolve_verify(verify: Any, insecure_skip_verify: bool) -> Optional[Any]:
        if insecure_skip_verify:
            return False
        if isinstance(verify, (str, Path)):
            return Path(verify)
        if isinstance(verify, bool):
            return verify
        return None


class AsyncRNetSessionAdapter(RNetSessionAdapter):
    """Asenkron ``Client`` nesnesi için requests benzeri API."""

    async def request(self, method: str, url: str, **kwargs: Any) -> RNetResponseAdapter:
        method_enum, request_kwargs = _prepare_request_arguments(self, method, url, kwargs)
        response = self._client.request(method_enum, url, **request_kwargs)
        if inspect.isawaitable(response):
            response = await response
        return self._adapt_response(response, url)

    async def get(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return await self.request("POST", url, **kwargs)

    async def put(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return await self.request("PUT", url, **kwargs)

    async def delete(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return await self.request("DELETE", url, **kwargs)

    async def head(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return await self.request("HEAD", url, **kwargs)

    async def options(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return await self.request("OPTIONS", url, **kwargs)

    async def patch(self, url: str, **kwargs: Any) -> RNetResponseAdapter:
        return await self.request("PATCH", url, **kwargs)

    async def close(self) -> None:
        close_fn = getattr(self._client, "close", None)
        if callable(close_fn):
            result = close_fn()
            if inspect.isawaitable(result):
                await result


# ============================== TLSClient Fabrikası ==============================

class TLSClient:
    """
    RNET istemcisi için hazır emülasyon profili kullanan oturum üreticisi.
    Varsayılan emülasyon: Emulation.Chrome141 (UA otomatik emülasyondan gelir).
    """

    _DEFAULT_EMULATION = _DEFAULT_EMULATION_VALUE
    _DEFAULT_EMULATION_NAME = _DEFAULT_EMULATION_LABEL

    def __init__(
        self,
        *,
        emulation: Optional[Any] = None,
        auto_initialize: bool = True,
        async_mode: bool = False,
        client_factory: Optional[Callable[..., Any]] = None,
        # ileri kullanım için opsiyonel client kwargs (örn. http2_only, tls_options vs.)
        client_overrides: Optional[Mapping[str, Any]] = None,
        # ek denetimler:
        strict_headers: bool = False,
        strip_auto_headers: bool = True,
    ) -> None:
        if not _RNET_AVAILABLE:
            raise TLSClientConfigError("rnet kütüphanesi yüklü değil.")

        resolved_emulation = emulation or self._DEFAULT_EMULATION
        if resolved_emulation is None:
            default_name = self._DEFAULT_EMULATION_NAME or "bilinmiyor"
            raise TLSClientConfigError(
                f"Varsayılan rnet emülasyon profili ({default_name}) kullanılabilir değil."
            )

        self.emulation = resolved_emulation
        self.async_mode = bool(async_mode)
        self._strict_headers = bool(strict_headers)
        self._strip_auto_headers = bool(strip_auto_headers)

        if self.async_mode:
            if _RNETAsyncClient is None:
                raise TLSClientConfigError(
                    "Asenkron rnet.Client kullanılamıyor çünkü kütüphane eksik."
                )
            default_factory: Callable[..., Any] = _RNETAsyncClient
        else:
            if _RNETClient is None:
                raise TLSClientConfigError(
                    "Blocking rnet.Client kullanılamıyor çünkü kütüphane eksik."
                )
            default_factory = _RNETClient

        self._client_factory: Callable[..., Any] = client_factory or default_factory
        self._client_overrides = dict(client_overrides or {})
        self.session: Optional[SessionType] = None

        if auto_initialize:
            self.session = self.create_session()

    @staticmethod
    def _extract_orig_header_names(orig_headers: Any) -> Optional[Iterable[str]]:
        if orig_headers is None:
            return None
        if isinstance(orig_headers, (list, tuple, set)):
            names = [str(name) for name in orig_headers if name is not None]
            return names or None
        keys = getattr(orig_headers, "keys", None)
        if callable(keys):
            try:
                names = [str(name) for name in keys() if name is not None]
                return names or None
            except Exception:
                return None
        return None

    def create_session(self) -> SessionType:
        """Hazır TLS profilini kullanarak yeni bir RNET oturumu oluştur."""
        if not _RNET_AVAILABLE:
            raise TLSClientConfigError("rnet kütüphanesi yüklü değil.")

        # ÖNEMLİ: emulation varsayılanı Emulation.Chrome141
        emulation_value = self.emulation
        try:
            headers = self._client_overrides.get("headers") if self._client_overrides else None
            if headers and isinstance(headers, Mapping):
                ua_value = None
                for key, val in headers.items():
                    if str(key).lower() == "user-agent":
                        ua_value = val
                        break
                if ua_value:
                    detected, _ = resolve_emulation_from_user_agent(str(ua_value))
                    if detected is not None:
                        emulation_value = detected
        except Exception:
            # UA okunamadıysa sessizce varsayılan emülasyona düş
            pass

        client_params: Dict[str, Any] = {
            "emulation": emulation_value,
            "cookie_store": True,       # Çerezleri session bazlı tut
            # "allow_redirects": True,  # Yönlendirmelere izin ver (istek bazında override edilebilir)
            "http2_only": False,        # Sadece HTTP/2 bağlantısı kur
            "tls": {
                "random_extension": True
            },
        }
        if _DEFAULT_EMULATION_OS is not None:
            client_params["emulation_os"] = _DEFAULT_EMULATION_OS
        # Kullanıcı override'ları
        if self._client_overrides:
            client_params.update(self._client_overrides)

        # _LOGGER.info(
        #     "rnet.Client startup parameters: %s",
        #     _stringify_config(client_params),
        # )

        session_impl = self._client_factory(**client_params)
        header_names = self._extract_orig_header_names(client_params.get("orig_headers"))
        if self.async_mode:
            return AsyncRNetSessionAdapter(
                session_impl,
                # orig_headers=header_names,
                # strict_headers=self._strict_headers,
                strip_auto_headers=self._strip_auto_headers,
            )
        return RNetSessionAdapter(
            session_impl,
            # orig_headers=header_names,
            # strict_headers=self._strict_headers,
            strip_auto_headers=self._strip_auto_headers,
        )

    def refresh_session(
        self,
        reload_config: bool = False,
    ) -> SessionType:
        """Var olan oturumu güncelle ve döndür."""
        if reload_config:
            # Uyumluluk amacıyla parametre korunuyor.
            pass

        self.session = self.create_session()
        return self.session


__all__ = [
    "TLSClient",
    "TLSClientConfigError",
    "RNetSessionAdapter",
    "AsyncRNetSessionAdapter",
    "RNetResponseAdapter",
    "resolve_emulation_from_user_agent",
]
