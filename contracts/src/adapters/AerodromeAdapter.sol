// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.30;

interface IAerodromeRouter {
    struct Route { address from; address to; bool stable; address factory; }
    function defaultFactory() external view returns (address);
    function swapExactTokensForTokens(uint256 amountIn, uint256 amountOutMin,
        Route[] calldata routes, address to, uint256 deadline) external returns (uint256[] memory);
}

/// @notice Base classic pools only; not Slipstream or arbitrary Solidly forks.
library AerodromeAdapter {
    address internal constant ROUTER = 0xcF77a3Ba9A5CA399B7c97c74d54e5b1Beb874E43;
    address internal constant FACTORY = 0x420DD381b31aEf6683db6B902084cB0FFECe40Da;
    error InvalidAerodrome();

    function validate(address router) internal view {
        if (block.chainid != 8453 || router != ROUTER || router.code.length == 0
            || IAerodromeRouter(router).defaultFactory() != FACTORY) revert InvalidAerodrome();
    }

    function swap(address router, address input, address output, uint24 stable,
        uint256 amount, uint256 minimum, uint256 deadline) internal {
        validate(router);
        if (stable > 1) revert InvalidAerodrome();
        IAerodromeRouter.Route[] memory routes = new IAerodromeRouter.Route[](1);
        routes[0] = IAerodromeRouter.Route(input, output, stable == 1, FACTORY);
        IAerodromeRouter(router).swapExactTokensForTokens(amount, minimum, routes, address(this), deadline);
    }
}
