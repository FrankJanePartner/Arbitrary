import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location('capital_balances',
                                            Path('scripts/capital-balances.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.mark.asyncio
async def test_balance_probe_pins_block_and_never_sends_or_approves(monkeypatch):
    wallet = '0x' + '11'*20
    token = SimpleNamespace(address='0x' + '22'*20, loan=True, decimals=6, symbol='USDC')
    chain = SimpleNamespace(chain_id=137, name='Polygon', native_symbol='POL',
                            operator=wallet, tokens=[token])
    seen = []

    class RPC:
        closed = False
        async def check_chain(self):
            seen.append('check_chain')
        async def call(self, method, args):
            seen.append((method, args))
            assert method in ('eth_blockNumber', 'eth_getBalance')
            return '0x7b' if method == 'eth_blockNumber' else hex(10**18)
        async def contract_call(self, to, signature, types, args, outputs, block):
            seen.append((signature, block))
            assert signature in ('decimals()', 'balanceOf(address)')
            return (6,) if signature == 'decimals()' else (29_000_000,)
        def usage_snapshot(self):
            return {'http_attempts': 5}
        async def close(self):
            self.closed = True

    rpc = RPC()
    monkeypatch.setattr(module, 'from_config', lambda *args: rpc)
    result = await module.inspect_chain(chain, object())
    assert result['status'] == 'BALANCES_READ' and not result['own_capital_ready']
    assert result['native_gas']['amount'] == '1'
    assert result['trading_tokens'][0]['amount'] == '29'
    assert ('decimals()', 123) in seen and ('balanceOf(address)', 123) in seen
    assert ('eth_getBalance', [wallet, '0x7b']) in seen
    assert rpc.session_call_limit == 8 and rpc.max_attempts == 1 and rpc.closed


@pytest.mark.asyncio
async def test_probe_errors_do_not_leak_provider_credentials(monkeypatch):
    chain = SimpleNamespace(chain_id=137, name='Polygon', operator='0x'+'11'*20)
    def broken(*args):
        raise RuntimeError('https://secret-key@example.com/rpc')
    monkeypatch.setattr(module, 'from_config', broken)
    result = await module.inspect_chain(chain, object())
    assert result['status'] == 'BLOCKED'
    assert result['reason'] == 'RuntimeError' and 'secret' not in str(result)
