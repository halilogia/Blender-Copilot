"""Pure Python HTTP client for streaming LLM requests.

Handles HTTP POST, URL joining, headers, streaming response chunks,
timeouts, cancellation, and deterministic HTTP error handling using exclusively
Python standard library modules (urllib.request, http.client, socket, ssl).

Zero Blender (bpy) dependencies. Zero JSON/SSE parsing dependencies.
"""

import http.client
import logging
import os
import socket
import threading
from typing import Dict, Iterator, Mapping, Optional
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

DEFAULT_CHUNK_SIZE: int = 8192
DEFAULT_TIMEOUT_SECONDS: float = 30.0
MAX_ERROR_SNIPPET_LENGTH: int = 500
_AUTH_HEADER_NAMES = frozenset(("authorization", "x-api-key"))


def _redirect_origin(url: str) -> tuple[str, str, Optional[int]]:
    """Return (scheme, host, port) for comparing redirect origins."""
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port is None:
        if scheme == "https":
            port = 443
        elif scheme == "http":
            port = 80
    return scheme, host, port


def _strip_auth_headers(request: urllib.request.Request) -> None:
    """Remove API credentials from a redirected request in place."""
    for header_store in (request.headers, request.unredirected_hdrs):
        for key in list(header_store):
            if key.lower() in _AUTH_HEADER_NAMES:
                del header_store[key]


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow only same-origin GET redirects; never downgrade or replay POST."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.get_method() != "GET":
            return None
        try:
            old_origin = _redirect_origin(req.full_url)
            new_origin = _redirect_origin(newurl)
        except ValueError:
            return None
        if new_origin[0] not in ("http", "https"):
            return None
        if old_origin[0] == "https" and new_origin[0] == "http":
            return None
        new_request = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_request is not None and old_origin != new_origin:
            _strip_auth_headers(new_request)
        return new_request


_OPENER = urllib.request.build_opener(SafeRedirectHandler())


