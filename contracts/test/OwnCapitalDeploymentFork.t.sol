// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.30;

import {OwnCapitalExecutor} from "../src/OwnCapitalExecutor.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

interface DeploymentVm {
    function envString(string calldata) external returns (string memory);
    function envUint(string calldata) external returns (uint256);
    function envAddress(string calldata) external returns (address);
    function envOr(string calldata, bool) external returns (bool);
    function createSelectFork(string calldata, uint256) external returns (uint256);
    function prank(address) external;
    function deal(address, uint256) external;
    function expectRevert() external;
}

/// @dev Administrative readiness only. Synthetic capital, no profitable route claim.
contract OwnCapitalDeploymentForkTest {
    DeploymentVm constant vm = DeploymentVm(address(uint160(uint256(keccak256("hevm cheat code")))));

    function testForkAdministrativeReadiness() public {
        // Default unit suite must never open an implicit network connection.
        if (!vm.envOr("OWN_DEPLOYMENT_FORK", false)) return;
        vm.createSelectFork(vm.envString("FORK_RPC"), vm.envUint("FORK_BLOCK"));
        address funder = address(0x100001);
        address operator = address(0x100002);
        address merchant = address(0x100003);
        address outsider = address(0x100004);
        address asset = vm.envAddress("FORK_LOAN");
        address source = vm.envAddress("FORK_ATOKEN");
        address router = vm.envAddress("FORK_ROUTER");
        uint8 kind = uint8(vm.envUint("FORK_ROUTER_KIND"));
        uint256 cap = 10e6;
        require(asset.code.length > 0 && router.code.length > 0 && source.code.length > 0);
        require(IERC20(asset).balanceOf(source) >= cap, "synthetic_source_insufficient");
        vm.prank(funder);
        OwnCapitalExecutor executor = new OwnCapitalExecutor(funder, operator, merchant, 100);
        require(address(executor).code.length > 0, "deployment_empty");
        // Compiler-generated runtime, including resolved immutable values, must match
        // a second deployment with identical constructor roles and parameters.
        vm.prank(funder);
        OwnCapitalExecutor referenceExecutor = new OwnCapitalExecutor(funder, operator, merchant, 100);
        require(address(executor).codehash == address(referenceExecutor).codehash, "runtime_mismatch");
        require(executor.paused() && executor.funder() == funder && executor.owner() == funder);
        require(executor.pendingOwner() == address(0) && executor.operator() == operator);
        require(executor.merchant() == merchant && executor.merchantFeeBps() == 100);
        require(!executor.tokens(asset) && executor.maxTradeAmount(asset) == 0);
        require(executor.routerKind(router) == 0);
        vm.prank(outsider);
        vm.expectRevert();
        executor.setPaused(false);
        vm.prank(funder);
        executor.setToken(asset, true, cap);
        vm.prank(funder);
        executor.setRouter(router, kind, true);
        require(executor.tokens(asset) && executor.maxTradeAmount(asset) == cap);
        require(executor.routerKind(router) == kind + 1);
        // Impersonation and VM deal mutate only the isolated fork state.
        uint256 original = IERC20(asset).balanceOf(funder);
        vm.prank(source);
        require(IERC20(asset).transfer(funder, cap));
        vm.deal(operator, 1 ether);
        require(IERC20(asset).balanceOf(funder) == original + cap && operator.balance == 1 ether);
        vm.prank(funder);
        require(IERC20(asset).approve(address(executor), cap));
        require(IERC20(asset).allowance(funder, address(executor)) == cap);
        OwnCapitalExecutor.Hop[] memory hops = new OwnCapitalExecutor.Hop[](0);
        vm.prank(operator);
        vm.expectRevert();
        executor.executeOwn(bytes32(uint256(1)), asset, 1, hops, 1, block.timestamp + 60);
        vm.prank(funder);
        executor.setPaused(false);
        vm.prank(outsider);
        vm.expectRevert();
        executor.executeOwn(bytes32(uint256(2)), asset, 1, hops, 1, block.timestamp + 60);
        vm.prank(operator);
        vm.expectRevert();
        executor.executeOwn(bytes32(uint256(3)), asset, cap + 1, hops, 1, block.timestamp + 60);
        vm.prank(funder);
        executor.setPaused(true);
        vm.prank(funder);
        require(IERC20(asset).approve(address(executor), 0));
        vm.prank(funder);
        executor.setToken(asset, false, 0);
        vm.prank(funder);
        executor.setRouter(router, kind, false);
        require(executor.paused() && IERC20(asset).allowance(funder, address(executor)) == 0);
        require(!executor.tokens(asset) && executor.maxTradeAmount(asset) == 0);
        require(executor.routerKind(router) == 0 && IERC20(asset).balanceOf(address(executor)) == 0);
        require(IERC20(asset).balanceOf(funder) == original + cap, "unexpected_capital_change");
    }
}
