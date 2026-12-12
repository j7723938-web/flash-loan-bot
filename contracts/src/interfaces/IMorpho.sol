// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @notice Ein Morpho-Blue-Market = genau ein Collateral/Loan-Paar mit eigenem Oracle und eigener LLTV.
///         Die Market-ID ist keccak256(abi.encode(MarketParams)).
struct MarketParams {
    address loanToken;
    address collateralToken;
    address oracle;
    address irm;
    uint256 lltv;
}

/// @title Morpho Blue – nur die Funktionen, die wir brauchen
/// @dev Base Mainnet: 0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb (on-chain geprüft am 2026-12-12)
interface IMorpho {
    /// @notice Genau einer der beiden Werte seizedAssets / repaidShares muss 0 sein.
    function liquidate(
        MarketParams memory marketParams,
        address borrower,
        uint256 seizedAssets,
        uint256 repaidShares,
        bytes memory data
    ) external returns (uint256 seized, uint256 repaid);

    /// @notice Flash Loan mit 0 % Gebühr. Ruft onMorphoFlashLoan auf msg.sender auf und zieht
    ///         den Betrag danach per transferFrom wieder ein.
    function flashLoan(address token, uint256 assets, bytes calldata data) external;

    function idToMarketParams(bytes32 id) external view returns (MarketParams memory);

    function position(bytes32 id, address user)
        external
        view
        returns (uint256 supplyShares, uint128 borrowShares, uint128 collateral);

    // Nur für Fork-Tests (Position aufbauen)
    function supplyCollateral(MarketParams memory marketParams, uint256 assets, address onBehalf, bytes memory data)
        external;
    function borrow(
        MarketParams memory marketParams,
        uint256 assets,
        uint256 shares,
        address onBehalf,
        address receiver
    ) external returns (uint256 assetsBorrowed, uint256 sharesBorrowed);
}

interface IMorphoFlashLoanCallback {
    function onMorphoFlashLoan(uint256 assets, bytes calldata data) external;
}

interface IMorphoOracle {
    /// @notice Preis von 1 Collateral-Einheit in Loan-Einheiten, skaliert mit 1e36.
    function price() external view returns (uint256);
}
