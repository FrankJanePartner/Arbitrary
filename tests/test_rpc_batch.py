import json

import httpx
import pytest

from flasharb.market.rpc import (RpcClient, RpcError, RpcQuotaExceeded, RpcRateLimited,
                                RpcProviderQuotaExceeded)
from flasharb.storage.db import Store


@pytest.mark.asyncio
async def test_batch_maps_out_of_order_ids_and_counts_every_item_persistently(tmp_path):
    requests = []
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        return httpx.Response(200, json=[{"id": item["id"], "result": item["params"][0]}
                                         for item in reversed(body)])
    store = Store(tmp_path / "db")
    rpc = RpcClient("https://example.test/private", 1, rps=1000, daily_calls=2,
                    store=store, transport=httpx.MockTransport(respond))
    result = await rpc.batch_calls([("eth_getCode", ["0xaa", "0x1"]),
                                    ("eth_getCode", ["0xbb", "0x1"])])
    assert result == ["0xaa", "0xbb"]
    usage = rpc.usage_snapshot()
    assert usage["used"] == usage["request_units"] == 2
    assert usage["http_attempts"] == 1
    with pytest.raises(RpcQuotaExceeded):
        await rpc.call("eth_chainId", [])
    assert len(requests) == 1
    await rpc.close()
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [[], [{"id": 0, "result": "0x1"}]*2,
    [{"id": 99, "result": "0x1"}], {"result": "0x1"}])
async def test_bad_batch_ids_and_shapes_are_rejected(response):
    rpc = RpcClient("https://private.test", 1, transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=response)))
    with pytest.raises(RpcError):
        await rpc.batch_calls([("eth_chainId", [])])
    await rpc.close()


@pytest.mark.asyncio
async def test_batch_budget_is_reserved_atomically_before_any_network_request():
    def unexpected(_):
        raise AssertionError("budget must prevent sending")
    rpc = RpcClient("https://private.test", 1, transport=httpx.MockTransport(unexpected))
    rpc.session_call_limit = 1
    with pytest.raises(RpcQuotaExceeded):
        await rpc.batch_calls([("eth_chainId", []), ("eth_blockNumber", [])])
    assert rpc.calls == 0
    with pytest.raises(ValueError):
        await rpc.batch_calls([("eth_sendRawTransaction", ["0xdead"])])
    await rpc.close()


@pytest.mark.asyncio
async def test_batch_rate_limit_does_not_retry_or_expose_provider_text():
    rpc = RpcClient("https://private.test", 1, transport=httpx.MockTransport(
        lambda _: httpx.Response(429, headers={"Retry-After": "3600"},
                                json={"error": {"message": "https://secret/key"}})))
    with pytest.raises(RpcRateLimited) as exc:
        await rpc.batch_calls([("eth_chainId", [])])
    assert "secret" not in str(exc.value)
    assert rpc.usage_snapshot()["http_attempts"] == 1 and rpc.retries == 0
    await rpc.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 429])
async def test_batch_provider_quota_exhaustion_retains_long_persisted_cooldown(tmp_path, status):
    store = Store(tmp_path / "quota.db")
    rpc = RpcClient("https://private.test/key", 1, store=store, transport=httpx.MockTransport(
        lambda _: httpx.Response(status, json={"error":{"code":429,
            "message":"daily request limit exceeded https://private/key"}})))
    with pytest.raises(RpcProviderQuotaExceeded) as error:
        await rpc.batch_calls([("eth_chainId", [])])
    assert error.value.retry_after >= 3600
    assert "private" not in str(error.value)
    assert store.get_state("rpc-cooldown:1")["quota"]
    await rpc.close()
    store.close()


@pytest.mark.asyncio
async def test_batch_non_json_429_still_backs_off():
    rpc = RpcClient("https://private.test/key", 1, transport=httpx.MockTransport(
        lambda _: httpx.Response(429, text="private provider throttle")))
    with pytest.raises(RpcRateLimited):
        await rpc.batch_calls([("eth_chainId", [])])
    assert rpc.usage_snapshot()["http_attempts"] == 1
    await rpc.close()
