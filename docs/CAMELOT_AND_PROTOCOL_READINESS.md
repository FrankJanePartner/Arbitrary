# Protocol and deployment preparation readiness

Reviewed 2026-12-17. This document authorizes no deployment, signing, funding, mainnet
transaction or trust-registry insertion. Documented addresses establish neither present
liquidity nor bytecode identity. Independent contract/adapter security review, pinned
bytecode, role verification and local fork execution remain mandatory.

## Camelot: Arbitrum One (42161)

[Official current deployment table](https://docs.camelot.exchange/contracts/arbitrum/one-mainnet/)
distinguishes three protocols:

| Protocol | Factory | Router | Quoter |
|---|---|---|---|
| V2 | `0x6EcCab422D763aC031210895C81787E87B43A652` | `0xc873fEcbd354f5A56E00E710B90EF4201db2448d` | pair/router-specific |
| V3 Algebra | `0x1a3c9B1d2F0529D97f2afC5136Cc23e58f1FD35B` | `0x1F721E2E82F6676FCE4eA07A5958cF098D339e18` | `0x0Fc73040b26E9bC8514fA028D998E73A254Fa76E` |
| V4 Algebra | `0xBefC4b405041c5833f53412fF997ed2f697a2f37` | `0x4ee15342d6Deb297c3A2aA7CFFd451f788675F53` | `0xFe24b2cDfF01B644995bc248bA8497467d688F7B` |

**V2: BLOCKED for existing Router02 kind0.** The official project's
[Paladin audit, section 2.11](https://paladinsec.co/assets/audits/20221030_Paladin_Camelot_Final_Report.pdf)
documents removal of normal Router02 swaps and an additional referrer parameter.
The documented source location is
[CamelotRouter.sol](https://github.com/CamelotLabs/periphery/blob/main/contracts/CamelotRouter.sol).
That repository and current explorer source were inaccessible during this review;
therefore this review does not claim a verified current ABI. A likely restricted
adapter target, pending source and deployed ABI verification, is:

```solidity
function swapExactTokensForTokensSupportingFeeOnTransferTokens(
    uint256 amountIn, uint256 amountOutMin, address[] calldata path,
    address to, address referrer, uint256 deadline
) external;
```

Restriction proposal: two-token path only, `to = address(this)`, zero referrer,
non-taxed allowlisted ERC20s, bounded exact approvals/reset and balance-delta checks.
The function's fee-on-transfer name must not expand the executor's permitted token
behavior. Do not assume 997/1000 reserve math: fees and stable/volatile pricing differ.
No executable Python quote implementation is supplied because current pair quote
and reserve ABIs were not verified. Before implementation verify factory.getPair,
pair.factory/token0/token1, pricing mode, fee getters, reserve tuple and pair quote
ABI at a single canonical block, then compare quote against fork swap output.

**V3 and V4: BLOCKED for existing Uniswap V3 adapters and QuoterV2.** Algebra
dynamic fees, factory lookup and router/quoter tuples require a dedicated review.
Do not treat the V4 router as V3, infer a uint24 fee path, or copy a Uniswap pool
init-code hash. The official table gives different hashes for each protocol.

## LFJ / Trader Joe Liquidity Book

**BLOCKED for existing V2/V3 adapters.** Official [LBRouter interface documentation](https://developers.lfj.gg/contracts/lbrouter),
[swap guide](https://developers.lfj.gg/guides/swap-tokens) and
[quote guide](https://developers.lfj.gg/guides/best-quote) describe bin-step and
version-aware paths. Quote output includes route, binSteps, versions and amounts.
Execution uses `swapExactTokensForTokens(uint256,uint256,Path,address,uint256)`;
Path contains pairBinSteps, versions and tokenPath. The tuple selector must be
derived from the particular verified ILBRouter version, not this descriptive name.
[Official deployment directory](https://docs.lfj.gg/lfj-dex/contracts) could not be
retrieved in this review. No LFJ deployed address is admitted as verified here.
This is an explicit deployment-identity blocker, not an invitation to use an
aggregator's address. The [official liquidity guide](https://developers.lfj.gg/guides/add-remove-liquidity)
warns that version compatibility must be checked even when an ABI is unchanged.
A restricted adapter would allow one reviewed LB version, an allowlisted pair/bin
step, exact approvals and balance deltas, and independently verified LBQuoter.

## Curve Router NG

[Official repository deployment list](https://github.com/curvefi/curve-router-ng/blob/master/README.md)
currently documents these Router NG deployments:

| Chain | Router |
|---|---|
| Ethereum 1 | `0x45312ea0eFf7E09C83CBE249fa1d7598c4C8cd4e` |
| Optimism 10 | `0x0DCDED3545D565bA3B19E683431381007245d983` |
| Polygon 137 | `0x0DCDED3545D565bA3B19E683431381007245d983` |
| Avalanche 43114 | `0x0DCDED3545D565bA3B19E683431381007245d983` |
| Arbitrum 42161 | `0x2191718CD32d02B8E60BAdFFeA33E4B5DD9A0A0D` |
| Base 8453 | `0x4f37A9d177470499A2dD084621020b023fcffc1F` |

Use the exact Router NG generation above; newer directory entries may represent
another router generation. [Official interface description](https://resources.curve.finance/developer/router/curve-router-ng)
specifies `exchange(address[11],uint256[5][5],uint256,uint256,address[5],address)`
(default arguments generate overloads), with alternating token/pool route entries,
coin indices and swap/pool types. Quotes use generation-specific `get_dy` overloads.
ABI source is the [official repository](https://github.com/curvefi/curve-router-ng).
**BLOCKED:** no generic Router02/V3 compatibility. A future adapter should initially
support one reviewed plain ERC20 pool, no zaps, LP mint/burn, native currency,
rebasing or arbitrary swap types. Verify pool coins, indices, implementation and
quote/execute agreement on a fork. There is no single universal Curve factory or
Uniswap-style quoter to substitute into the current registry.

## Unsigned reproducible deployment preparation

`scripts/own-capital-deployment-check.py --config FILE --artifact FILE
--artifact-sha256 HEX` is offline. Artifact SHA256 must be independently reviewed;
pinning an untrusted artifact does not make it safe. It validates constructor shape,
nonempty linked bytecode and compiler immutable masks. It never signs, broadcasts,
inserts trust metadata or unpauses. `--estimate --rpc-env ENV --gas-ceiling N`
explicitly permits only chain identity and bounded unsigned creation estimate calls.
No defaults supply roles or executor addresses. Distinct nonzero roles are required.

Configuration fields: chain_id, funder, operator, merchant, merchant_fee_bps;
optional executor plus explicit tokens [{address,cap_raw,approval_raw}], routers
[{address,kind}], max_principal_raw. Token allowance never exceeds cap, cap never
exceeds the explicit principal ceiling; approvals include zero-reset first.
The current helper accepts reviewed legacy adapter kinds 0..2 only.

For integration with own-capital-replay: compile the reviewed source, record SHA256,
create plan with ephemeral fork roles, deploy only on the isolated local fork,
check receipt success and deployed address, verify artifact runtime mask plus exact
runtime codehash using `verify_runtime(code, artifact, Deployment)`, then read all
immutable role/fee getters, owner/pendingOwner, and `paused() == true`. Mask matching
alone does not validate immutable values. Apply reviewed token/router configuration
locally, check caps/allowances and role authorization, then local-only unpause and
bounded replay. Independently reconcile receipts and balances. Any real deployment,
funding or unpause needs explicit authorization and independent security review.

`cost_and_funding` calculates execution gas ceiling and native/token shortfalls with
an explicit reserve. Additional OP/Arbitrum chain charges are **excluded**, so this
calculation is not a full-chain funding recommendation. Gas estimate success does
not establish profitability, deployment safety or adequate future gas balances.
