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

    function flashLoanSimple(address receiver, address asset, uint256 amount, bytes calldata params, uint16)
        external
    {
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
