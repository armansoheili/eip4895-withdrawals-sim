#!/usr/bin/env python3
"""EIP-4895 beacon-chain withdrawals simulator in pure Python.

Models the Shanghai/Capella withdrawal sweep: after each block, the beacon
chain sweeps validators in index order (wrapping around) and pays out up to
``MAX_WITHDRAWALS_PER_PAYLOAD`` (16) withdrawals. A validator is

* **fully withdrawable** -- 0x01 withdrawal credentials, withdrawable epoch
  reached, and a nonzero balance: the whole balance is paid out and the
  validator's balance drops to zero;
* **partially withdrawable** -- effective balance at the 32 ETH cap with a
  balance above it: only the excess over 32 ETH is paid out (a "partial
  withdrawal sweep"), leaving the validator at exactly 32 ETH.

The sweep scans at most ``MAX_VALIDATORS_PER_WITHDRAWALS_SWEEP`` (16384)
validators per block and stops early once 16 withdrawals have been found,
resuming from the next validator index in the following block.

All amounts are in gwei; 1 ETH = 10**9 gwei.

Usage:
    python withdrawals.py --demo     # run the demo scenario
    python withdrawals.py --test     # run the doctests
"""

from __future__ import annotations

import argparse
import doctest
import sys

GWEI_PER_ETH = 10 ** 9
MAX_EFFECTIVE_BALANCE = 32 * GWEI_PER_ETH          # 32 ETH, the pre-EIP-7251 cap
MAX_WITHDRAWALS_PER_PAYLOAD = 16                    # per EIP-4895
MAX_VALIDATORS_PER_WITHDRAWALS_SWEEP = 16384        # per Capella spec

# A 0x01 withdrawal credential: 0x01 || 11 zero bytes || 20-byte address.
CREDENTIALS_PREFIX = 0x01


def has_eth1_credentials(credentials: bytes) -> bool:
    """True when *credentials* are 0x01-type (ETH1 address) credentials.

    >>> has_eth1_credentials(bytes([0x01]) + bytes(11) + bytes(20))
    True
    >>> has_eth1_credentials(bytes([0x00]) + bytes(31))
    False
    >>> has_eth1_credentials(bytes([0x02]) + bytes(31))
    False
    """
    return len(credentials) == 32 and credentials[0] == CREDENTIALS_PREFIX


