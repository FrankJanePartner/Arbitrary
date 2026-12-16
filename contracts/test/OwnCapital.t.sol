// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.30;
import {OwnCapitalExecutor} from "../src/OwnCapitalExecutor.sol";
import {Token, RouterMock, Vm} from "./Executor.t.sol";

contract OwnCapitalTest {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    Token a;
    Token b;
    RouterMock r1;
    RouterMock r2;
    OwnCapitalExecutor e;

    function setUp() public {
        a = new Token(); b = new Token();
        r1 = new RouterMock(0); r2 = new RouterMock(100);
        e = new OwnCapitalExecutor(address(this), address(this), address(0), 0);
        configure();
        a.mint(address(this), 10000);
        b.mint(address(r1), 1e9);
        a.mint(address(r2), 1e9);
    }
    function configure() internal {
        e.setToken(address(a), true, 10000);
        e.setToken(address(b), true, 0);
        e.setRouter(address(r1), 0, true);
        e.setRouter(address(r2), 0, true);
        a.approve(address(e), 10000);
        e.setPaused(false);
    }
    function route() internal view returns (OwnCapitalExecutor.Hop[] memory h) {
        h = new OwnCapitalExecutor.Hop[](2);
        h[0] = OwnCapitalExecutor.Hop(0,address(r1),address(a),address(b),0,1);
        h[1] = OwnCapitalExecutor.Hop(0,address(r2),address(b),address(a),0,1);
    }
    function go(uint256 id, uint256 amount, uint256 minimum) internal {
        e.executeOwn(bytes32(id), address(a), amount, route(), minimum, block.timestamp+20);
    }
    function testReturnsPrincipalAndProfitToFunder() public {
        go(1,1000,100);
        require(a.balanceOf(address(this)) == 10100);
        require(a.balanceOf(address(e)) == 0);
        require(e.usedIntents(bytes32(uint256(1))));
        require(a.allowance(address(e),address(r1)) == 0);
        require(b.allowance(address(e),address(r2)) == 0);
    }
    function testRetainedProfitsCanFundLargerNextTrade() public {
        go(1,1000,100); go(2,1100,100);
        require(a.balanceOf(address(this)) == 10200);
    }
    function testFuzzPreservesExistingTreasury(uint96 treasury) public {
        a.mint(address(e),treasury); b.mint(address(e),77);
        go(1,1000,100);
        require(a.balanceOf(address(e)) == treasury);
        require(b.balanceOf(address(e)) == 77);
    }
    function testMinimumFailureRollsBackFundingSwapsAndIntent() public {
        a.mint(address(e),5000);
        vm.expectRevert(); go(1,1000,101);
        require(a.balanceOf(address(this)) == 10000);
        require(a.balanceOf(address(e)) == 5000);
        require(b.balanceOf(address(r1)) == 1e9);
        require(!e.usedIntents(bytes32(uint256(1))));
        require(a.allowance(address(this),address(e)) == 10000);
        require(a.allowance(address(e),address(r1)) == 0);
    }
    function testBreakEvenCannotExecuteEvenWithTreasury() public {
        r2 = new RouterMock(0); a.mint(address(r2),1e9);
        e.setRouter(address(r2),0,true); a.mint(address(e),5000);
        vm.expectRevert(); go(1,1000,1);
        require(a.balanceOf(address(this)) == 10000);
    }
    function testRequiresNonzeroMinimum() public {
        vm.expectRevert(); go(1,1000,0);
    }
    function testRejectsReplay() public {
        go(1,1000,1); vm.expectRevert(); go(1,1000,1);
    }
    function testCapAndFundingAllowanceEnforced() public {
        e.setToken(address(a),true,999);
        vm.expectRevert(); go(1,1000,1);
        e.setToken(address(a),true,10000); a.approve(address(e),999);
        vm.expectRevert(); go(1,1000,1);
    }
    function testUnauthorizedCannotTradeOrRecoverOrChangeCap() public {
        vm.prank(address(123)); vm.expectRevert(); go(1,1000,1);
        vm.prank(address(123)); vm.expectRevert(); e.recover(address(a),1);
        vm.prank(address(123)); vm.expectRevert(); e.setToken(address(a),true,1e9);
    }
    function testPauseDeadlineAndRouteGuard() public {
        e.setPaused(true); vm.expectRevert(); go(1,1000,1); e.setPaused(false);
        vm.warp(1000);
        vm.expectRevert(); e.executeOwn(bytes32(uint256(1)),address(a),1000,route(),1,999);
        vm.expectRevert(); e.executeOwn(bytes32(uint256(1)),address(a),1000,route(),1,1121);
        OwnCapitalExecutor.Hop[] memory h = route(); h[1].tokenOut = address(b);
        vm.expectRevert(); e.executeOwn(bytes32(uint256(1)),address(a),1000,h,1,1020);
    }
    function testStartsPausedAndNeedsAllowedRoutersAndTokens() public {
        OwnCapitalExecutor fresh = new OwnCapitalExecutor(address(this),address(this),address(0),0);
        require(fresh.paused());
        e.setRouter(address(r1),0,false); vm.expectRevert(); go(1,1000,1);
        e.setRouter(address(r1),0,true); e.setToken(address(b),false,0);
        vm.expectRevert(); go(1,1000,1);
    }
    function testMerchantShareOnlyUsesProfitAndMinimumIsAfterShare() public {
        e = new OwnCapitalExecutor(address(this),address(this),address(0xCAFE),500);
        configure();
        vm.expectRevert(); go(1,1000,96);
        go(2,1000,95);
        require(a.balanceOf(address(this)) == 10095);
        require(a.balanceOf(address(0xCAFE)) == 5);
    }
    function testMerchantPayoutFailureRollsBackEverything() public {
        e = new OwnCapitalExecutor(address(this),address(this),address(0xCAFE),500);
        configure(); a.blockRecipient(address(0xCAFE));
        vm.expectRevert(); go(1,1000,1);
        require(a.balanceOf(address(this)) == 10000);
        require(!e.usedIntents(bytes32(uint256(1))));
    }
    function testFunderPayoutFailureRollsBackEverything() public {
        a.blockRecipient(address(this)); vm.expectRevert(); go(1,1000,1);
        require(a.balanceOf(address(this)) == 10000);
        require(!e.usedIntents(bytes32(uint256(1))));
    }
    function checkV3(uint8 kind) internal {
        V3Mock router = new V3Mock();
        e.setRouter(address(router),kind,true);
        b.mint(address(router),1000); a.mint(address(router),2000);
        OwnCapitalExecutor.Hop[] memory h = route();
        h[0]=OwnCapitalExecutor.Hop(kind,address(router),address(a),address(b),500,1000);
        h[1]=OwnCapitalExecutor.Hop(kind,address(router),address(b),address(a),3000,1100);
        e.executeOwn(bytes32(uint256(1)),address(a),1000,h,100,block.timestamp+20);
        require(a.balanceOf(address(this))==10100);
        require(a.allowance(address(e),address(router))==0);
        require(b.allowance(address(e),address(router))==0);
    }
    function testV3OriginalAdapterRoundTrip() public {checkV3(1);}
    function testV3Router02AdapterRoundTrip() public {checkV3(2);}
    function testAuthorizedOperatorCannotReenter() public {
        e.setOperator(address(r1));
        r1.setAttack(address(e),abi.encodeCall(e.executeOwn,
            (bytes32(uint256(2)),address(a),1000,route(),1,block.timestamp+20)));
        vm.prank(address(r1)); go(1,1000,1);
        require(r1.attempted()); require(a.balanceOf(address(this)) == 10100);
    }
}

