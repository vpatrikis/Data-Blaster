import json
import importlib.util
import sqlite3
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import unittest
from typing import Optional

from datablaster import (
    compare_profiles,
    main,
    profile_csv,
    profile_json_lines,
    profile_pandas_dataframe,
    profile_records,
    profile_sqlite_query,
    profile_sqlite_table,
    profile_spark_dataframe,
    write_json_report,
    write_output,
)


class FakeSeriesStrAccessor:
    def __init__(self, values: list[str]) -> None:
        self._values = values

    def strip(self) -> "FakeSeries":
        return FakeSeries([value.strip() for value in self._values])


class FakeSeries:
    def __init__(self, values: list[Optional[str]]) -> None:
        self._values = values
        self.str = FakeSeriesStrAccessor([value or "" for value in values])

    def notna(self) -> "FakeSeriesMask":
        return FakeSeriesMask([value is not None for value in self._values])

    def isna(self) -> "FakeSeriesMask":
        return FakeSeriesMask([value is None for value in self._values])

    def astype(self, _type: object) -> "FakeSeries":
        return FakeSeries([str(value) for value in self._values])

    def dropna(self) -> "FakeSeries":
        return FakeSeries([value for value in self._values if value is not None and value != ""])

    def nunique(self) -> int:
        return len({value for value in self._values if value is not None and value != ""})

    def head(self, size: int) -> "FakeSeries":
        return FakeSeries(self._values[:size])

    def tolist(self) -> list[str]:
        return ["" if value is None else str(value) for value in self._values]

    def __eq__(self, other: object) -> "FakeSeriesMask":
        return FakeSeriesMask([value == other for value in self._values])


class FakeSeriesMask:
    def __init__(self, values: list[bool]) -> None:
        self._values = values

    def sum(self) -> int:
        return sum(1 for value in self._values if value)


class FakePandasFrame:
    def __init__(self, columns: dict[str, list[Optional[str]]]) -> None:
        self._columns = columns
        self.columns = list(columns)

    def __getitem__(self, name: str) -> FakeSeries:
        return FakeSeries(self._columns[name])

    def __len__(self) -> int:
        if not self.columns:
            return 0
        return len(self._columns[self.columns[0]])


class FakeSparkFrame:
    def __init__(self, pandas_frame: FakePandasFrame) -> None:
        self._pandas_frame = pandas_frame

    def toPandas(self) -> FakePandasFrame:
        return self._pandas_frame


