# Spec: qc_cmip7_n34.py

## 1. Purpose

Check the CMIP7 Niño 3.4 files for implausible values, gaps, and breaks between
historical and scenario runs. Read-only: it reports problems and changes nothing.

## 2. Inputs

| File | Relevant fields | Filters applied |
|---|---|---|
| `cmip7_n34_data/n34_*.nc` (or `--dir`) | `n34(member_id, time)`, K; `parent_member_id`; `experiment_id` | None; NaN padding is removed per member |

Environment: `cmip7-arco`.

## 3. Outputs

| Output | Contents | Format |
|---|---|---|
| stdout | Per file: members, time spans, mean. Then joins checked, scenario members without a matching historical run, differing parent labels, and flags | text |

## 4. Algorithm

For each member:

1. Flag if the minimum is below `RANGE_MIN` or the maximum is above `RANGE_MAX`.
2. Flag if the standard deviation is below `STD_MIN`.
3. Flag if any month is missing or repeated.
4. For `scen7-*` members, find the historical member of the same model with the same realization number (`r`).
   1. If there is not exactly one, list the member as unchecked.
   2. Flag if the scenario does not start one month after the historical run ends.
   3. Otherwise flag if |first scenario month - last historical month| exceeds the largest |January - preceding December| of that historical run.
   4. List the member if the catalog's parent label differs from the matched member.

## 5. Constants & Scientific Rationale

| Name | Value | Why |
|---|---|---|
| `RANGE_MIN`, `RANGE_MAX`, `STD_MIN` | 250 K, 315 K, 0.1 K | Same as `qc_n34.py`; see `specs/qc_n34.md` |
| Join step limit | Largest December-to-January change of the matched historical run | The join is a December-to-January change, so it is compared with the same change within the run |

## 6. Edge Cases & Error Handling

- **Matching by realization number.** Catalog parent labels are unreliable and the `f` index can change between experiments; see `specs/cmip7_n34.md`.
- **A flagged step is not proof of an error.** A large natural change can exceed the historical maximum.
- **An overlap is flagged as a non-contiguous join**, and its step is then not checked.
- **Exit code is 0 even with flags**; read the output.

## 7. Synchronization Log

| Date | Code change | Spec updated |
|---|---|---|
| 2026-12-19 | Initial version | Spec created. Full run: 49 files, 143 joins checked, 8 unchecked, 5 flags |

## Verification Snippet

```python
import subprocess, sys
from pathlib import Path

n_files = len(list(Path("cmip7_n34_data").glob("n34_*.nc")))
assert n_files > 0, "no output files"
result = subprocess.run([sys.executable, "qc_cmip7_n34.py"], capture_output=True, text=True)
assert result.returncode == 0, result.stderr
assert f"Checking {n_files} files" in result.stdout
assert "Scenario joins checked:" in result.stdout
print(f"OK: {n_files} files")
```
