"""Portable-schema tests: validate fixtures with the *exported JSON Schema files* using the
independent `jsonschema` library (what non-Python modules - Kotlin, TypeScript - rely on).

JSON Schema expresses structure, types, ranges, enums, patterns and required keys. Cross-field rules
(e.g. uncertainty unit == quantity unit, synthetic block iff synthetic) are enforced by the Pydantic
models and documented in docs/CONTRACTS.md; the tests below pin that division explicitly.
"""

import json
from pathlib import Path

import jsonschema
import pytest

REPO = Path(__file__).resolve().parents[2]
SCHEMAS = REPO / "schemas"
FIX = REPO / "fixtures"


def _validator(name: str) -> jsonschema.Draft202012Validator:
    files = list(SCHEMAS.glob(f"{name}.v*.schema.json"))
    assert len(files) == 1, f"expected one schema file for {name}, found {files}"
    schema = json.loads(files[0].read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def test_all_schema_files_are_valid_draft_2020_12():
    files = sorted(SCHEMAS.glob("*.schema.json"))
    assert len(files) >= 14
    for f in files:
        jsonschema.Draft202012Validator.check_schema(json.loads(f.read_text()))


def test_valid_manifest_matches_portable_schema():
    m = json.loads((FIX / "synthetic" / "valid_minimal" / "manifest.json").read_text())
    _validator("SurveyManifest").validate(m)


@pytest.mark.parametrize("case", ["mount_height_centimetres", "duplicate_survey_prefix_wrong", "path_traversal"])
def test_structural_invalid_manifests_fail_portable_schema(case):
    m = json.loads((FIX / "invalid" / "packages" / case / "manifest.json").read_text())
    with pytest.raises(jsonschema.ValidationError):
        _validator("SurveyManifest").validate(m)


def test_valid_records_match_portable_schema():
    for line in (FIX / "records" / "valid_records.jsonl").read_text().splitlines():
        rec = json.loads(line)
        _validator(rec["contract"].removeprefix("margatlas.")).validate(rec)


@pytest.mark.parametrize("name", ["invalid_missing_evidence", "invalid_latlon_order"])
def test_structural_invalid_records_fail_portable_schema(name):
    rec = json.loads((FIX / "records" / f"{name}.jsonl").read_text().splitlines()[0])
    v = _validator(rec["contract"].removeprefix("margatlas."))
    with pytest.raises(jsonschema.ValidationError):
        v.validate(rec)
