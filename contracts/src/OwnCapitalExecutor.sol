// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.30;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {Ownable2Step} from "@openzeppelin/contracts/access/Ownable2Step.sol";
import {V2Adapter} from "./adapters/V2Adapter.sol";
import {V3Adapter} from "./adapters/V3Adapter.sol";
import {AerodromeAdapter} from "./adapters/AerodromeAdapter.sol";

/// @notice Separate self-funded executor. Not an Aave receiver or flash-loan replacement.
/// @dev Standard non-rebasing ERC20s only. Token profit does not guarantee profit after gas.
contract OwnCapitalExecutor is Ownable2Step {
    using SafeERC20 for IERC20;
    struct Hop {
        uint8 kind;
        address router;
        address tokenIn;
        address tokenOut;
        uint24 fee;
        uint256 minOut;
    }
    address public immutable funder;
    address public immutable merchant;
    uint16 public immutable merchantFeeBps;
    address public operator;
    bool public paused = true;
    bool private entered;
    mapping(address => bool) public tokens;
    mapping(address => uint256) public maxTradeAmount;
    mapping(address => uint8) public routerKind;
    mapping(bytes32 => bool) public usedIntents;

    error Invalid();
    error Unauthorized();
    error Unprofitable();
    event Executed(bytes32 indexed intentId, address indexed asset, address indexed funder,
                   uint256 principal, uint256 customerProfit, uint256 merchantAmount);
    event ConfigurationChanged(bytes32 indexed kind, address indexed target, uint256 value);

    modifier idle() {
        if (entered) revert Invalid();
        _;
    }

    constructor(address funder_, address operator_, address merchant_, uint16 feeBps_)
        Ownable(funder_)
    {
        if (operator_ == address(0) || funder_ == address(this) || merchant_ == address(this)
            || feeBps_ > 1000 || (feeBps_ > 0 && merchant_ == address(0))) revert Invalid();
        funder = funder_;
        operator = operator_;
        merchant = merchant_;
        merchantFeeBps = feeBps_;
    }

    function setPaused(bool value) external onlyOwner idle {
        paused = value;
        emit ConfigurationChanged("paused", address(0), value ? 1 : 0);
    }
    function setOperator(address value) external onlyOwner idle {
        if (value == address(0)) revert Invalid();
        operator = value;
        emit ConfigurationChanged("operator", value, 0);
    }
    function setToken(address token, bool allowed, uint256 cap) external onlyOwner idle {
        if (token.code.length == 0 || (!allowed && cap != 0)) revert Invalid();
        tokens[token] = allowed;
        maxTradeAmount[token] = cap;
        emit ConfigurationChanged("token", token, cap);
    }
    function setRouter(address router, uint8 kind, bool allowed) external onlyOwner idle {
        if (router.code.length == 0 || kind > 3) revert Invalid();
        if (allowed && kind == 3) AerodromeAdapter.validate(router);
        routerKind[router] = allowed ? kind + 1 : 0;
        emit ConfigurationChanged("router", router, allowed ? kind + 1 : 0);
    }
    // Accidental deposits only; normal trades return principal and profit to funder.
    function recover(address token, uint256 amount) external onlyOwner idle {
        IERC20(token).safeTransfer(funder, amount);
    }

    function executeOwn(bytes32 id, address asset, uint256 amount, Hop[] calldata route,
                        uint256 minCustomerProfit, uint256 deadline) external idle {
        if (msg.sender != operator) revert Unauthorized();
        if (paused || amount == 0 || amount > maxTradeAmount[asset] || !tokens[asset]
            || id == bytes32(0) || usedIntents[id] || minCustomerProfit == 0
            || deadline < block.timestamp || deadline > block.timestamp + 120
            || route.length < 2 || route.length > 3) revert Invalid();
        address previous = asset;
        for (uint256 i; i < route.length; ++i) {
            Hop calldata h = route[i];
            if (h.kind > 3 || (h.kind == 3 && h.fee > 1) || h.tokenIn != previous || h.tokenIn == h.tokenOut
                || !tokens[h.tokenIn] || !tokens[h.tokenOut] || h.minOut == 0
                || routerKind[h.router] != h.kind + 1) revert Invalid();
            previous = h.tokenOut;
        }
        if (previous != asset) revert Invalid();
        entered = true;
        usedIntents[id] = true;
        uint256 start = IERC20(asset).balanceOf(address(this));
        uint256 funderStart = IERC20(asset).balanceOf(funder);
        IERC20(asset).safeTransferFrom(funder, address(this), amount);
        if (IERC20(asset).balanceOf(address(this)) != start + amount
            || IERC20(asset).balanceOf(funder) != funderStart - amount) revert Invalid();
        uint256 current = amount;
        for (uint256 i; i < route.length; ++i) {
            Hop calldata h = route[i];
            uint256 beforeOut = IERC20(h.tokenOut).balanceOf(address(this));
            uint256 beforeIn = IERC20(h.tokenIn).balanceOf(address(this));
            IERC20(h.tokenIn).forceApprove(h.router, current);
            if (h.kind == 0) {
                V2Adapter.swap(h.router, h.tokenIn, h.tokenOut, current, h.minOut, deadline);
            } else if (h.kind == 3) {
                AerodromeAdapter.swap(h.router, h.tokenIn, h.tokenOut, h.fee,
                                      current, h.minOut, deadline);
            } else {
                V3Adapter.swap(h.kind, h.router, h.tokenIn, h.tokenOut, h.fee,
                               current, h.minOut, deadline);
            }
            IERC20(h.tokenIn).forceApprove(h.router, 0);
            if (IERC20(h.tokenIn).balanceOf(address(this)) != beforeIn - current) revert Invalid();
            current = IERC20(h.tokenOut).balanceOf(address(this)) - beforeOut;
            if (current < h.minOut) revert Invalid();
        }
        uint256 ending = IERC20(asset).balanceOf(address(this));
        if (ending < start + amount) revert Unprofitable();
        uint256 profit = ending - start - amount;
        uint256 merchantAmount = profit * merchantFeeBps / 10000;
        uint256 customerProfit = profit - merchantAmount;
        if (customerProfit < minCustomerProfit) revert Unprofitable();
        if (merchantAmount != 0) IERC20(asset).safeTransfer(merchant, merchantAmount);
        IERC20(asset).safeTransfer(funder, amount + customerProfit);
        if (IERC20(asset).balanceOf(address(this)) != start
            || IERC20(asset).balanceOf(funder) < funderStart + customerProfit) revert Invalid();
        emit Executed(id, asset, funder, amount, customerProfit, merchantAmount);
        entered = false;
    }
}