contract LossRouter {
    function swapExactTokensForTokens(uint256 n,uint256 minimum,address[] calldata path,
                                      address to,uint256) external returns(uint256[] memory result) {
        Token(path[0]).transferFrom(msg.sender,address(this),n);
        require(n > 100 && n-100 >= minimum);
        Token(path[1]).transfer(to,n-100);
        result = new uint256[](2); result[0]=n; result[1]=n-100;
    }
}

contract OwnCapitalLossTest {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    function testLosingTradeCannotSpendPreexistingPrincipalOrIntermediateBalances() public {
        Token a = new Token(); Token b = new Token();
        RouterMock first = new RouterMock(0); LossRouter second = new LossRouter();
        OwnCapitalExecutor e = new OwnCapitalExecutor(address(this),address(this),address(0),0);
        e.setToken(address(a),true,1000); e.setToken(address(b),true,0);
        e.setRouter(address(first),0,true); e.setRouter(address(second),0,true);
        e.setPaused(false); a.approve(address(e),1000);
        a.mint(address(this),1000); a.mint(address(e),5000); b.mint(address(e),5000);
        b.mint(address(first),1000); a.mint(address(second),1000);
        OwnCapitalExecutor.Hop[] memory h = new OwnCapitalExecutor.Hop[](2);
        h[0]=OwnCapitalExecutor.Hop(0,address(first),address(a),address(b),0,1);
        h[1]=OwnCapitalExecutor.Hop(0,address(second),address(b),address(a),0,1);
        vm.expectRevert(); e.executeOwn(bytes32(uint256(1)),address(a),1000,h,1,block.timestamp+20);
        require(a.balanceOf(address(this))==1000 && a.balanceOf(address(e))==5000);
        require(b.balanceOf(address(e))==5000);
        require(!e.usedIntents(bytes32(uint256(1))));
    }
}

contract V3Mock {
    struct Original {address tokenIn;address tokenOut;uint24 fee;address recipient;
        uint256 deadline;uint256 amountIn;uint256 amountOutMinimum;uint160 sqrtPriceLimitX96;}
    struct Router02 {address tokenIn;address tokenOut;uint24 fee;address recipient;
        uint256 amountIn;uint256 amountOutMinimum;uint160 sqrtPriceLimitX96;}
    function swap(address input,address output,uint24 fee,address to,uint256 amount,uint256 minimum)
        internal returns(uint256 result) {
        Token(input).transferFrom(msg.sender,address(this),amount);
        result=amount+(fee==3000 ? 100 : 0);
        require(result>=minimum); Token(output).transfer(to,result);
    }
    function exactInputSingle(Original calldata p) external payable returns(uint256) {
        require(p.deadline>=block.timestamp);
        return swap(p.tokenIn,p.tokenOut,p.fee,p.recipient,p.amountIn,p.amountOutMinimum);
    }
    function exactInputSingle(Router02 calldata p) external payable returns(uint256) {
        return swap(p.tokenIn,p.tokenOut,p.fee,p.recipient,p.amountIn,p.amountOutMinimum);
    }
}