class Validator:
    """A minimal beacon-chain validator for withdrawal purposes."""

    def __init__(self, index, balance, credentials, withdrawable_epoch=0,
                 effective_balance=None):
        self.index = index
        self.balance = balance                      # gwei
        self.credentials = credentials              # 32 bytes
        self.withdrawable_epoch = withdrawable_epoch
        # Effective balance is capped at 32 ETH and rounded down to whole ETH.
        eff = MAX_EFFECTIVE_BALANCE if effective_balance is None \
            else min(effective_balance, MAX_EFFECTIVE_BALANCE)
        self.effective_balance = (eff // GWEI_PER_ETH) * GWEI_PER_ETH

    def is_fully_withdrawable(self, epoch):
        """Withdrawable in full: 0x01 creds, epoch reached, nonzero balance.

        >>> v = Validator(0, 32 * GWEI_PER_ETH, bytes([0x01]) + bytes(31),
        ...               withdrawable_epoch=5)
        >>> v.is_fully_withdrawable(4)
        False
        >>> v.is_fully_withdrawable(5)
        True
        >>> v.balance = 0
        >>> v.is_fully_withdrawable(5)
        False
        """
        return (has_eth1_credentials(self.credentials)
                and epoch >= self.withdrawable_epoch
                and self.balance > 0)

    def is_partially_withdrawable(self, epoch):
        """Withdrawable in part: at the 32 ETH cap with excess balance.

        A validator that is fully withdrawable is *not* partially
        withdrawable -- the full payout takes precedence.

        >>> v = Validator(0, 33 * GWEI_PER_ETH, bytes([0x01]) + bytes(31),
        ...               withdrawable_epoch=99)
        >>> v.is_partially_withdrawable(0)
        True
        >>> v.balance = 32 * GWEI_PER_ETH
        >>> v.is_partially_withdrawable(0)
        False
        """
        return (has_eth1_credentials(self.credentials)
                and self.effective_balance == MAX_EFFECTIVE_BALANCE
                and self.balance > MAX_EFFECTIVE_BALANCE
                and not self.is_fully_withdrawable(epoch))

    def withdrawal_amount(self, epoch):
        """Gwei this validator would withdraw at *epoch*, or 0.

        >>> v = Validator(0, 33 * GWEI_PER_ETH, bytes([0x01]) + bytes(31),
        ...               withdrawable_epoch=99)
        >>> v.withdrawal_amount(0)
        1000000000
        >>> v.withdrawable_epoch = 0
        >>> v.withdrawal_amount(0) == 33 * GWEI_PER_ETH
        True
        """
        if self.is_fully_withdrawable(epoch):
            return self.balance
        if self.is_partially_withdrawable(epoch):
            return self.balance - MAX_EFFECTIVE_BALANCE
        return 0


class Withdrawal:
    """One payout: (validator index, receiving address, amount in gwei)."""

    def __init__(self, index, address, amount):
        self.index = index
        self.address = address          # 20-byte execution address
        self.amount = amount            # gwei

    def __repr__(self):
        return ("Withdrawal(index=%d, address=0x%s, amount=%d gwei)"
                % (self.index, self.address.hex(), self.amount))


class BeaconChain:
    """A beacon chain holding validators and running the withdrawal sweep."""

    def __init__(self, validators=()):
        self.validators = list(validators)
        self.next_validator_index = 0   # where the next sweep resumes
        self.epoch = 0
        self.paid_out = 0               # total gwei withdrawn so far

    def add_validator(self, validator):
        """Append *validator*; its index must match its position.

        >>> chain = BeaconChain()
        >>> chain.add_validator(Validator(0, 0, bytes(32)))
        >>> len(chain.validators)
        1
        """
        assert validator.index == len(self.validators), \
            "validator index must equal its position in the list"
        self.validators.append(validator)

    def process_block(self):
        """Run one block's withdrawal sweep; return the withdrawals paid.

        Scans validators in index order starting at ``next_validator_index``,
        wrapping around, for at most ``MAX_VALIDATORS_PER_WITHDRAWALS_SWEEP``
        validators, and stops after ``MAX_WITHDRAWALS_PER_PAYLOAD``
        withdrawals. Partial withdrawals leave the validator at 32 ETH;
        full withdrawals zero its balance.

        >>> creds = bytes([0x01]) + bytes(11) + bytes.fromhex("11" * 20)
        >>> chain = BeaconChain([
        ...     Validator(0, 33 * GWEI_PER_ETH, creds, withdrawable_epoch=99),
        ...     Validator(1, 32 * GWEI_PER_ETH, creds, withdrawable_epoch=0),
        ...     Validator(2, 0, creds, withdrawable_epoch=0),
        ... ])
        >>> ws = chain.process_block()
        >>> len(ws)
        2
        >>> ws[0].amount
        1000000000
        >>> ws[1].amount == 32 * GWEI_PER_ETH
        True
        >>> chain.validators[0].balance == 32 * GWEI_PER_ETH
        True
        >>> chain.validators[1].balance
        0
        """
        withdrawals = []
        n = len(self.validators)
        if n == 0:
            return withdrawals
        scanned = 0
        idx = self.next_validator_index
        while (scanned < MAX_VALIDATORS_PER_WITHDRAWALS_SWEEP
               and len(withdrawals) < MAX_WITHDRAWALS_PER_PAYLOAD
               and scanned < n):
            v = self.validators[idx]
            amount = v.withdrawal_amount(self.epoch)
            if amount:
                address = v.credentials[12:]  # last 20 bytes of 0x01 creds
                withdrawals.append(Withdrawal(v.index, address, amount))
                v.balance -= amount
                self.paid_out += amount
            idx = (idx + 1) % n
            scanned += 1
        self.next_validator_index = idx
        return withdrawals

    def advance_epoch(self, epochs=1):
        """Move the chain forward by *epochs* epochs.

        >>> chain = BeaconChain()
        >>> chain.advance_epoch(3)
        >>> chain.epoch
        3
        """
        self.epoch += epochs

    def withdrawable_count(self):
        """Validators that would withdraw something right now.

        >>> creds = bytes([0x01]) + bytes(31)
        >>> chain = BeaconChain([Validator(0, 33 * GWEI_PER_ETH, creds,
        ...                                withdrawable_epoch=99)])
        >>> chain.withdrawable_count()
        1
        """
        return sum(1 for v in self.validators
                   if v.withdrawal_amount(self.epoch) > 0)

    def total_withdrawable(self):
        """Total gwei a sweep would pay out right now.

        >>> creds = bytes([0x01]) + bytes(31)
        >>> chain = BeaconChain([
        ...     Validator(0, 33 * GWEI_PER_ETH, creds, withdrawable_epoch=99),
        ...     Validator(1, 5 * GWEI_PER_ETH, creds, withdrawable_epoch=0),
        ... ])
        >>> chain.total_withdrawable() == 6 * GWEI_PER_ETH
        True
        """
        return sum(v.withdrawal_amount(self.epoch) for v in self.validators)


def demo():
    """A small chain: exits pay out in full, stakers skim excess above 32 ETH."""
    def creds(addr_byte):
        return bytes([0x01]) + bytes(11) + bytes([addr_byte]) * 20

    chain = BeaconChain([
        Validator(0, 33 * GWEI_PER_ETH, creds(0xAA), withdrawable_epoch=99),
        Validator(1, 32 * GWEI_PER_ETH, creds(0xBB), withdrawable_epoch=0),
        Validator(2, 35 * GWEI_PER_ETH, creds(0xCC), withdrawable_epoch=99),
        Validator(3, 16 * GWEI_PER_ETH, bytes([0x00]) + bytes(31),
                  withdrawable_epoch=0),   # BLS creds: never withdrawable
        Validator(4, 40 * GWEI_PER_ETH, creds(0xDD), withdrawable_epoch=99),
    ])
    print("block 1 (epoch 0):")
    for w in chain.process_block():
        print("  validator %d <- %d gwei (%.3f ETH)"
              % (w.index, w.amount, w.amount / GWEI_PER_ETH))
    print("paid out so far: %.3f ETH" % (chain.paid_out / GWEI_PER_ETH))
    print("validator 0 balance now: %.3f ETH"
          % (chain.validators[0].balance / GWEI_PER_ETH))
    chain.advance_epoch(100)
    print("block 2 (epoch 100, after exits mature):")
    for w in chain.process_block():
        print("  validator %d <- %d gwei (%.3f ETH)"
              % (w.index, w.amount, w.amount / GWEI_PER_ETH))
    print("paid out total: %.3f ETH" % (chain.paid_out / GWEI_PER_ETH))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--demo", action="store_true", help="run the demo")
    parser.add_argument("--test", action="store_true", help="run the doctests")
    args = parser.parse_args(argv)
    if args.test:
        results = doctest.testmod()
        print("%d doctests, %d failures" % (results.attempted, results.failed))
        return 1 if results.failed else 0
    demo()
    return 0


if __name__ == "__main__":
    sys.exit(main())