class NetworkError(Exception):
    """Base exception for transport/network failures."""

    def __init__(self, message: str, details: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.details = details


class HttpTimeoutError(NetworkError):
    """Raised when connection or read operation times out."""


class HttpConnectionError(NetworkError):
    """Raised when connection fails (DNS resolution, refused, reset)."""


class HttpError(Exception):
    """Raised on non-2xx HTTP responses."""

    def __init__(
        self,
        status_code: int,
        message: str,
        headers: Optional[Dict[str, str]] = None,
        body_snippet: str = "",
    ):
        super().__init__(f"HTTP {status_code}: {message}")
        self.status_code = status_code
        self.message = message
        self.headers = headers or {}
        self.body_snippet = body_snippet


class HttpResponse:
    """Streaming response abstraction wrapping urllib/http.client response."""

    def __init__(
        self,
        raw_response: http.client.HTTPResponse,
        status_code: int,
        headers: Dict[str, str],
        url: str,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        cancel_event: Optional[threading.Event] = None,
    ):
        self.raw_response = raw_response
        self.status_code = status_code
        self.headers = headers
        self.url = url
        self.chunk_size = chunk_size
        self.cancel_event = cancel_event
        self._closed = False
        self._lock = threading.Lock()

    @property
    def is_closed(self) -> bool:
        """Return True if the underlying response has been closed."""
        return self._closed

    def close(self) -> None:
        """Close the underlying HTTP socket and response."""
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    self.raw_response.close()
                except Exception as exc:
                    logger.debug("Failed to close HTTP response: %s", exc)

    def __enter__(self) -> "HttpResponse":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def __iter__(self) -> Iterator[bytes]:
        """Yield raw bytes chunks until stream is exhausted or cancelled."""
        try:
            while True:
                # 1. Check cancellation before blocking read
                if self.cancel_event and self.cancel_event.is_set():
                    self.close()
                    break

                if self._closed:
                    break

                # 2. Perform streaming chunk read (using read1 for single-system-call streaming)
                try:
                    if hasattr(self.raw_response, "read1"):
                        chunk = self.raw_response.read1(self.chunk_size)
                    else:
                        chunk = self.raw_response.read(self.chunk_size)
                except (OSError, ValueError, http.client.HTTPException) as exc:
                    # Expected interruption: cancellation or a local close().
                    if self._closed or (self.cancel_event and self.cancel_event.is_set()):
                        break
                    if isinstance(exc, (socket.timeout, TimeoutError)) or "timed out" in str(exc).lower():
                        raise HttpTimeoutError(
                            message=f"Stream from {self.url} timed out while reading response body.",
                            details=str(exc),
                        ) from exc
                    raise HttpConnectionError(
                        message=f"Connection error while reading stream from {self.url}: {exc}",
                        details=str(exc),
                    ) from exc

                if not chunk:
                    break

                yield chunk

                # 3. Check cancellation after read
                if self.cancel_event and self.cancel_event.is_set():
                    self.close()
                    break
        finally:
            self.close()


class HttpClient:
    """Independent streaming HTTP client built purely on urllib.request."""

    def __init__(
        self,
        base_url: str = "",
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
    ):
        self.base_url = base_url.strip()
        self.timeout = timeout
        self.chunk_size = chunk_size

    @staticmethod
    def join_url(base_url: str, endpoint: str) -> str:
        """Deterministically joins base_url and endpoint without double slashes."""
        base = base_url.strip().rstrip("/")
        ep = endpoint.strip().lstrip("/")
        if not base:
            return ep
        if not ep:
            return base
        return f"{base}/{ep}"

    def post(
        self,
        endpoint: str,
        payload: bytes,
        headers: Optional[Mapping[str, str]] = None,
        cancel_event: Optional[threading.Event] = None,
        timeout: Optional[float] = None,
    ) -> HttpResponse:
        """Execute HTTP POST with streaming response.

        Args:
            endpoint: URL path or full URL.
            payload: Raw bytes body to send.
            headers: Optional mapping of HTTP headers.
            cancel_event: Optional threading.Event to signal cancellation.
            timeout: Optional per-request timeout in seconds (defaults to self.timeout).

        Returns:
            HttpResponse object supporting streaming bytes iteration.

        Raises:
            HttpError: When server returns non-2xx status code.
            HttpTimeoutError: When connection or read times out.
            HttpConnectionError: When network/connection fails.
        """
        # 1. Construct target URL
        if endpoint.startswith("http://") or endpoint.startswith("https://"):
            full_url = endpoint
        else:
            full_url = self.join_url(self.base_url, endpoint)

        # 2. Prepare and sanitize headers
        req_headers: Dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }

        if headers:
            for key, val in headers.items():
                k_lower = key.lower()
                if k_lower == "authorization":
                    # Only include Authorization if value is non-empty and not a placeholder
                    cleaned_val = val.strip() if val else ""
                    if cleaned_val and cleaned_val not in ("Bearer", "Bearer None", "None"):
                        req_headers[key] = cleaned_val
                else:
                    req_headers[key] = val

        # 3. Create urllib Request
        req = urllib.request.Request(
            url=full_url,
            data=payload,
            headers=req_headers,
            method="POST",
        )

        effective_timeout = timeout if timeout is not None else self.timeout

        # 4. Execute request through the redirect-safe opener
        try:
            raw_response = _OPENER.open(
                req,
                timeout=effective_timeout,
            )
        except urllib.error.HTTPError as err:
            # Read snippet of error response safely without leaking secrets
            snippet = ""
            try:
                raw_err_body = err.read(MAX_ERROR_SNIPPET_LENGTH)
                snippet = raw_err_body.decode("utf-8", errors="replace").strip()
            except Exception as exc:
                logger.debug("Failed to read HTTP error body snippet: %s", exc)
            finally:
                try:
                    err.close()
                except Exception as exc:
                    logger.debug("Failed to close HTTP error stream: %s", exc)

            raise HttpError(
                status_code=err.code,
                message=str(err.reason),
                headers=dict(err.headers) if err.headers else {},
                body_snippet=snippet,
            ) from err

        except urllib.error.URLError as err:
            reason = err.reason
            reason_str = str(reason)
            if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in reason_str.lower():
                raise HttpTimeoutError(
                    message=f"Request to {full_url} timed out after {effective_timeout}s.",
                    details=reason_str,
                ) from err
            else:
                raise HttpConnectionError(
                    message=f"Failed to connect to {full_url}: {reason_str}",
                    details=reason_str,
                ) from err

        except (socket.timeout, TimeoutError) as err:
            raise HttpTimeoutError(
                message=f"Request to {full_url} timed out after {effective_timeout}s.",
                details=str(err),
            ) from err

        except OSError as err:
            err_str = str(err)
            if "timed out" in err_str.lower():
                raise HttpTimeoutError(
                    message=f"Request to {full_url} timed out after {effective_timeout}s.",
                    details=err_str,
                ) from err
            else:
                raise HttpConnectionError(
                    message=f"Network error connecting to {full_url}: {err_str}",
                    details=err_str,
                ) from err

        # 5. Extract response metadata
        status_code = getattr(raw_response, "status", 200)
        resp_headers = dict(raw_response.headers) if raw_response.headers else {}

        return HttpResponse(
            raw_response=raw_response,
            status_code=status_code,
            headers=resp_headers,
            url=full_url,
            chunk_size=self.chunk_size,
            cancel_event=cancel_event,
        )

    def get(
        self,
        endpoint: str,
        headers: Optional[Mapping[str, str]] = None,
        cancel_event: Optional[threading.Event] = None,
        timeout: Optional[float] = None,
    ) -> HttpResponse:
        """Execute HTTP GET with streaming response (stdlib only)."""
        if endpoint.startswith("http://") or endpoint.startswith("https://"):
            full_url = endpoint
        else:
            full_url = self.join_url(self.base_url, endpoint)
        req_headers: Dict[str, str] = {"Accept": "application/json"}
        if headers:
            req_headers.update(dict(headers))
        req = urllib.request.Request(url=full_url, headers=req_headers, method="GET")
        effective_timeout = timeout if timeout is not None else self.timeout
        try:
            raw_response = _OPENER.open(req, timeout=effective_timeout)
        except urllib.error.HTTPError as err:
            snippet = ""
            try:
                snippet = err.read(MAX_ERROR_SNIPPET_LENGTH).decode("utf-8", errors="replace").strip()
            except Exception as exc:
                logger.debug("Failed to read HTTP error body snippet: %s", exc)
            finally:
                try:
                    err.close()
                except Exception as exc:
                    logger.debug("Failed to close HTTP error stream: %s", exc)
            raise HttpError(status_code=err.code, message=str(err.reason),
                            headers=dict(err.headers) if err.headers else {}, body_snippet=snippet) from err
        except urllib.error.URLError as err:
            reason_str = str(err.reason)
            if isinstance(err.reason, (socket.timeout, TimeoutError)) or "timed out" in reason_str.lower():
                raise HttpTimeoutError(message=f"Request to {full_url} timed out after {effective_timeout}s.",
                                       details=reason_str) from err
            raise HttpConnectionError(message=f"Failed to connect to {full_url}: {reason_str}",
                                      details=reason_str) from err
        except (socket.timeout, TimeoutError) as err:
            raise HttpTimeoutError(message=f"Request to {full_url} timed out after {effective_timeout}s.",
                                   details=str(err)) from err
        except OSError as err:
            err_str = str(err)
            if "timed out" in err_str.lower():
                raise HttpTimeoutError(message=f"Request to {full_url} timed out after {effective_timeout}s.",
                                       details=err_str) from err
            raise HttpConnectionError(message=f"Network error connecting to {full_url}: {err_str}",
                                      details=err_str) from err
        status_code = getattr(raw_response, "status", 200)
        resp_headers = dict(raw_response.headers) if raw_response.headers else {}
        return HttpResponse(raw_response=raw_response, status_code=status_code, headers=resp_headers,
                            url=full_url, chunk_size=self.chunk_size, cancel_event=cancel_event)

    def get_json(
        self,
        endpoint: str,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Dict:
        """GET + read full body as JSON dict (for small metadata calls)."""
        import json as _json
        resp = self.get(endpoint=endpoint, headers=headers, timeout=timeout)
        with resp:
            raw = b"".join(bytes(c) for c in resp)
        return _json.loads(raw.decode("utf-8"))
