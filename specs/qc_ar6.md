# Spec: qc_ar6.py

## 1. Purpose

Check AR6 regional averages (CMIP6, CESM2-LE or CMIP7; `tas` or `pr`) for missing, implausible
or wrongly averaged data. Written after the mask error in `specs/cmip6_ar6.md`, section 6,
which no existing check could find.

## 2. Inputs

| File / source | Relevant fields | Filters applied |
|---|---|---|
| Directory given on the command line (default `ar6_data/`) | `tas` or `pr` `(member_id, time, region)` | `--source` restricts to given models |
| Pangeo CMIP6 catalog and stores | one month of every member | only with `--recompute` (CMIP6 only) |

## 3. Outputs

| File | Contents | Format |
|---|---|---|
| stdout | Counts and one line per flag; exit code 1 if anything is flagged | text |

## 4. Algorithm

For each file, flag:

1. A region count other than 58, or a repeated `member_id`.
2. A member with months where only some regions are missing.
3. A member with missing or repeated months between its first and last month.
4. A member with values outside `RANGE`.
5. `tas`, files with at least 3 members: take the departure from the ensemble median in months with at least 3 members, average over time, and flag a member if any region exceeds `ENSEMBLE_TOL` (at least `MIN_MONTHS` months required).
6. `--recompute`: recompute the regional means of the member's middle month from the original store, with a mask built on its own grid, and flag differences above `RECOMPUTE_TOL`.

## 5. Constants & Scientific Rationale

All are engineering choices for error detection, not scientific thresholds.

| Name | Value | Why |
|---|---|---|
| `RANGE` | `tas` 180-335 K; `pr` -1e-6 to 6e-4 kg m-2 s-1 | CanESM5 `ssp585` reaches 328 K in 2246 (SAM), confirmed in the original store |
| `ENSEMBLE_TOL` | 5 K | Flags EC-Earth errors of about 10 K and no member of any other model |
| `MIN_MONTHS` | 120 | Avoids flags from short overlaps |
| `RECOMPUTE_TOL` | 1e-3 K; 1e-9 kg m-2 s-1 | Far above rounding error |

## 6. Edge Cases & Error Handling

- **The ensemble check can point at the wrong members.** If most members are wrong, the median is wrong and the correct ones are flagged. This happened with the old EC-Earth files. It also cannot judge files with one or two members.
- **Only `--recompute` finds an error shared by all members**, or a small one. It reads one month per member, so it does not check the rest of the record.

## 7. Synchronization Log

| Date | Code change | Spec updated |
|---|---|---|
| 2026-12-20 | Initial version. On the old EC-Earth3-Veg files, `--recompute` found all 25 bad members. All current AR6 directories pass; the 387 regenerated EC-Earth `tas` members also pass `--recompute` | Spec created |

## Open items

- `--recompute` has been run only for EC-Earth `tas`. For the other models, members' coordinates match the mask exactly and a random sample agreed. Decide whether to run it on all of `ar6_data/` and `ar6_pr_data/`.

## Verification Snippet

```python
import subprocess, sys
for d in ("ar6_data", "ar6_pr_data", "lens2_ar6_data", "cmip7_ar6_data", "cmip7_ar6_pr_data"):
    r = subprocess.run([sys.executable, "qc_ar6.py", d], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
print("OK")
```
