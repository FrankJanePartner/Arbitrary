// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.30;
import {OwnCapitalExecutor} from "../src/OwnCapitalExecutor.sol";
import {IAerodromeRouter} from "../src/adapters/AerodromeAdapter.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
interface AeroForkVm {
    function envOr(string calldata,bool) external returns(bool);
    function envString(string calldata) external returns(string memory);
    function envUint(string calldata) external returns(uint256);
    function envAddress(string calldata) external returns(address);
    function createSelectFork(string calldata,uint256) external returns(uint256);
    function prank(address) external;
}
interface AeroForkRouter is IAerodromeRouter {
    function getAmountsOut(uint256,Route[] calldata) external view returns(uint256[] memory);
}
interface AeroForkFactory {function getPool(address,address,bool) external view returns(address);}
interface AeroForkPool {
    function token0() external view returns(address);
    function token1() external view returns(address);
    function stable() external view returns(bool);
    function getReserves() external view returns(uint256,uint256,uint256);
}
interface AeroFundingSource {function UNDERLYING_ASSET_ADDRESS() external view returns(address);}
contract OwnCapitalAerodromeForkTest {
    AeroForkVm constant vm=AeroForkVm(address(uint160(uint256(keccak256("hevm cheat code")))));
    address constant ROUTER=0xcF77a3Ba9A5CA399B7c97c74d54e5b1Beb874E43;
    address constant FACTORY=0x420DD381b31aEf6683db6B902084cB0FFECe40Da;
    address constant USDC=0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913;
    address constant WETH=0x4200000000000000000000000000000000000006;
    function testRealClassicSwapAndUnprofitableExecutorRollback() public {
        if(!vm.envOr("AERODROME_FORK",false)) return;
        vm.createSelectFork(vm.envString("FORK_RPC"),vm.envUint("FORK_BLOCK"));
        require(block.chainid==8453 && ROUTER.code.length>0 && FACTORY.code.length>0,"chain/code");
        AeroForkRouter router=AeroForkRouter(ROUTER);
        require(router.defaultFactory()==FACTORY,"factory");
        address pool=AeroForkFactory(FACTORY).getPool(USDC,WETH,false);
        require(pool.code.length>0,"pool");
        AeroForkPool p=AeroForkPool(pool);
        require(!p.stable() && ((p.token0()==USDC && p.token1()==WETH)
            || (p.token0()==WETH && p.token1()==USDC)),"identity");
        (uint256 x,uint256 y,)=p.getReserves(); require(x>0 && y>0,"reserves");
        address atoken=vm.envAddress("FORK_ATOKEN");
        require(AeroFundingSource(atoken).UNDERLYING_ASSET_ADDRESS()==USDC,"underlying");
        uint256 amount=1e6;
        // Forge's deterministic test address can already own tokens at the fork
        // block. Preserve that real baseline rather than assuming a zero wallet.
        uint256 funderBaseline=IERC20(USDC).balanceOf(address(this));
        // Fork-local impersonation only: no storage prices/reserves are overwritten.
        vm.prank(atoken); require(IERC20(USDC).transfer(address(this),amount*2),"fund");
        require(IERC20(USDC).balanceOf(address(this))==funderBaseline+amount*2,"fund delta");
        OwnCapitalExecutor e=new OwnCapitalExecutor(address(this),address(this),address(0),0);
        require(e.paused(),"initial pause");
        e.setToken(USDC,true,amount); e.setToken(WETH,true,0); e.setRouter(ROUTER,3,true);
        require(IERC20(USDC).transfer(address(e),amount),"treasury");
        uint256 principalBefore=IERC20(USDC).balanceOf(address(this));
        uint256 treasuryBefore=IERC20(USDC).balanceOf(address(e));
        require(principalBefore==funderBaseline+amount && treasuryBefore==amount,"setup deltas");
        require(IERC20(USDC).approve(address(e),amount),"approval"); e.setPaused(false);
        OwnCapitalExecutor.Hop[] memory h=new OwnCapitalExecutor.Hop[](2);
        h[0]=OwnCapitalExecutor.Hop(3,ROUTER,USDC,WETH,0,1);
        h[1]=OwnCapitalExecutor.Hop(3,ROUTER,WETH,USDC,0,1);
        (bool ok,bytes memory reason)=address(e).call(abi.encodeCall(e.executeOwn,
            (bytes32(uint256(1)),USDC,amount,h,1,block.timestamp+20)));
        require(!ok && reason.length>=4,"negative round trip");
        bytes4 selector; assembly {selector:=mload(add(reason,32))}
        require(selector==OwnCapitalExecutor.Unprofitable.selector,"must reach profit guard");
        require(IERC20(USDC).balanceOf(address(this))==principalBefore,"principal");
        require(IERC20(USDC).balanceOf(address(e))==treasuryBefore,"treasury unchanged");
        require(!e.usedIntents(bytes32(uint256(1))),"intent rollback");
        require(IERC20(USDC).allowance(address(this),address(e))==amount,"funding rollback");
        require(IERC20(USDC).allowance(address(e),ROUTER)==0
            && IERC20(WETH).allowance(address(e),ROUTER)==0,"router rollback");
        IAerodromeRouter.Route[] memory routes=new IAerodromeRouter.Route[](1);
        routes[0]=IAerodromeRouter.Route(USDC,WETH,false,FACTORY);
        uint256[] memory quote=router.getAmountsOut(amount,routes);
        require(quote.length==2 && quote[0]==amount && quote[1]>0,"quote");
        require(IERC20(USDC).approve(ROUTER,amount),"direct approval");
        uint256 beforeOut=IERC20(WETH).balanceOf(address(this));
        uint256[] memory actual=router.swapExactTokensForTokens(amount,quote[1],routes,address(this),block.timestamp+20);
        require(actual[1]==quote[1] && IERC20(WETH).balanceOf(address(this))-beforeOut==quote[1],"quote/swap");
        routes[0]=IAerodromeRouter.Route(WETH,USDC,false,FACTORY);
        uint256[] memory reverseQuote=router.getAmountsOut(actual[1],routes);
        require(reverseQuote[1]>0 && reverseQuote[1]<amount,"real reverse loss");
        require(IERC20(WETH).approve(ROUTER,actual[1]),"reverse approval");
        uint256 beforeUsdc=IERC20(USDC).balanceOf(address(this));
        router.swapExactTokensForTokens(actual[1],reverseQuote[1],routes,address(this),block.timestamp+20);
        require(IERC20(USDC).balanceOf(address(this))-beforeUsdc==reverseQuote[1],"reverse quote/swap");
    }
}
