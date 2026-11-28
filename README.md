# eip4895-withdrawals-sim

EIP-4895 beacon-chain withdrawals simulator in pure Python (no dependencies).

After the Shanghai/Capella upgrade, validators can withdraw ETH from the
beacon chain. Each block runs a **withdrawal sweep**: validators are scanned
in index order (wrapping around, resuming where the last sweep stopped) and
up to **16 withdrawals** are paid out per block.

A validator withdraws when it has 0x01 (ETH1 address) withdrawal credentials:

- **Full withdrawal** — its withdrawable epoch has been reached and its
  balance is nonzero: the whole balance is paid out, balance drops to zero.
- **Partial withdrawal** — its effective balance sits at the 32 ETH cap but
  its actual balance is higher: only the excess over 32 ETH is paid out
  (a "skim"), leaving the validator at exactly 32 ETH.

Validators with 0x00 (BLS) credentials never withdraw, and the sweep scans
at most 16,384 validators per block.

## Usage

```bash
python withdrawals.py --demo   # run the demo scenario
python withdrawals.py --test   # run the doctests
```

## Example

```python
from withdrawals import BeaconChain, Validator, GWEI_PER_ETH

creds = bytes([0x01]) + bytes(11) + bytes.fromhex("aa" * 20)
chain = BeaconChain([
    Validator(0, 33 * GWEI_PER_ETH, creds, withdrawable_epoch=99),  # skims 1 ETH
    Validator(1, 32 * GWEI_PER_ETH, creds, withdrawable_epoch=0),   # exits in full
])
for w in chain.process_block():
    print(w.index, w.amount / GWEI_PER_ETH, "ETH")
```

## Notes

- All amounts are in **gwei** (1 ETH = 10⁹ gwei), matching the consensus spec.
- Effective balance is capped at 32 ETH and rounded down to whole ETH, as
  in the pre-EIP-7251 spec (EIP-7251 raises the cap to 2048 ETH — see the
  companion repo `eip7251-max-effective-balance`).
- Constants follow the Capella spec: `MAX_WITHDRAWALS_PER_PAYLOAD = 16`,
  `MAX_VALIDATORS_PER_WITHDRAWALS_SWEEP = 16384`.
