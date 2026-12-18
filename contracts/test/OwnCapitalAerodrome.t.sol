// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.30;
import {OwnCapitalExecutor} from "../src/OwnCapitalExecutor.sol";
import {IAerodromeRouter} from "../src/adapters/AerodromeAdapter.sol";
import {Token} from "./Executor.t.sol";

interface AeroVm {
    function etch(address, bytes calldata) external;
    function chainId(uint256) external;
    function prank(address) external;
    function expectRevert() external;
}
contract AeroRouterMock {
    address public defaultFactory;
    uint256 public bonus;
    bool public underSpend;
    bool public underDeliver;
    address public target;
    bytes public attack;
    bool public attempted;
    function configure(address factory, uint256 extra, bool spend, bool deliver) external {
        defaultFactory=factory; bonus=extra; underSpend=spend; underDeliver=deliver;
    }
    function setAttack(address t, bytes calldata data) external {target=t; attack=data;}
    function swapExactTokensForTokens(uint256 n,uint256 minimum,IAerodromeRouter.Route[] calldata r,
        address to,uint256 deadline) external returns(uint256[] memory amounts) {
        require(r.length==1 && r[0].factory==defaultFactory && deadline>=block.timestamp);
        require(to==msg.sender);
        if(target!=address(0)) {attempted=true; (bool ok,)=target.call(attack); require(!ok);}
        uint256 out=n+bonus+(r[0].stable ? 1 : 0);
        require(out>=minimum);
        Token(r[0].from).transferFrom(msg.sender,address(this),n-(underSpend ? 1 : 0));
        Token(r[0].to).transfer(to,underDeliver ? 0 : out);
        amounts=new uint256[](2); amounts[0]=n; amounts[1]=out;
    }
}
contract OwnCapitalAerodromeTest {
    AeroVm constant vm=AeroVm(address(uint160(uint256(keccak256("hevm cheat code")))));
    address constant ROUTER=0xcF77a3Ba9A5CA399B7c97c74d54e5b1Beb874E43;
    address constant FACTORY=0x420DD381b31aEf6683db6B902084cB0FFECe40Da;
    Token a; Token b; OwnCapitalExecutor e; AeroRouterMock r;
    function setUp() public {
        vm.chainId(8453); vm.etch(ROUTER,type(AeroRouterMock).runtimeCode); r=AeroRouterMock(ROUTER);
        r.configure(FACTORY,50,false,false); a=new Token(); b=new Token();
        e=new OwnCapitalExecutor(address(this),address(this),address(0xCAFE),500);
        e.setToken(address(a),true,1000); e.setToken(address(b),true,0); e.setRouter(ROUTER,3,true);
        a.mint(address(this),10000); a.approve(address(e),1000);
        a.mint(ROUTER,10000); b.mint(ROUTER,10000); e.setPaused(false);
    }
    function route(uint24 stable) internal view returns(OwnCapitalExecutor.Hop[] memory h) {
        h=new OwnCapitalExecutor.Hop[](2);
        h[0]=OwnCapitalExecutor.Hop(3,ROUTER,address(a),address(b),stable,1000);
        h[1]=OwnCapitalExecutor.Hop(3,ROUTER,address(b),address(a),stable,1050);
    }
    function go(uint24 stable,uint256 profit) internal {
        e.executeOwn(bytes32(uint256(1)),address(a),1000,route(stable),profit,block.timestamp+20);
    }
    function testVolatileSettlementAndAllowanceCleanup() public {
        go(0,95); require(a.balanceOf(address(this))==10095);
        require(a.balanceOf(address(0xCAFE))==5);
        require(a.allowance(address(e),ROUTER)==0 && b.allowance(address(e),ROUTER)==0);
    }
    function testStableFlagReachesRouter() public {go(1,97); require(a.balanceOf(address(this))==10097);}
    function testFuzzTreasuryCannotCountAsProfit(uint96 treasury) public {
        a.mint(address(e),treasury); b.mint(address(e),77);
        vm.expectRevert(); go(0,96);
        require(a.balanceOf(address(e))==treasury && b.balanceOf(address(e))==77);
        require(!e.usedIntents(bytes32(uint256(1)))); require(a.balanceOf(address(this))==10000);
        require(a.allowance(address(this),address(e))==1000);
        go(0,95); require(a.balanceOf(address(e))==treasury && b.balanceOf(address(e))==77);
    }
    function testRejectInvalidStableFlag() public {vm.expectRevert(); go(2,1);}
    function testRejectUnknownKind() public {vm.expectRevert(); e.setRouter(ROUTER,4,true);}
    function testRejectWrongChainAndRouter() public {
        vm.chainId(42161); vm.expectRevert(); go(0,1);
        vm.expectRevert(); e.setRouter(ROUTER,3,true); vm.chainId(8453);
        AeroRouterMock fake=new AeroRouterMock(); fake.configure(FACTORY,0,false,false);
        vm.expectRevert(); e.setRouter(address(fake),3,true);
    }
    function testFactoryMismatchBlocksRegistrationAndExecutionButAllowsRevocation() public {
        r.configure(address(123),50,false,false);
        vm.expectRevert(); e.setRouter(ROUTER,3,true); vm.expectRevert(); go(0,1);
        e.setRouter(ROUTER,3,false); require(e.routerKind(ROUTER)==0);
    }
    function testPauseAndAllowlists() public {
        e.setPaused(true); vm.expectRevert(); go(0,1); e.setPaused(false);
        e.setRouter(ROUTER,3,false); vm.expectRevert(); go(0,1); e.setRouter(ROUTER,3,true);
        e.setToken(address(b),false,0); vm.expectRevert(); go(0,1);
    }
    function testRejectUnderSpendAndFabricatedReturn() public {
        r.configure(FACTORY,50,true,false); vm.expectRevert(); go(0,1);
        r.configure(FACTORY,50,false,true); vm.expectRevert(); go(0,1);
        require(a.balanceOf(address(this))==10000 && !e.usedIntents(bytes32(uint256(1))));
    }
    function testOperatorAndConfigurationAuthorization() public {
        vm.prank(address(123)); vm.expectRevert(); go(0,1);
        vm.prank(address(123)); vm.expectRevert(); e.setRouter(ROUTER,3,true);
        vm.prank(address(123)); vm.expectRevert(); e.recover(address(a),1);
    }
    function testRouterCannotReenterEvenAsOperator() public {
        e.setOperator(ROUTER);
        r.setAttack(address(e),abi.encodeCall(e.executeOwn,
            (bytes32(uint256(2)),address(a),1000,route(0),1,block.timestamp+20)));
        vm.prank(ROUTER); go(0,95); require(r.attempted());
    }
    function testSlippageAndReplay() public {
        OwnCapitalExecutor.Hop[] memory h=route(0); h[0].minOut=1051;
        vm.expectRevert(); e.executeOwn(bytes32(uint256(1)),address(a),1000,h,1,block.timestamp+20);
        go(0,95); vm.expectRevert(); go(0,1);
    }
}
