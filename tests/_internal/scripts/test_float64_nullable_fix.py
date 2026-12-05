"""The /api/v2 Float64 / Float64OrNull schemas: mapped onto float, with null allowed where the spec says so.

scripts/generate.sh maps both schemas onto float and runs scripts/float64-nullable-fix.py, which makes each
Float64OrNull property Optional. This runs the fix over a miniature spec and a model declared exactly as the
generator emits it, then checks what the patched model accepts.
"""

import importlib.util
import math
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from pydantic import ValidationError

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "float64-nullable-fix.py"

SPEC = """\
openapi: 3.0.3
components:
  schemas:
    Float64:
      type: number
    Float64OrNull:
      type: number
      nullable: true
    SampleValues:
      type: object
      properties:
        values:
          type: array
          items:
            $ref: '#/components/schemas/Float64OrNull'
        areas:
          type: array
          items:
            $ref: '#/components/schemas/Float64OrNull'
        strict:
          type: array
          items:
            $ref: '#/components/schemas/Float64'
"""

# the declarations the generator emits for SPEC with --schema-mappings Float64=float,Float64OrNull=float
MODEL = """\
from typing import List, Optional
from pydantic import BaseModel, Field


class SampleValues(BaseModel):
    values: List[float] = Field(description="values")
    areas: Optional[List[float]] = Field(default=None, description="areas")
    strict: List[float] = Field(description="never null")
"""


@pytest.fixture
def patched(tmp_path: Path) -> ModuleType:
    spec = tmp_path / "openapi.yaml"
    spec.write_text(SPEC)
    models = tmp_path / "models"
    models.mkdir()
    (models / "sample_values.py").write_text(MODEL)
    result = subprocess.run([sys.executable, str(SCRIPT), str(spec), str(models)], capture_output=True, text=True)  # noqa: S603
    assert result.returncode == 0, result.stderr
    assert "2 Float64OrNull properties, 2 changed" in result.stdout
    module_spec = importlib.util.spec_from_file_location("sample_values", models / "sample_values.py")
    assert module_spec is not None and module_spec.loader is not None
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module


def test_float64_or_null_list_accepts_numbers_nan_infinity_and_null(patched: ModuleType) -> None:
    m = patched.SampleValues.model_validate_json(
        '{"values": [1.5, "NaN", "Infinity", "-Infinity", null], "strict": [2, "NaN"]}'
    )
    assert m.values[0] == 1.5
    assert m.values[1] is not None and math.isnan(m.values[1])
    assert m.values[2] == math.inf
    assert m.values[3] == -math.inf
    assert m.values[4] is None
    assert m.areas is None
    assert m.strict[0] == 2.0 and math.isnan(m.strict[1])


def test_optional_property_list_accepts_null_items(patched: ModuleType) -> None:
    m = patched.SampleValues.model_validate_json('{"values": [], "areas": [null, 3], "strict": []}')
    assert m.areas == [None, 3.0]


def test_plain_float64_still_refuses_null(patched: ModuleType) -> None:
    with pytest.raises(ValidationError):
        patched.SampleValues.model_validate_json('{"values": [], "strict": [null]}')


def test_fix_is_idempotent(tmp_path: Path) -> None:
    spec = tmp_path / "openapi.yaml"
    spec.write_text(SPEC)
    (tmp_path / "sample_values.py").write_text(MODEL)
    for expected in ("2 changed", "0 changed"):
        out = subprocess.run([sys.executable, str(SCRIPT), str(spec), str(tmp_path)], capture_output=True, text=True)  # noqa: S603
        assert out.returncode == 0, out.stderr
        assert expected in out.stdout
