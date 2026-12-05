"""The base of every shape the Hub's API sends or takes (`app/api/spec.py` describes them to the web).

A field the Hub sends with a default is in the answer all the same: FastAPI writes every field. The description
says so (`json_schema_serialization_defaults_required`), so the web's types hold it present, not maybe missing;
what the web sends keeps its defaults optional."""

from pydantic import BaseModel, ConfigDict


class Schema(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
