// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

// Mocks = vereinfachte Nachbauten echter Contracts. Damit testen wir UNSERE Logik
// schnell und deterministisch, ohne echte Blockchain. Das Zusammenspiel mit den
// echten Contracts prüft der Fork-Test (FlashLoanArbitrage.fork.t.sol).

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IFlashLoanSimpleReceiver} from "@aave/core-v3/contracts/flashloan/interfaces/IFlashLoanSimpleReceiver.sol";
import {IUniswapV3Router} from "../../src/interfaces/IUniswapV3Router.sol";
import {IAerodromeRouter} from "../../src/interfaces/IAerodromeRouter.sol";
import {ISwapRouterV3} from "../../src/interfaces/ISwapRouterV3.sol";
import {ISlipstreamRouter} from "../../src/interfaces/ISlipstreamRouter.sol";
import {IFlashLoanRecipient} from "../../src/interfaces/IBalancerVault.sol";
import {IMorphoFlashLoanCallback, MarketParams} from "../../src/interfaces/IMorpho.sol";

/// @notice ERC20-Token, den jeder beliebig "drucken" kann (nur für Tests!).
contract MockERC20 is ERC20 {
    uint8 private immutable _dec;

    constructor(string memory name_, string memory symbol_, uint8 decimals_) ERC20(name_, symbol_) {
        _dec = decimals_;
    }

    function decimals() public view override returns (uint8) {
        return _dec;
    }

    function mint(address to, uint256 amount) external {
        _mint(to, amount);
    }
}

/// @notice Nachbau des Aave-Pools: nur flashLoanSimple, mit gleicher Reihenfolge wie das Original.
contract MockAavePool {
    uint256 public premiumBps = 5; // 0,05 % wie auf Base Mainnet

    function flashLoanSimple(address receiver, address asset, uint256 amount, bytes calldata params, uint16) external {
        uint256 premium = (amount * premiumBps) / 10_000;
        // 1. Geld an den Empfänger
        IERC20(asset).transfer(receiver, amount);
        // 2. Callback – initiator = wer den Flash Loan angefordert hat
        require(
            IFlashLoanSimpleReceiver(receiver).executeOperation(asset, amount, premium, msg.sender, params),
            "callback returned false"
        );
        // 3. Rückzahlung einziehen (scheitert, wenn nicht genehmigt oder zu wenig da)
        IERC20(asset).transferFrom(receiver, address(this), amount + premium);
    }
}

contract MockAddressesProvider {
    address public immutable pool;

    constructor(address pool_) {
        pool = pool_;
    }

    function getPool() external view returns (address) {
        return pool;
    }
}

/// @notice Gemeinsame Basis: fester Wechselkurs pro Richtung (18 Nachkommastellen).
abstract contract MockDex {
    mapping(address => mapping(address => uint256)) public rate; // tokenIn → tokenOut → Kurs × 1e18

    function setRate(address tokenIn, address tokenOut, uint256 rate1e18) external {
        rate[tokenIn][tokenOut] = rate1e18;
    }

    function _swap(address tokenIn, address tokenOut, uint256 amountIn, uint256 minOut, address to)
        internal
        returns (uint256 out)
    {
        IERC20(tokenIn).transferFrom(msg.sender, address(this), amountIn);
        out = (amountIn * rate[tokenIn][tokenOut]) / 1e18;
        require(out >= minOut, "MockDex: slippage");
        MockERC20(tokenOut).mint(to, out);
    }
}

contract MockUniswapRouter is MockDex {
    function exactInputSingle(IUniswapV3Router.ExactInputSingleParams calldata p) external payable returns (uint256) {
        return _swap(p.tokenIn, p.tokenOut, p.amountIn, p.amountOutMinimum, p.recipient);
    }
}

contract MockAerodromeRouter is MockDex {
    function swapExactTokensForTokens(
        uint256 amountIn,
        uint256 amountOutMin,
        IAerodromeRouter.Route[] calldata routes,
        address to,
        uint256 deadline
    ) external returns (uint256[] memory amounts) {
        require(block.timestamp <= deadline, "MockAero: expired");
        amounts = new uint256[](2);
        amounts[0] = amountIn;
        amounts[1] = _swap(routes[0].from, routes[0].to, amountIn, amountOutMin, to);
    }
}

/// @notice PancakeSwap-/SushiSwap-V3-Router (Struct MIT deadline)
contract MockSwapRouterV3 is MockDex {
    function exactInputSingle(ISwapRouterV3.ExactInputSingleParams calldata p) external payable returns (uint256) {
        require(block.timestamp <= p.deadline, "MockV3: expired");
        return _swap(p.tokenIn, p.tokenOut, p.amountIn, p.amountOutMinimum, p.recipient);
    }
}

/// @notice Aerodrome-Slipstream-Router (tickSpacing statt fee)
contract MockSlipstreamRouter is MockDex {
    int24 public lastTickSpacing;

    function exactInputSingle(ISlipstreamRouter.ExactInputSingleParams calldata p) external payable returns (uint256) {
        lastTickSpacing = p.tickSpacing;
        return _swap(p.tokenIn, p.tokenOut, p.amountIn, p.amountOutMinimum, p.recipient);
    }
}

