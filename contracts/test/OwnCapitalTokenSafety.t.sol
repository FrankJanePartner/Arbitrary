// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.30;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {OwnCapitalExecutor} from "../src/OwnCapitalExecutor.sol";
import {Token, RouterMock, Vm} from "./Executor.t.sol";

contract NonstandardFundingToken is ERC20 {
    address public target;
    uint8 public mode;
    constructor() ERC20("Nonstandard fixture", "BAD") {}
    function mint(address to, uint256 amount) external { _mint(to, amount); }
    function configure(address to, uint8 value) external { target = to; mode = value; }
    function _update(address from, address to, uint256 value) internal override {
        if (from != address(0) && to == target && mode == 1) {
            super._update(from, to, value - 1);
            super._update(from, address(0), 1);
        } else {
            super._update(from, to, value);
            if (from != address(0) && to == target && mode == 2) {
                super._update(address(0), to, 1);
            }
        }
    }
}

contract OwnCapitalTokenSafetyTest {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    function checkFundingDelta(uint8 mode) internal {
        NonstandardFundingToken asset = new NonstandardFundingToken();
        Token intermediate = new Token();
        RouterMock router = new RouterMock(100);
        OwnCapitalExecutor executor = new OwnCapitalExecutor(address(this),address(this),address(0),0);
        executor.setToken(address(asset),true,1000);
        executor.setToken(address(intermediate),true,0);
        executor.setRouter(address(router),0,true);
        executor.setPaused(false);
        asset.mint(address(this),1000);
        asset.mint(address(executor),77);
        asset.approve(address(executor),1000);
        asset.configure(address(executor),mode);
        OwnCapitalExecutor.Hop[] memory hops = new OwnCapitalExecutor.Hop[](2);
        hops[0] = OwnCapitalExecutor.Hop(0,address(router),address(asset),address(intermediate),0,1);
        hops[1] = OwnCapitalExecutor.Hop(0,address(router),address(intermediate),address(asset),0,1);
        vm.expectRevert();
        executor.executeOwn(bytes32(uint256(1)),address(asset),1000,hops,1,block.timestamp+20);
        require(asset.balanceOf(address(this)) == 1000);
        require(asset.balanceOf(address(executor)) == 77);
        require(asset.allowance(address(this),address(executor)) == 1000);
        require(asset.balanceOf(address(router)) == 0);
        require(!executor.usedIntents(bytes32(uint256(1))));
    }
    function testTransferTaxFundingCannotConsumeTreasury() public { checkFundingDelta(1); }
    function testUnexpectedFundingCreditCannotBypassExactDelta() public { checkFundingDelta(2); }
}
