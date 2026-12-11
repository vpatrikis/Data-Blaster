#!/usr/bin/env python3
"""Profile CSV data and emit a compact JSON summary.

Examples:
  python datablaster.py data.csv
  datablaster data.csv -o profile.json
    datablaster data.csv --compare-to baseline.csv -o report.json
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import sys
from datetime import date, datetime
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, TextIO

_BOOLEAN_VALUES = {"true", "false", "yes", "no", "y", "n", "1", "0"}
_INTEGER_PATTERN = re.compile(r"^[+-]?\d+$")
_FLOAT_PATTERN = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")


@dataclass
class ColumnProfile:
    name: str
    inferred_type: str
    non_null: int
    blank: int
    unique: int
    sample_values: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "inferred_type": self.inferred_type,
            "non_null": self.non_null,
            "blank": self.blank,
            "unique": self.unique,
            "sample_values": self.sample_values,
        }


@dataclass
class DatasetProfile:
    path: str
    row_count: int
    columns: list[ColumnProfile]
    validation_issues: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "row_count": self.row_count,
            "column_count": len(self.columns),
            "columns": [column.to_dict() for column in self.columns],
            "validation_issues": self.validation_issues,
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Profile tabular data and write a JSON summary.",
    )
    parser.add_argument(
        "file",
        nargs="?",
        type=Path,
        help="CSV or JSONL input file to profile.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Write output to a file instead of stdout.",
    )
    parser.add_argument(
        "--sqlite-db",
        type=Path,
        help="Profile rows returned by a SQLite query.",
    )
    sqlite_query_group = parser.add_mutually_exclusive_group()
    sqlite_query_group.add_argument(
        "--query",
        help="SQL query to run against the SQLite database.",
    )
    sqlite_query_group.add_argument(
        "--table",
        help="Table name to profile with SELECT * FROM table.",
    )
    parser.add_argument(
        "--compare-to",
        type=Path,
        help="Compare the input file to a baseline CSV and write a drift report.",
    )
    parser.add_argument(
        "--max-missing-values",
        type=_non_negative_int,
        help="Fail if the current dataset has more missing values than this limit.",
    )
    parser.add_argument(
        "--max-duplicate-rows",
        type=_non_negative_int,
        help="Fail if the current dataset has more duplicate rows than this limit.",
    )
    parser.add_argument(
        "--max-type-changes",
        type=_non_negative_int,
        help="Fail if comparison finds more changed column types than this limit.",
    )
    parser.add_argument(
        "--max-added-columns",
        type=_non_negative_int,
        help="Fail if comparison finds more added columns than this limit.",
    )
    parser.add_argument(
        "--max-removed-columns",
        type=_non_negative_int,
        help="Fail if comparison finds more removed columns than this limit.",
    )
    return parser


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a non-negative integer") from error
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return parsed


def _coerce_text(value: Any) -> str:
    if value is None:
        return ""

    return str(value)


def _build_missing_value_issue(column: ColumnProfile) -> dict[str, Any] | None:
    if column.blank == 0:
        return None

    return {
        "code": "missing_values",
        "severity": "warning",
        "scope": "column",
        "column": column.name,
        "count": column.blank,
        "message": f"Column {column.name} has {column.blank} missing value{'s' if column.blank != 1 else ''}.",
    }


def _build_duplicate_row_issue(duplicate_row_count: int, path: str) -> dict[str, Any] | None:
    if duplicate_row_count == 0:
        return None

    return {
        "code": "duplicate_rows",
        "severity": "warning",
        "scope": "dataset",
        "path": path,
        "count": duplicate_row_count,
        "message": f"Found {duplicate_row_count} duplicate row{'s' if duplicate_row_count != 1 else ''}.",
    }


def _build_type_change_issue(name: str, current_type: str, baseline_type: str) -> dict[str, Any]:
    return {
        "code": "type_change",
        "severity": "warning",
        "scope": "column",
        "column": name,
        "current_type": current_type,
        "baseline_type": baseline_type,
        "message": f"Column {name} changed from {baseline_type} to {current_type}.",
    }


def _is_boolean_value(value: str) -> bool:
    return value.strip().lower() in _BOOLEAN_VALUES


def _is_integer_value(value: str) -> bool:
    return bool(_INTEGER_PATTERN.fullmatch(value.strip()))


def _is_float_value(value: str) -> bool:
    stripped = value.strip()
    if _INTEGER_PATTERN.fullmatch(stripped):
        return False
    return bool(_FLOAT_PATTERN.fullmatch(stripped))


def _is_date_value(value: str) -> bool:
    stripped = value.strip().replace("Z", "+00:00")
    try:
        datetime.fromisoformat(stripped)
        return True
    except ValueError:
        try:
            date.fromisoformat(stripped)
            return True
        except ValueError:
            return False


def infer_column_type(values: list[str]) -> str:
    non_empty_values = [value for value in values if value.strip()]
    if not non_empty_values:
        return "empty"

    if all(_is_boolean_value(value) for value in non_empty_values):
        return "boolean"

    if all(_is_integer_value(value) for value in non_empty_values):
        return "integer"

    if all(_is_float_value(value) for value in non_empty_values):
        return "float"

    if all(_is_date_value(value) for value in non_empty_values):
        return "datetime" if any("T" in value or ":" in value for value in non_empty_values) else "date"

    return "text"


def _count_duplicate_rows(rows: list[tuple[str, ...]]) -> int:
    seen_rows: set[tuple[str, ...]] = set()
    duplicate_row_count = 0

    for signature in rows:
        if signature in seen_rows:
            duplicate_row_count += 1
        else:
            seen_rows.add(signature)

    return duplicate_row_count


class _TabularProfiler:
    def __init__(
        self,
        field_names: list[str] | None,
        *,
        path: str,
        sample_size: int,
        discover_fields: bool = False,
    ) -> None:
        self.field_names = list(field_names or [])
        self.path = path
        self.sample_size = sample_size
        self.discover_fields = discover_fields
        self.seen_values: dict[str, set[str]] = {name: set() for name in self.field_names}
        self.sample_values: dict[str, list[str]] = {name: [] for name in self.field_names}
        self.non_null_counts: dict[str, int] = {name: 0 for name in self.field_names}
        self.blank_counts: dict[str, int] = {name: 0 for name in self.field_names}
        self.seen_rows: set[tuple[str, ...]] = set()
        self.duplicate_row_count = 0
        self.row_count = 0

    def add(self, row: dict[str, Any]) -> None:
        normalized_row = {str(name): _coerce_text(value) for name, value in row.items()}

        if self.discover_fields:
            for name in normalized_row:
                if name not in self.seen_values:
                    self.field_names.append(name)
                    self.seen_rows = {signature + ("",) for signature in self.seen_rows}
                    self.seen_values[name] = set()
                    self.sample_values[name] = []
                    self.non_null_counts[name] = 0
                    self.blank_counts[name] = self.row_count

        signature = tuple(normalized_row.get(name, "").strip() for name in self.field_names)
        if signature in self.seen_rows:
            self.duplicate_row_count += 1
        else:
            self.seen_rows.add(signature)

        for name in self.field_names:
            text = normalized_row.get(name, "")
            if text.strip() == "":
                self.blank_counts[name] += 1
                continue

            self.non_null_counts[name] += 1
            self.seen_values[name].add(text)
            samples = self.sample_values[name]
            if len(samples) < self.sample_size and text not in samples:
                samples.append(text)

        self.row_count += 1

    def finish(self) -> DatasetProfile:
        columns = [
            ColumnProfile(
                name=name,
                inferred_type=infer_column_type(list(self.seen_values[name])),
                non_null=self.non_null_counts[name],
                blank=self.blank_counts[name],
                unique=len(self.seen_values[name]),
                sample_values=self.sample_values[name],
            )
            for name in self.field_names
        ]
        validation_issues = []
        if self.field_names:
            validation_issues = [
                issue
                for issue in (
                    *(_build_missing_value_issue(column) for column in columns),
                    _build_duplicate_row_issue(self.duplicate_row_count, self.path),
                )
                if issue is not None
            ]
        return DatasetProfile(
            path=self.path,
            row_count=self.row_count,
            columns=columns,
            validation_issues=validation_issues,
        )


def _profile_tabular_rows(
    rows: Iterable[dict[str, Any]],
    field_names: list[str],
    *,
    path: str,
    sample_size: int,
) -> DatasetProfile:
    profiler = _TabularProfiler(field_names, path=path, sample_size=sample_size)
    for row in rows:
        profiler.add(row)
    return profiler.finish()


def profile_csv(path: Path, *, sample_size: int = 3) -> DatasetProfile:
    with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
        reader = csv.DictReader(handle)
        field_names = list(reader.fieldnames or [])

        if not field_names:
            return DatasetProfile(path=str(path), row_count=0, columns=[])

        return _profile_tabular_rows(reader, field_names, path=str(path), sample_size=sample_size)


def profile_records(
    records: Iterable[dict[str, Any]],
    *,
    path: str = "<records>",
    field_names: list[str] | None = None,
    sample_size: int = 3,
) -> DatasetProfile:
    profiler = _TabularProfiler(
        field_names,
        path=path,
        sample_size=sample_size,
        discover_fields=field_names is None,
    )
    for record in records:
        profiler.add(record)
    return profiler.finish()


def profile_json_lines(path: Path, *, sample_size: int = 3) -> DatasetProfile:
    def read_records() -> Iterable[dict[str, Any]]:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line_number, raw_line in enumerate(handle, start=1):
                line = raw_line.strip()
                if not line:
                    continue

                payload = json.loads(line)
                if not isinstance(payload, dict):
                    raise RuntimeError(f"Line {line_number} in {path} is not a JSON object")
                yield payload

    return profile_records(read_records(), path=str(path), sample_size=sample_size)


def profile_sqlite_query(database: Path, query: str, *, sample_size: int = 3) -> DatasetProfile:
    with sqlite3.connect(database) as connection:
        cursor = connection.execute(query)
        field_names = [
            description[0] if description and description[0] else f"column_{index + 1}"
            for index, description in enumerate(cursor.description or [])
        ]
        profiler = _TabularProfiler(
            field_names,
            path=f"sqlite:///{database}",
            sample_size=sample_size,
        )
        for row in cursor:
            profiler.add(
                {field_names[index]: row[index] for index in range(len(field_names))}
            )
        return profiler.finish()


def profile_sqlite_table(database: Path, table: str, *, sample_size: int = 3) -> DatasetProfile:
    quoted_table = table.replace('"', '""')
    return profile_sqlite_query(database, f'SELECT * FROM "{quoted_table}"', sample_size=sample_size)


def profile_source(source: Path, *, sample_size: int = 3) -> DatasetProfile:
    if source.suffix.lower() in {".jsonl", ".ndjson"}:
        return profile_json_lines(source, sample_size=sample_size)

    return profile_csv(source, sample_size=sample_size)


def profile_pandas_dataframe(dataframe: Any) -> DatasetProfile:
    if not hasattr(dataframe, "columns"):
        raise RuntimeError("pandas dataframe must provide columns")

    return _profile_dataframe_like(dataframe, path="<pandas-dataframe>")


def profile_spark_dataframe(dataframe: Any) -> DatasetProfile:
    if not hasattr(dataframe, "toPandas"):
        raise RuntimeError("spark dataframe must provide toPandas()")

    return _profile_dataframe_like(dataframe.toPandas(), path="<spark-dataframe>")


def compare_profiles(current: DatasetProfile, baseline: DatasetProfile) -> dict[str, Any]:
    current_columns = {column.name: column for column in current.columns}
    baseline_columns = {column.name: column for column in baseline.columns}

    current_names = set(current_columns)
    baseline_names = set(baseline_columns)
    added_columns = sorted(current_names - baseline_names)
    removed_columns = sorted(baseline_names - current_names)

    changed_columns: list[dict[str, Any]] = []
    type_changes: list[dict[str, Any]] = []
    validation_issues: list[dict[str, Any]] = []
    for name in sorted(current_names & baseline_names):
        current_column = current_columns[name]
        baseline_column = baseline_columns[name]

        current_values = current_column.to_dict()
        baseline_values = baseline_column.to_dict()
        if current_values == baseline_values:
            continue

        type_changed = current_column.inferred_type != baseline_column.inferred_type
        if type_changed:
            type_changes.append(
                {
                    "name": name,
                    "current_type": current_column.inferred_type,
                    "baseline_type": baseline_column.inferred_type,
                }
            )
            validation_issues.append(
                _build_type_change_issue(name, current_column.inferred_type, baseline_column.inferred_type)
            )

        changed_columns.append(
            {
                "name": name,
                "current": current_values,
                "baseline": baseline_values,
                "delta": {
                    "non_null": current_column.non_null - baseline_column.non_null,
                    "blank": current_column.blank - baseline_column.blank,
                    "unique": current_column.unique - baseline_column.unique,
                    "inferred_type_changed": type_changed,
                    "sample_values_changed": current_column.sample_values != baseline_column.sample_values,
                },
            }
        )

    return {
        "current": current.to_dict(),
        "baseline": baseline.to_dict(),
        "current_path": current.path,
        "baseline_path": baseline.path,
        "row_count_delta": current.row_count - baseline.row_count,
        "schema_drift": {
            "added_columns": added_columns,
            "removed_columns": removed_columns,
        },
        "type_changes": type_changes,
        "column_changes": changed_columns,
        "validation_issues": [*current.validation_issues, *validation_issues],
        "summary": {
            "added_column_count": len(added_columns),
            "removed_column_count": len(removed_columns),
            "changed_column_count": len(changed_columns),
            "type_changed_column_count": len(type_changes),
        },
    }


def _profile_dataframe_like(dataframe: Any, *, path: str) -> DatasetProfile:
    if not hasattr(dataframe, "columns"):
        raise RuntimeError("dataframe must provide columns")

    columns: list[ColumnProfile] = []
    ordered_column_names = [str(name) for name in list(dataframe.columns)]
    column_values: dict[str, list[str]] = {}
    for name in ordered_column_names:
        series = dataframe[name]
        missing = int(series.isna().sum())
        blank_strings = int((series.astype(str).str.strip() == "").sum())
        non_null = int(series.notna().sum()) - blank_strings
        blank = missing + blank_strings
        observed_values = [str(value) for value in series.dropna().astype(str).tolist() if str(value).strip()]
        column_values[name] = ["" if value is None else str(value) for value in series.tolist()]
        unique = int(len(set(observed_values)))
        samples: list[str] = []
        for value in observed_values[:3]:
            text = str(value)
            if text not in samples:
                samples.append(text)
        columns.append(
            ColumnProfile(
                name=str(name),
                inferred_type=infer_column_type(observed_values),
                non_null=non_null,
                blank=blank,
                unique=unique,
                sample_values=samples,
            )
        )

    row_count = int(len(dataframe))
    row_signatures = [tuple(column_values[name][index].strip() for name in ordered_column_names) for index in range(row_count)]
    validation_issues = [
        issue
        for issue in (
            *(_build_missing_value_issue(column) for column in columns),
            _build_duplicate_row_issue(_count_duplicate_rows(row_signatures), path),
        )
        if issue is not None
    ]

    return DatasetProfile(
        path=path,
        row_count=row_count,
        columns=columns,
        validation_issues=validation_issues,
    )


def write_output(profile: DatasetProfile, handle: TextIO) -> None:
    json.dump(profile.to_dict(), handle, indent=2)
    handle.write("\n")


def write_json_report(report: dict[str, Any], handle: TextIO) -> None:
    json.dump(report, handle, indent=2)
    handle.write("\n")


def _quality_gate_failures(
    report: dict[str, Any],
    limits: dict[str, int | None],
) -> list[str]:
    issues = report.get("validation_issues", [])
    schema_drift = report.get("schema_drift", {})
    summary = report.get("summary", {})
    observed = {
        "max_missing_values": sum(
            issue.get("count", 0)
            for issue in issues
            if issue.get("code") == "missing_values"
        ),
        "max_duplicate_rows": sum(
            issue.get("count", 0)
            for issue in issues
            if issue.get("code") == "duplicate_rows"
        ),
        "max_type_changes": summary.get("type_changed_column_count", 0),
        "max_added_columns": len(schema_drift.get("added_columns", [])),
        "max_removed_columns": len(schema_drift.get("removed_columns", [])),
    }
    labels = {
        "max_missing_values": "missing values",
        "max_duplicate_rows": "duplicate rows",
        "max_type_changes": "type changes",
        "max_added_columns": "added columns",
        "max_removed_columns": "removed columns",
    }
    return [
        f"{labels[name]}: {observed[name]} exceeds maximum {limit}"
        for name, limit in limits.items()
        if limit is not None and observed[name] > limit
    ]


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    compare_only_limits = (
        "max_type_changes",
        "max_added_columns",
        "max_removed_columns",
    )
    if args.compare_to is None:
        for name in compare_only_limits:
            if getattr(args, name) is not None:
                parser.error(f"--{name.replace('_', '-')} requires --compare-to")

    if args.sqlite_db:
        if args.query:
            profile = profile_sqlite_query(args.sqlite_db, args.query)
        elif args.table:
            profile = profile_sqlite_table(args.sqlite_db, args.table)
        else:
            parser.error("--sqlite-db requires --query or --table")
    elif args.file is not None:
        profile = profile_source(args.file)
    else:
        parser.error("provide a file path or --sqlite-db")

    if args.compare_to:
        baseline = profile_source(args.compare_to)
        payload: dict[str, Any] = compare_profiles(profile, baseline)
        writer = write_json_report
    else:
        payload = profile
        writer = write_output

    if args.output:
        with args.output.open("w", encoding="utf-8", newline="\n") as handle:
            writer(payload, handle)
    else:
        writer(payload, sys.stdout)

    report = payload.to_dict() if isinstance(payload, DatasetProfile) else payload
    limits = {
        "max_missing_values": args.max_missing_values,
        "max_duplicate_rows": args.max_duplicate_rows,
        "max_type_changes": args.max_type_changes,
        "max_added_columns": args.max_added_columns,
        "max_removed_columns": args.max_removed_columns,
    }
    failures = _quality_gate_failures(report, limits)
    if failures:
        print("Quality gate failed: " + "; ".join(failures), file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())