class ProfileCsvTests(unittest.TestCase):
    def test_profiles_row_and_column_counts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "sample.csv"
            csv_path.write_text(
                "name,city\nAlice,NY\nAlice,NY\n,LA\nBob,NY\n",
                encoding="utf-8",
            )

            profile = profile_csv(csv_path)

            self.assertEqual(profile.row_count, 4)
            self.assertEqual(len(profile.columns), 2)

            name_column = profile.columns[0]
            city_column = profile.columns[1]

            self.assertEqual(name_column.name, "name")
            self.assertEqual(name_column.inferred_type, "text")
            self.assertEqual(name_column.non_null, 3)
            self.assertEqual(name_column.blank, 1)
            self.assertEqual(name_column.unique, 2)
            self.assertEqual(name_column.sample_values, ["Alice", "Bob"])

            self.assertEqual(city_column.name, "city")
            self.assertEqual(city_column.inferred_type, "text")
            self.assertEqual(city_column.non_null, 4)
            self.assertEqual(city_column.blank, 0)
            self.assertEqual(city_column.unique, 2)
            self.assertEqual(city_column.sample_values, ["NY", "LA"])

            issue_codes = [issue["code"] for issue in profile.validation_issues]
            self.assertIn("missing_values", issue_codes)
            self.assertIn("duplicate_rows", issue_codes)

            duplicate_issue = next(issue for issue in profile.validation_issues if issue["code"] == "duplicate_rows")
            self.assertEqual(duplicate_issue["count"], 1)

    def test_infers_common_column_types(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "typed.csv"
            csv_path.write_text(
                "id,score,active,created,name\n1,1.5,true,2026-05-14,Alice\n2,2.75,false,2026-05-15,Bob\n",
                encoding="utf-8",
            )

            profile = profile_csv(csv_path)

            self.assertEqual([column.inferred_type for column in profile.columns], ["integer", "float", "boolean", "date", "text"])


class WriteOutputTests(unittest.TestCase):
    def test_writes_json_summary(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "sample.csv"
            csv_path.write_text("name\nAlice\n", encoding="utf-8")

            profile = profile_csv(csv_path)
            output_path = Path(temp_dir) / "profile.json"

            with output_path.open("w", encoding="utf-8") as handle:
                write_output(profile, handle)

            payload = json.loads(output_path.read_text(encoding="utf-8"))

            self.assertEqual(payload["row_count"], 1)
            self.assertEqual(payload["column_count"], 1)
            self.assertEqual(payload["columns"][0]["name"], "name")
            self.assertEqual(payload["columns"][0]["inferred_type"], "text")


class CompareProfilesTests(unittest.TestCase):
    def test_reports_schema_drift_and_column_changes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            baseline_path = Path(temp_dir) / "baseline.csv"
            current_path = Path(temp_dir) / "current.csv"

            baseline_path.write_text(
                "name,city\nAlice,NY\nBob,LA\n",
                encoding="utf-8",
            )
            current_path.write_text(
                "name,state\nAlice,CA\nCara,TX\n",
                encoding="utf-8",
            )

            baseline = profile_csv(baseline_path)
            current = profile_csv(current_path)

            report = compare_profiles(current, baseline)

            self.assertEqual(report["row_count_delta"], 0)
            self.assertEqual(report["schema_drift"]["added_columns"], ["state"])
            self.assertEqual(report["schema_drift"]["removed_columns"], ["city"])
            self.assertEqual(report["summary"]["added_column_count"], 1)
            self.assertEqual(report["summary"]["removed_column_count"], 1)
            self.assertEqual(report["summary"]["changed_column_count"], 1)
            self.assertEqual(report["summary"]["type_changed_column_count"], 0)
            self.assertEqual(report["column_changes"][0]["name"], "name")
            self.assertTrue(report["column_changes"][0]["delta"]["sample_values_changed"])

    def test_reports_type_changes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            baseline_path = Path(temp_dir) / "baseline.csv"
            current_path = Path(temp_dir) / "current.csv"

            baseline_path.write_text("value\n1\n2\n", encoding="utf-8")
            current_path.write_text("value\nalpha\nbeta\n", encoding="utf-8")

            report = compare_profiles(profile_csv(current_path), profile_csv(baseline_path))

            self.assertEqual(report["summary"]["type_changed_column_count"], 1)
            self.assertEqual(report["type_changes"], [{"name": "value", "current_type": "text", "baseline_type": "integer"}])
            self.assertTrue(report["column_changes"][0]["delta"]["inferred_type_changed"])
            self.assertEqual(
                report["validation_issues"],
                [
                    {
                        "code": "type_change",
                        "severity": "warning",
                        "scope": "column",
                        "column": "value",
                        "current_type": "text",
                        "baseline_type": "integer",
                        "message": "Column value changed from integer to text.",
                    }
                ],
            )

    def test_writes_comparison_report_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            baseline_path = Path(temp_dir) / "baseline.csv"
            current_path = Path(temp_dir) / "current.csv"
            output_path = Path(temp_dir) / "report.json"

            baseline_path.write_text("name\nAlice\n", encoding="utf-8")
            current_path.write_text("name\nBob\n", encoding="utf-8")

            report = compare_profiles(profile_csv(current_path), profile_csv(baseline_path))

            with output_path.open("w", encoding="utf-8") as handle:
                write_json_report(report, handle)

            payload = json.loads(output_path.read_text(encoding="utf-8"))

            self.assertEqual(payload["current_path"], str(current_path))
            self.assertEqual(payload["baseline_path"], str(baseline_path))
            self.assertEqual(payload["summary"]["changed_column_count"], 1)


class CliQualityGateTests(unittest.TestCase):
    def test_quality_limits_fail_and_still_write_the_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "sample.csv"
            report_path = Path(temp_dir) / "report.json"
            csv_path.write_text(
                "id,name\n1,Ada\n1,Ada\n,Grace\n",
                encoding="utf-8",
            )
            stdout = StringIO()
            stderr = StringIO()

            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = main(
                    [
                        str(csv_path),
                        "--max-missing-values",
                        "0",
                        "--max-duplicate-rows",
                        "0",
                        "--output",
                        str(report_path),
                    ]
                )

            self.assertEqual(result, 1)
            self.assertIn("missing values: 1 exceeds maximum 0", stderr.getvalue())
            self.assertIn("duplicate rows: 1 exceeds maximum 0", stderr.getvalue())
            payload = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["row_count"], 3)

    def test_quality_limits_check_schema_drift(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            current_path = Path(temp_dir) / "current.csv"
            baseline_path = Path(temp_dir) / "baseline.csv"
            current_path.write_text("id,value,added\n1,not-number,x\n", encoding="utf-8")
            baseline_path.write_text("id,value,removed\n1,10,y\n", encoding="utf-8")
            stderr = StringIO()

            with redirect_stdout(StringIO()), redirect_stderr(stderr):
                result = main(
                    [
                        str(current_path),
                        "--compare-to",
                        str(baseline_path),
                        "--max-type-changes",
                        "0",
                        "--max-added-columns",
                        "0",
                        "--max-removed-columns",
                        "0",
                    ]
                )

            self.assertEqual(result, 1)
            self.assertIn("type changes: 1 exceeds maximum 0", stderr.getvalue())
            self.assertIn("added columns: 1 exceeds maximum 0", stderr.getvalue())
            self.assertIn("removed columns: 1 exceeds maximum 0", stderr.getvalue())

    def test_quality_issues_do_not_fail_without_limits(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "sample.csv"
            csv_path.write_text("id\n\n1\n", encoding="utf-8")

            with redirect_stdout(StringIO()):
                result = main([str(csv_path)])

            self.assertEqual(result, 0)


class DataFrameApiTests(unittest.TestCase):
    def test_profiles_pandas_style_dataframe(self) -> None:
        frame = FakePandasFrame(
            {
                "name": ["Alice", "Alice", None, "Alice"],
                "city": ["NY", "NY", "LA", "NY"],
            }
        )

        profile = profile_pandas_dataframe(frame)

        self.assertEqual(profile.path, "<pandas-dataframe>")
        self.assertEqual(profile.row_count, 4)
        self.assertEqual(profile.columns[0].inferred_type, "text")
        self.assertEqual(profile.columns[0].sample_values, ["Alice"])
        self.assertEqual(profile.columns[1].sample_values, ["NY", "LA"])
        self.assertEqual(
            [issue["code"] for issue in profile.validation_issues],
            ["missing_values", "duplicate_rows"],
        )

    def test_profiles_spark_style_dataframe_via_topandas(self) -> None:
        frame = FakeSparkFrame(
            FakePandasFrame(
                {
                    "name": ["Alice", "Alice", None, "Bob"],
                    "city": ["NY", None, "LA", "NY"],
                }
            )
        )

        profile = profile_spark_dataframe(frame)

        self.assertEqual(profile.path, "<spark-dataframe>")
        self.assertEqual(profile.row_count, 4)
        self.assertEqual(profile.columns[0].inferred_type, "text")
        self.assertEqual(profile.columns[0].unique, 2)


class GeneralDataApiTests(unittest.TestCase):
    def test_profiles_generic_record_sequences(self) -> None:
        records = [
            {"id": 1, "name": "Alice"},
            {"name": "Alice", "active": True},
            {"id": 2, "active": False},
        ]

        profile = profile_records(records, path="<records>")

        self.assertEqual(profile.path, "<records>")
        self.assertEqual(profile.row_count, 3)
        self.assertEqual([column.name for column in profile.columns], ["id", "name", "active"])
        self.assertEqual([column.inferred_type for column in profile.columns], ["integer", "text", "boolean"])
        self.assertEqual(profile.columns[2].blank, 1)
        self.assertEqual(profile.columns[2].unique, 2)

    def test_discovers_fields_incrementally_and_counts_duplicate_rows(self) -> None:
        records = iter(
            [
                {"id": 1},
                {"id": 1, "status": "new"},
                {"id": 1},
            ]
        )

        profile = profile_records(records)

        self.assertEqual(profile.row_count, 3)
        self.assertEqual([column.name for column in profile.columns], ["id", "status"])
        self.assertEqual(profile.columns[1].blank, 2)
        duplicate_issue = next(
            issue for issue in profile.validation_issues if issue["code"] == "duplicate_rows"
        )
        self.assertEqual(duplicate_issue["count"], 1)

    def test_profiles_json_lines(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            jsonl_path = Path(temp_dir) / "sample.jsonl"
            jsonl_path.write_text(
                '{"name": "Alice", "score": 1}\n\n{"name": "Bob", "score": 2}\n',
                encoding="utf-8",
            )

            profile = profile_json_lines(jsonl_path)

            self.assertEqual(profile.path, str(jsonl_path))
            self.assertEqual(profile.row_count, 2)
            self.assertEqual([column.name for column in profile.columns], ["name", "score"])
            self.assertEqual([column.inferred_type for column in profile.columns], ["text", "integer"])


class SqliteApiTests(unittest.TestCase):
    def test_profiles_sqlite_query_results(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "sample.db"
            with sqlite3.connect(database_path) as connection:
                connection.execute("CREATE TABLE customers (id INTEGER, name TEXT, active INTEGER)")
                connection.executemany(
                    "INSERT INTO customers VALUES (?, ?, ?)",
                    [(1, "Alice", 1), (2, "Bob", 2), (2, "Bob", 2)],
                )
                connection.commit()

            profile = profile_sqlite_query(database_path, "SELECT id, name, active FROM customers")

            self.assertEqual(profile.path, f"sqlite:///{database_path}")
            self.assertEqual(profile.row_count, 3)
            self.assertEqual([column.name for column in profile.columns], ["id", "name", "active"])
            self.assertEqual([column.inferred_type for column in profile.columns], ["integer", "text", "integer"])
            self.assertEqual(profile.columns[2].unique, 2)
            self.assertIn("duplicate_rows", [issue["code"] for issue in profile.validation_issues])

    def test_profiles_sqlite_table(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "sample.db"
            with sqlite3.connect(database_path) as connection:
                connection.execute("CREATE TABLE events (name TEXT, score REAL)")
                connection.executemany(
                    "INSERT INTO events VALUES (?, ?)",
                    [("Alpha", 1.5), ("Beta", 2.75)],
                )
                connection.commit()

            profile = profile_sqlite_table(database_path, "events")

            self.assertEqual(profile.row_count, 2)
            self.assertEqual([column.inferred_type for column in profile.columns], ["text", "float"])

    def test_profiles_table_names_containing_quotes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "sample.db"
            with sqlite3.connect(database_path) as connection:
                connection.execute('CREATE TABLE "odd""name" (value TEXT)')
                connection.execute('INSERT INTO "odd""name" VALUES ("works")')

            profile = profile_sqlite_table(database_path, 'odd"name')

            self.assertEqual(profile.row_count, 1)
            self.assertEqual(profile.columns[0].name, "value")
            self.assertEqual(profile.columns[0].sample_values, ["works"])


@unittest.skipUnless(importlib.util.find_spec("pandas"), "pandas is an optional dependency")
class PandasIntegrationTests(unittest.TestCase):
    def test_profiles_real_pandas_dataframe(self) -> None:
        import pandas as pd

        profile = profile_pandas_dataframe(
            pd.DataFrame({"id": [1, 2, 1], "name": ["Ada", None, "Ada"]})
        )

        self.assertEqual(profile.row_count, 3)
        self.assertEqual([column.inferred_type for column in profile.columns], ["integer", "text"])
        self.assertIn("missing_values", [issue["code"] for issue in profile.validation_issues])
        self.assertIn("duplicate_rows", [issue["code"] for issue in profile.validation_issues])


if __name__ == "__main__":
    unittest.main()