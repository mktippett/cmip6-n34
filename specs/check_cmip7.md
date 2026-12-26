# Spec: check_cmip7.py

## 1. Purpose

Report what is new or changed in the ESGF catalogs for CMIP7 `ts`, `tas` and `pr`: first for
the four outputs of this project, then for all experiments since the last check. It
downloads no model data and starts no runs.

## 2. Inputs

| File / source | Relevant fields | Filters applied |
|---|---|---|
| ESGF STAC catalogs (`cmip7_utils.search_catalogs`) | as in `specs/cmip7_n34.md` | Monthly, global; the branded names used by `cmip7_n34.py` and `cmip7_ar6.py`; current, unretracted versions |
| `cmip7_n34_data/`, `cmip7_n34r_data/`, `cmip7_ar6_data/`, `cmip7_ar6_pr_data/` | member files; `dataset_id` in the combined files | None |
| `cmip7_refs.icechunk/` (or `--store`) | `n_files` per stored dataset | Read only |
| `cmip7_catalog_snapshot.csv` (or `--snapshot`) | all columns, as text | None |

Environment: `cmip7-arco`.

## 3. Outputs

| Output | Contents | Format |
|---|---|---|
| stdout | Per output: members to compute with sizes, known exceptions, withdrawn or replaced data, changed file counts. Then changes since the snapshot | text |
| `cmip7_catalog_snapshot.csv` | One row per current dataset: `branded_name`, `institution_id`, `source_id`, `experiment_id`, `member_id`, `grid_label`, `version`, `n_files`, `first_seen`. Tracked in git | CSV |

## 4. Algorithm

1. Search the catalogs for the three variables at the same time. Stop, leaving the snapshot as it was, if either catalog fails, returns no datasets, or returns far fewer than the other (`MIN_CATALOG_RATIO`, `specs/cmip7_n34.md`).
2. For each output, apply the experiment list and grid selection of `cmip7_utils.run`, then list members without a checkpoint file. Members matched by `known_exception` are counted on a separate line. Withdrawn data and file counts are found by the functions `--dry-run` uses.
3. Compare all current datasets with the snapshot, matching on every column except `version`, `n_files` and `first_seen`. Report datasets added, withdrawn, with a new version, and with a different number of files under the same version. Mark experiments outside `EXPERIMENTS`.
4. Save the new snapshot if anything differs. `first_seen` is kept while the version is unchanged; otherwise it is the date of the check.

## 5. Constants & Scientific Rationale

| Name | Value | Why |
|---|---|---|
| `OUTPUTS` | Directory and prefix of each output, by branded name | `n34` and `n34r` share one `ts` search |
| `known_exception` | UKCM2a-0-HH; AWI-ESM3-4-2-veg-HR `pr` on `g122` | Decision deferred (`specs/cmip7_n34.md`, open items); no regular grid (`specs/cmip7_ar6.md`, section 6). Update it when a decision changes. The grid is part of the AWI rule, so a regular-grid version would be reported |

## 6. Edge Cases & Error Handling

- **`first_seen` is a check date, not a publication date.** For datasets in the first snapshot (2026-12-25) it means "on or before".
- **Changes are reported once**, because the snapshot is then updated. Use `git diff cmip7_catalog_snapshot.csv` to see them again until it is committed. Members to compute are listed at every check until they are computed.
- **Withdrawn datasets leave the snapshot**; earlier versions of the file in git keep them. If one returns, it counts as added.
- **A slightly incomplete answer** (above `MIN_CATALOG_RATIO`), or one equally incomplete in both catalogs, would appear as withdrawals. Check the dataset counts printed first, and rerun, before believing a large number.
- **Known exceptions do not affect the snapshot comparison**, so new UKCM2a-0-HH runs are still reported there.
- **Exit code is 0 when changes are found**; it is nonzero only on an error.

## 7. Synchronization Log

| Date | Code change | Spec updated |
|---|---|---|
| 2026-12-25 | Initial version | Spec created. Baseline: 2,898 datasets |
| 2026-12-25 | Stops on partial catalog answers; lists members on unused grids (both in `cmip7_utils.py`). No change in the reported data | Sections 4 and 6 |

## Verification Snippet

```python
import check_cmip7 as c

old = c.read_snapshot(c.SNAPSHOT)
assert list(old.columns) == c.COLUMNS and not old.duplicated(c.KEYS).any()
assert all(rows.empty for rows in c.compare(old, old).values())
new = old.drop(index=0).reset_index(drop=True)
new.loc[0, "version"] = "99999999"
new.loc[1, "n_files"] = "999"
assert [len(rows) for rows in c.compare(old, new).values()] == [0, 1, 1, 1]
assert [len(rows) for rows in c.compare(new, old).values()] == [1, 0, 1, 1]
print(f"OK: {len(old)} datasets")
```