/// @notice Uniswap-V2-Router (BaseSwap)
contract MockV2Router is MockDex {
    function swapExactTokensForTokens(
        uint256 amountIn,
        uint256 amountOutMin,
        address[] calldata path,
        address to,
        uint256
    ) external returns (uint256[] memory amounts) {
        amounts = new uint256[](2);
        amounts[0] = amountIn;
        amounts[1] = _swap(path[0], path[1], amountIn, amountOutMin, to);
    }
}

/// @notice Curve-Pool: Tokens über Indizes, beide exchange-Varianten + exchange_underlying.
///         Wie echte Curve-Pools: zieht vom Aufrufer ein und zahlt an den Aufrufer aus.
contract MockCurvePool is MockDex {
    address[] public coins;

    constructor(address[] memory coins_) {
        coins = coins_;
    }

    function exchange(int128 i, int128 j, uint256 dx, uint256 minDy) external returns (uint256) {
        return _swap(coins[uint128(i)], coins[uint128(j)], dx, minDy, msg.sender);
    }

    function exchange(uint256 i, uint256 j, uint256 dx, uint256 minDy) external returns (uint256) {
        return _swap(coins[i], coins[j], dx, minDy, msg.sender);
    }

    function exchange_underlying(int128 i, int128 j, uint256 dx, uint256 minDy) external returns (uint256) {
        return _swap(coins[uint128(i)], coins[uint128(j)], dx, minDy, msg.sender);
    }
}

/// @notice Balancer-V2-Vault: verleiht, ruft receiveFlashLoan auf, prüft danach den Bestand.
contract MockBalancerVault {
    uint256 public feeBps; // auf Base 0

    function setFeeBps(uint256 bps) external {
        feeBps = bps;
    }

    function flashLoan(
        IFlashLoanRecipient recipient,
        address[] calldata tokens,
        uint256[] calldata amounts,
        bytes calldata userData
    ) external {
        uint256[] memory fees = new uint256[](tokens.length);
        uint256[] memory before = new uint256[](tokens.length);
        for (uint256 k = 0; k < tokens.length; k++) {
            before[k] = IERC20(tokens[k]).balanceOf(address(this));
            fees[k] = (amounts[k] * feeBps) / 10_000;
            IERC20(tokens[k]).transfer(address(recipient), amounts[k]);
        }
        recipient.receiveFlashLoan(tokens, amounts, fees, userData);
        for (uint256 k = 0; k < tokens.length; k++) {
            // Wie das Original: Geld muss zurück sein, sonst revert
            require(IERC20(tokens[k]).balanceOf(address(this)) >= before[k] + fees[k], "BAL#602");
        }
    }
}

/// @notice Aave-Pool mit liquidationCall. `seizeRate` (1e18-skaliert) = Collateral-Einheiten pro
///         Schuld-Einheit inkl. Bonus; `maxDebt` = was Aave höchstens annimmt (Close Factor).
contract MockLendingPool is MockAavePool {
    uint256 public seizeRate;
    uint256 public maxDebt = type(uint256).max;

    function configure(uint256 seizeRate_, uint256 maxDebt_) external {
        seizeRate = seizeRate_;
        maxDebt = maxDebt_;
    }

    function liquidationCall(address collateral, address debt, address, uint256 debtToCover, bool receiveAToken)
        external
    {
        require(!receiveAToken, "MockPool: aToken");
        uint256 repay = debtToCover < maxDebt ? debtToCover : maxDebt;
        IERC20(debt).transferFrom(msg.sender, address(this), repay);
        MockERC20(collateral).mint(msg.sender, (repay * seizeRate) / 1e18);
    }
}

/// @notice Morpho Blue: Flash Loan (0 %) und liquidate. 1 repaidShare = 1 Asset, seizedAssets über `seizeRate`.
contract MockMorpho {
    uint256 public seizeRate;

    function configure(uint256 seizeRate_) external {
        seizeRate = seizeRate_;
    }

    function flashLoan(address token, uint256 assets, bytes calldata data) external {
        IERC20(token).transfer(msg.sender, assets);
        IMorphoFlashLoanCallback(msg.sender).onMorphoFlashLoan(assets, data);
        IERC20(token).transferFrom(msg.sender, address(this), assets);
    }

    function liquidate(MarketParams memory m, address, uint256 seized, uint256 shares, bytes memory)
        external
        returns (uint256, uint256)
    {
        require((seized == 0) != (shares == 0), "inconsistent input");
        uint256 repaid = shares > 0 ? shares : (seized * 1e18) / seizeRate;
        if (seized == 0) seized = (shares * seizeRate) / 1e18;
        MockERC20(m.collateralToken).mint(msg.sender, seized);
        IERC20(m.loanToken).transferFrom(msg.sender, address(this), repaid);
        return (seized, repaid);
    }
}
