# Data Blaster

Catch missing values, duplicate rows, and schema drift before they surprise
downstream jobs. Data Blaster is a lightweight Python CLI and library for
profiling tabular data, with no required runtime dependencies for core use.
It works with CSV, JSON Lines, SQLite, Python records, pandas DataFrames, and
Spark DataFrames.

The repository also includes `dedupe`, a standalone CLI for removing duplicate
text lines. Data profiling is the primary project; the tools are available as
separate commands.

## Features

- Summarize row and column counts, inferred types, missing values, unique values,
  and representative samples.
- Detect duplicate rows and compare profiles for changed columns, type changes,
  and added or removed fields.
- Read CSV and JSON Lines files and SQLite tables or query results.
- Use the same profile shape with Python records, pandas DataFrames, and Spark
  DataFrames.
- Stream CSV, JSON Lines, SQLite, and generic-record input rather than retaining
  every original row. Exact unique-value and duplicate-row detection still uses
  memory proportional to distinct values and rows.

## Install

Requires Python 3.9 or later. The package metadata declares `>=3.9` with no
upper limit; CI is configured to test Python 3.9 through 3.14.

After the first release is published to PyPI, install it with:

```bash
python -m pip install data-blaster
```

Until then, install from a checkout with `python -m pip install .`.

Optional integrations:

```bash
python -m pip install "data-blaster[pandas]"
python -m pip install "data-blaster[spark]"
```

The Spark extra installs PySpark and pandas. Spark profiling currently converts
the DataFrame to pandas with `toPandas()`, so the data must fit in the driver's
memory. Core CSV, JSON Lines, SQLite, and record profiling do not require pandas.

## Quick start

The repository includes a small example at [`examples/sales.csv`](examples/sales.csv):

```bash
datablaster examples/sales.csv
datablaster examples/sales.csv --output profile.json
datablaster examples/sales.csv --compare-to examples/sales-baseline.csv
datablaster --sqlite-db sample.db --query "SELECT * FROM customers"
datablaster --sqlite-db sample.db --table customers
```

The output is JSON. For the sample dataset, the profile includes:

```json
{
  "row_count": 3,
  "column_count": 3,
  "columns": [
    {"name": "order_id", "inferred_type": "integer", "non_null": 3, "blank": 0, "unique": 3, "sample_values": ["1001", "1002", "1003"]},
    {"name": "region", "inferred_type": "text", "non_null": 3, "blank": 0, "unique": 2, "sample_values": ["west", "east"]},
    {"name": "amount", "inferred_type": "float", "non_null": 2, "blank": 1, "unique": 2, "sample_values": ["25.50", "30.25"]}
  ],
  "validation_issues": [
    {
      "code": "missing_values",
      "severity": "warning",
      "scope": "column",
      "column": "amount",
      "count": 1,
      "message": "Column amount has 1 missing value."
    }
  ]
}
```

The complete generated output is in
[`examples/sales-profile.json`](examples/sales-profile.json). Recreate it with
`datablaster examples/sales.csv --output examples/sales-profile.json`.

To compare two CSV or JSON Lines datasets:

```bash
datablaster examples/sales.csv --compare-to examples/sales-baseline.csv -o drift.json
```

The comparison report contains added and removed columns, row-count deltas,
changed column summaries, type changes, and validation issues.

## Use quality limits in CI

Reports are informational by default: a profile with warnings still exits
successfully. Opt into quality gates by setting maximum counts. If a configured
limit is exceeded, Data Blaster writes the report and exits with status 1, so a
CI job can fail while keeping the JSON report available for inspection.

For example, reject missing values, duplicate rows, and any schema drift:

```bash
datablaster data/current.csv \
  --compare-to data/baseline.csv \
  --max-missing-values 0 \
  --max-duplicate-rows 0 \
  --max-type-changes 0 \
  --max-added-columns 0 \
  --max-removed-columns 0 \
  --output data-blaster-report.json
```

Each limit is optional; missing-value and duplicate-row limits apply to the
current dataset, while type-change and added/removed-column limits require
`--compare-to`. Counts are totals, not percentages. A GitHub Actions job can
upload the report even when the quality gate fails:

```yaml
- uses: actions/checkout@v4
- uses: actions/setup-python@v5
  with:
    python-version: "3.12"
- run: python -m pip install .
- name: Check dataset quality
  run: >
    datablaster data/current.csv
    --compare-to data/baseline.csv
    --max-missing-values 0
    --max-duplicate-rows 0
    --max-type-changes 0
    --max-added-columns 0
    --max-removed-columns 0
    --output data-blaster-report.json
- uses: actions/upload-artifact@v4
  if: always()
  with:
    name: data-blaster-report
    path: data-blaster-report.json
    if-no-files-found: ignore
```

## Python API

```python
from pathlib import Path

from datablaster import compare_profiles, profile_csv, profile_records

current = profile_csv(Path("examples/sales.csv"))
baseline = profile_csv(Path("examples/sales-baseline.csv"))
report = compare_profiles(current, baseline)

records_profile = profile_records(
    ({"id": row_id, "status": status} for row_id, status in [(1, "new"), (2, "done")])
)
```

Other entry points include `profile_json_lines`, `profile_sqlite_query`,
`profile_sqlite_table`, `profile_pandas_dataframe`, and
`profile_spark_dataframe`. `profile_records` accepts any iterable of mappings.
Missing values and duplicate rows are reported in `validation_issues`; type
inference is heuristic and intended for inspection, not strict schema
validation.

## Dedupe CLI

The companion `dedupe` command keeps the first occurrence of each line:

```bash
dedupe input.txt
cat input.txt | dedupe
dedupe input.txt -o unique.txt --ignore-case --strip-whitespace
```

Use `--keep-empty` to retain one empty line. The Python API is
`dedupe.dedupe_lines`.

## Development and tests

```bash
git clone https://github.com/vpatrikis/Data-Blaster.git
cd Data-Blaster
python -m pip install -e .
python -m unittest discover -s tests -v
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for development guidance and
[ROADMAP.md](ROADMAP.md) for planned work. The project is MIT licensed; see
[LICENSE](LICENSE).
