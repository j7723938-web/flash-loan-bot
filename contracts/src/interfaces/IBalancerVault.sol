// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title Balancer V2 Vault – Flash Loans (auf Base aktuell 0 % Gebühr)
/// @notice Unterschied zu Aave: Der Vault ruft receiveFlashLoan() auf, und wir müssen das Geld
///         noch INNERHALB dieses Callbacks per transfer zurückschicken (kein approve/transferFrom).
///         Außerdem übergibt Balancer keinen "initiator" → wir schützen uns selbst (siehe Contract).
/// @dev Base Mainnet: 0xBA12222222228d8Ba445958a75a0704d566BF2C8
///      Flash-Loan-Fee on-chain: ProtocolFeesCollector.getFlashLoanFeePercentage() == 0 (2026-12-08)
interface IBalancerVault {
    function flashLoan(
        IFlashLoanRecipient recipient,
        address[] calldata tokens,
        uint256[] calldata amounts,
        bytes calldata userData
    ) external;
}

interface IFlashLoanRecipient {
    function receiveFlashLoan(
        address[] calldata tokens,
        uint256[] calldata amounts,
        uint256[] calldata feeAmounts,
        bytes calldata userData
    ) external;
}
