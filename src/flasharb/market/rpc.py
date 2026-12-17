import asyncio
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import os
import random
import time
import httpx
from eth_abi import encode, decode
from web3 import Web3


class RpcError(RuntimeError):
    pass


class RpcQuotaExceeded(RpcError):
    """The application's persistent local per-chain/day request budget is exhausted."""


class RpcRateLimited(RpcError):
    def __init__(self, message, retry_after=0):
        super().__init__(message)
        self.retry_after = max(0.0, float(retry_after))


class RpcProviderQuotaExceeded(RpcRateLimited):
    """Provider credits exhausted; retry only after the persisted cooldown."""


def _retry_delay(attempt, headers=None):
    """Return Retry-After when valid, otherwise capped exponential backoff with jitter."""
    if headers:
        value = headers.get("Retry-After")
        if value:
            try:
                return max(0.0, float(value))
            except ValueError:
                try:
                    parsed = parsedate_to_datetime(value)
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    return max(0.0, (parsed - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    pass
    return min(30.0, 2**attempt) + random.uniform(0.0, 0.25)


def validate_head(block, max_age, now=None):
    now = int(time.time()) if now is None else now
    age = now - int(block["timestamp"], 16)
    if age < -15 or age > max_age:
        raise ValueError("stale chain head")


class RpcClient:
    def __init__(self, url, chain_id, rps=5, daily_calls=10000, transport=None, store=None,
                 max_attempts=3):
        self.store = store
        self.owns_store = False
        self._url = url
        self.chain_id = chain_id
        self.rps = rps
        self.daily_calls = daily_calls
        if not 1 <= max_attempts <= 3:
            raise ValueError("RPC attempts must be between 1 and 3")
        self.max_attempts = max_attempts
        self.session_call_limit = None
        self._session_calls = 0
        # calls counts JSON-RPC request items, including provider retries.
        self.calls = 0
        self.http_attempts = 0
        self.batch_http_attempts = 0
        self.successful_calls = 0
        self.failed_calls = 0
        self.retries = 0
        self.rate_limited_calls = 0
        self.cached_reads = 0
        self._read_cache = OrderedDict()
        self._head_hash = None
        self.methods = Counter()
        self.last_error = None
        self._day = int(time.time() // 86400)
        self._next = 0.0
        self._lock = asyncio.Lock()
        self._provider_cooldown_until = 0.0
        self._last_chain_check = 0.0
        self.chain_check_seconds = 300
        self.client = httpx.AsyncClient(timeout=15, transport=transport)

    def __repr__(self):
        return f"RpcClient(chain_id={self.chain_id})"

    async def close(self):
        await self.client.aclose()
        if self.owns_store:
            self.store.close()

    @staticmethod
    def utc_day():
        return int(time.time() // 86400)

    @staticmethod
    def quota_reset_timestamp(day=None):
        day = RpcClient.utc_day() if day is None else day
        return datetime.fromtimestamp((day + 1) * 86400, timezone.utc).isoformat()

    def usage_snapshot(self):
        day = self.utc_day()
        used = self.calls
        if self.store is not None:
            used = self.store.get_state(f"rpc-quota:{self.chain_id}:{day}", 0)
        return {
            "scope": "local_per_chain_utc_day",
            "day_utc": datetime.fromtimestamp(day * 86400, timezone.utc).date().isoformat(),
            "used": used,
            "limit": self.daily_calls,
            "remaining": max(0, self.daily_calls - used),
            "resets_at": self.quota_reset_timestamp(day),
            "http_attempts": self.http_attempts,
            "request_units": self._session_calls,
            "quota_unit": "JSON-RPC items, including retries",
            "batch_http_attempts": self.batch_http_attempts,
            "successful": self.successful_calls,
            "failed": self.failed_calls,
            "retries": self.retries,
            "provider_rate_limits": self.rate_limited_calls,
            "cached_reads": self.cached_reads,
            "methods": dict(self.methods),
        }

    async def _reserve_request(self, method, methods=None):
        methods = methods or [method]
        count = len(methods)
        async with self._lock:
            if self.session_call_limit is not None and self._session_calls + count > self.session_call_limit:
                raise RpcQuotaExceeded("RPC session request limit reached")
            if self.store is not None:
                cooldown = self.store.get_state(f"rpc-cooldown:{self.chain_id}", {})
                remaining = cooldown.get("until", 0) - time.time()
                if remaining > 0:
                    error = RpcProviderQuotaExceeded if cooldown.get("quota") else RpcRateLimited
                    raise error("RPC provider cooldown active", retry_after=remaining)
            now_mono = time.monotonic()
            if now_mono < self._provider_cooldown_until:
                raise RpcRateLimited(
                    "RPC provider cooldown active",
                    retry_after=self._provider_cooldown_until - now_mono,
                )
            day = self.utc_day()
            if day != self._day:
                self.calls = 0
                self._day = day
            if self.store is not None:
                with self.store.atomic():
                    key = f"rpc-quota:{self.chain_id}:{day}"
                    used = self.store.get_state(key, 0)
                    if used + count > self.daily_calls:
                        raise RpcQuotaExceeded("RPC daily request limit reached")
                    self.store.set_state(key, used + count)
            elif self.calls + count > self.daily_calls:
                raise RpcQuotaExceeded("RPC daily request limit reached")
            await asyncio.sleep(max(0, self._next - time.monotonic()))
            self._next = time.monotonic() + count / self.rps
            self.calls += count
            self._session_calls += count
            self.methods.update(methods)

    async def _backoff(self, delay):
        self.retries += 1
        await asyncio.sleep(delay)

    def _cooldown(self, delay, quota=False):
        if self.store is not None:
            with self.store.atomic():
                now = time.time()
                current = self.store.get_state(f"rpc-cooldown:{self.chain_id}", {})
                delay = max(delay, current.get("until", 0) - now)
                quota = quota or (current.get("quota", False) and current.get("until", 0) > now)
                self.store.set_state(f"rpc-cooldown:{self.chain_id}",
                                     {"until": now + delay, "quota": quota})
        self._provider_cooldown_until = max(
            self._provider_cooldown_until, time.monotonic() + delay
        )

    async def call(self, method, params):
        for attempt in range(self.max_attempts):
            await self._reserve_request(method)
            try:
                self.http_attempts += 1
                response = await self.client.post(
                    self._url,
                    json={"jsonrpc": "2.0", "id": self.calls, "method": method, "params": params},
                )
                try:
                    body = response.json()
                except ValueError:
                    body = {}
                provider_error = body.get("error") if isinstance(body, dict) else None
                if isinstance(provider_error, dict):
                    message = str(provider_error.get("message", "")).lower()
                    if any(term in message for term in (
                        "daily", "monthly", "quota", "credits exhausted", "credits exceeded",
                        "compute units exceeded", "request limit reached", "request limit exceeded",
                    )):
                        delay = max(3600, _retry_delay(attempt, response.headers))
                        self._cooldown(delay, quota=True)
                        self.last_error = "provider_quota_exhausted"
                        self.failed_calls += 1
                        raise RpcProviderQuotaExceeded("RPC provider quota exhausted", delay)
                if response.status_code == 429:
                    self.rate_limited_calls += 1
                    delay = _retry_delay(attempt, response.headers)
                    self._cooldown(delay)
                    self.last_error = "provider_http_429"
                    if attempt == self.max_attempts - 1 or delay > 30:
                        self.failed_calls += 1
                        raise RpcRateLimited(
                            "RPC provider rate limit (HTTP 429)", retry_after=delay
                        )
                    await self._backoff(delay)
                    continue
                if response.status_code >= 500:
                    if attempt == self.max_attempts - 1:
                        self.failed_calls += 1
                        self.last_error = f"provider_http_{response.status_code}"
                        raise RpcError(f"{method} RPC provider unavailable (HTTP {response.status_code})")
                    await self._backoff(_retry_delay(attempt))
                    continue
                if response.status_code >= 400:
                    self.failed_calls += 1
                    self.last_error = f"provider_http_{response.status_code}"
                    raise RpcError(f"{method} RPC provider rejected request (HTTP {response.status_code})")
                if not isinstance(body, dict):
                    raise ValueError("invalid JSON-RPC response")
                if "error" in body:
                    # Do not expose provider messages which may echo credential-bearing URLs.
                    provider_error = body["error"] if isinstance(body["error"], dict) else {}
                    code = provider_error.get("code", "unknown")
                    code = code if isinstance(code, int) else "unknown"
                    message = str(provider_error.get("message", "")).lower()
                    if code in (-32005, -32016, 429) or "rate limit" in message or "too many requests" in message:
                        self.rate_limited_calls += 1
                        delay = _retry_delay(attempt)
                        self._cooldown(delay)
                        self.last_error = "provider_jsonrpc_rate_limit"
                        if attempt == self.max_attempts - 1 or delay > 30:
                            self.failed_calls += 1
                            raise RpcRateLimited(
                                f"{method} RPC provider rate limit (JSON-RPC code {code})",
                                retry_after=delay,
                            )
                        await self._backoff(delay)
                        continue
                    self.failed_calls += 1
                    self.last_error = f"provider_jsonrpc_{code}"
                    raise RpcError(f"{method} RPC error code {code}")
                self.successful_calls += 1
                self.last_error = None
                return body["result"]
            except (RpcQuotaExceeded, RpcRateLimited):
                raise
            except RpcError:
                raise
            except httpx.HTTPStatusError as error:
                if attempt == self.max_attempts - 1:
                    self.failed_calls += 1
                    self.last_error = f"provider_http_{error.response.status_code}"
                    raise RpcError(
                        f"{method} RPC provider unavailable (HTTP {error.response.status_code})"
                    ) from None
                await self._backoff(_retry_delay(attempt, error.response.headers))
            except (httpx.HTTPError, ValueError, KeyError):
                if attempt == self.max_attempts - 1:
                    self.failed_calls += 1
                    self.last_error = "provider_transport_or_response_error"
                    raise RpcError(f"{method} unavailable after {self.max_attempts} attempts") from None
                await self._backoff(_retry_delay(attempt))

    async def batch_calls(self, requests):
        """Opt-in bounded read batch. Every item consumes quota; no implicit retry/fallback."""
        allowed = {"eth_chainId", "eth_blockNumber", "eth_getBlockByNumber", "eth_getBlockByHash",
                   "eth_getCode", "eth_getBalance", "eth_getStorageAt", "eth_call",
                   "eth_estimateGas", "eth_getTransactionCount", "eth_gasPrice",
                   "eth_maxPriorityFeePerGas", "eth_getTransactionReceipt"}
        if not 1 <= len(requests) <= 20 or any(m not in allowed for m, _ in requests):
            raise ValueError("batch requires one to twenty allowlisted read methods")
        await self._reserve_request("batch", [method for method, _ in requests])
        self.http_attempts += 1
        self.batch_http_attempts += 1
        payload = [{"jsonrpc": "2.0", "id": i, "method": method, "params": params}
                   for i, (method, params) in enumerate(requests)]
        try:
            response = await self.client.post(self._url, json=payload)
            try:
                body = response.json()
            except ValueError:
                if response.status_code != 429:
                    raise
                body = {}
            errors = [x.get("error", {}) for x in (body if isinstance(body, list) else [body])
                      if isinstance(x, dict) and isinstance(x.get("error"), dict)]
            for error in errors:
                message = str(error.get("message", "")).lower()
                if any(s in message for s in ("daily", "monthly", "quota", "credits exhausted",
                        "credits exceeded", "request limit reached", "request limit exceeded",
                        "compute units exceeded")):
                    delay = max(3600, _retry_delay(0, response.headers))
                    self._cooldown(delay, quota=True)
                    raise RpcProviderQuotaExceeded("RPC provider quota exhausted", delay)
            if response.status_code == 429 or any(
                x.get("code") in (-32005, -32016, 429) or "rate limit" in str(x.get("message", "")).lower()
                for x in errors
            ):
                self.rate_limited_calls += len(requests)
                delay = max(30, _retry_delay(0, response.headers))
                self._cooldown(delay)
                raise RpcRateLimited("RPC read batch rate limited", delay)
            if response.status_code != 200:
                raise RpcError(f"RPC batch rejected (HTTP {response.status_code})")
            if not isinstance(body, list) or len(body) != len(payload):
                raise RpcError("RPC batch response shape mismatch")
            by_id = {}
            for item in body:
                if (not isinstance(item, dict) or type(item.get("id")) is not int
                        or item["id"] not in range(len(payload)) or item["id"] in by_id
                        or "error" in item or "result" not in item):
                    raise RpcError("RPC batch result rejected or IDs mismatch")
                by_id[item["id"]] = item["result"]
            self.successful_calls += len(requests)
            return [by_id[i] for i in range(len(payload))]
        except RpcError:
            self.failed_calls += len(requests)
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            self.failed_calls += len(requests)
            raise RpcError("RPC batch transport or response failure") from None

    async def contract_call(self, to, signature, types, args, outputs, block="latest"):
        data = Web3.keccak(text=signature)[:4] + encode(types, args)
        tag = hex(block) if isinstance(block, int) else block
        key = (to.lower(), data, tuple(outputs), tag)
        pinned = isinstance(block, int) or (isinstance(block, str) and block.startswith("0x"))
        if pinned and key in self._read_cache:
            self.cached_reads += 1
            return self._read_cache[key]
        result = await self.call(
            "eth_call",
            [
                {"to": Web3.to_checksum_address(to), "data": "0x" + data.hex()},
                tag,
            ],
        )
        decoded = decode(outputs, bytes.fromhex(result[2:]))
        if pinned:
            self._read_cache[key] = decoded
            if len(self._read_cache) > 512:
                self._read_cache.popitem(last=False)
        return decoded

    async def check_chain(self, force=False):
        if (
            not force
            and self._last_chain_check
            and time.monotonic() - self._last_chain_check < self.chain_check_seconds
        ):
            return
        if int(await self.call("eth_chainId", []), 16) != self.chain_id:
            raise RpcError("wrong chain_id")
        self._last_chain_check = time.monotonic()

    async def head(self, max_age=60):
        await self.check_chain()
        head = await self.call("eth_getBlockByNumber", ["latest", False])
        validate_head(head, max_age)
        if head.get("hash") != self._head_hash:
            self._read_cache.clear()
            self._head_hash = head.get("hash")
        return head


def from_config(chain, app, store=None):
    url = os.environ.get(chain.rpc_env)
    if not url:
        raise RpcError(f"Missing {chain.rpc_env}")
    if not url.startswith(("http://127.0.0.1:", "http://localhost:", "https://")):
        raise RpcError("RPC must use HTTPS or local HTTP")
    owns_store = store is None
    if owns_store:
        from pathlib import Path
        from ..storage.db import Store

        store = Store(Path(app.data_dir) / "arbitrary.db")
    client = RpcClient(url, chain.chain_id, app.rpc_rps, app.rpc_daily_calls, store=store)
    client.owns_store = owns_store
    return client
