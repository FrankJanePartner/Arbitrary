# Aerodrome classic adapter review

Research date: 2026-12-17. This is an implementation and local mock validation review, not deployment approval or a liquidity/profitability assertion. No RPC, fork, signing, deployment, VPS access or fund movement was performed.

The statement above describes the initial adapter research. Subsequent coordinator
validation passed a real-router isolated Base fork at block 71662726, including
exact quote/swap behavior and principal/treasury rollback. See the
[lifecycle evidence and limitations](OWN_CAPITAL_LIFECYCLE_2026-12-17.md).

## Official deployment and interface evidence

- [Aerodrome official deployment table](https://github.com/aerodrome-finance/contracts/blob/main/README.md): Base chain 8453 classic Router `0xcF77a3Ba9A5CA399B7c97c74d54e5b1Beb874E43`; PoolFactory `0x420DD381b31aEf6683db6B902084cB0FFECe40Da`; FactoryRegistry `0x5C3F18F06CC09CA1910767A34a20F771039E37C0`.
- [Official IRouter](https://github.com/aerodrome-finance/contracts/blob/main/contracts/interfaces/IRouter.sol): Route is `(address from,address to,bool stable,address factory)`. Read ABI: `defaultFactory()(address)` and `getAmountsOut(uint256,(address,address,bool,address)[])(uint256[])`. Swap ABI: `swapExactTokensForTokens(uint256,uint256,(address,address,bool,address)[],address,uint256)(uint256[])`.
- [Official Router implementation](https://github.com/aerodrome-finance/contracts/blob/main/contracts/Router.sol): `defaultFactory` is immutable, initialized from constructor `_factory`. `poolFor` checks the factory registry. `getAmountsOut` uses each pool's `getAmountOut`; the amount is not adequately modeled by a universal constant fee formula. A missing pool can produce zero output in the returned quote array; reject zero quotes.
- [Official factory interface](https://github.com/aerodrome-finance/contracts/blob/main/contracts/interfaces/factories/IPoolFactory.sol): pool discovery uses `getPool(address,address,bool)(address)`. Confirm token identities, stable flag, code and size-specific quotes before enabling a route.

These are current official mutable repository references retrieved on the research date. Deployment documentation does not prove current bytecode or liquidity; no such live verification was performed.

## Restricted execution design

Only OwnCapitalExecutor supports kind 3. The existing six-field Hop tuple is unchanged; its `fee` field encodes exactly 0 for volatile or 1 for stable. This field is a pool selector, not a fee tier. Values greater than 1 revert before funding. FlashArbitrageExecutor is unchanged.

Registration of kind 3 and each adapter invocation require Base chain 8453, the canonical router address and its canonical `defaultFactory`. Every adapter call constructs exactly one Route with the explicit canonical factory; callers cannot supply a route factory or recipient. Recipient is always the executor. Router revocation remains possible if a later factory check fails. Existing token/router allowlists, owner-only configuration, operator authorization, pause, amount cap, deadline, replay prevention, reentrancy guard, input/output balance checks and incremental customer profit settlement apply.

The implementation deliberately excludes Slipstream, alternative factories, arbitrary Solidly forks, fee-on-transfer/rebasing tokens and native ETH swaps. Canonical address checks constrain routing but are not a substitute for deployed-code verification before real use. Owner-authorized generic V2/V3 routers remain a separate trust boundary.

## Verification

`forge test --match-contract OwnCapitalAerodromeTest`: 12 tests passed, including 256 treasury fuzz runs. Tests etch an ABI-specific mock at the canonical address on a locally selected Base chain ID; they do not imply mainnet router execution. Coverage includes stable and volatile paths, principal/customer/merchant settlement, approval cleanup, pre-existing treasury preservation, rollback and intent recovery, bad selectors/kinds/chains/routers/defaultFactory, revocation, pause, allowlists, authorization, fabricated return values, under-spending, slippage, replay and authorized-router reentrancy.

No gas savings are claimed. Forge mock gas figures are not matched replay measurements.

## Velodrome documentary assessment

[Velodrome official IRouter](https://github.com/velodrome-finance/contracts/blob/main/contracts/interfaces/IRouter.sol) has the same four-field Route and matching classic `defaultFactory`, `getAmountsOut` and `swapExactTokensForTokens` signatures. That makes this call shape reusable in a future separately reviewed adapter. The implemented adapter rejects Velodrome addresses and chains by design; no Velodrome deployment or live liquidity was verified. Older three-field Solidly routes and Slipstream interfaces must not be inferred compatible.
