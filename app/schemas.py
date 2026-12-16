from pydantic import BaseModel, Field


class InvokeRequest(BaseModel):
    question: str = Field(min_length=1)
    lang: str = "zh"
    context: dict = Field(default_factory=dict)


class TargetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    type: str = Field(pattern="^(mock|http_api|llm_direct)$")
    base_url: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    config: dict = Field(default_factory=dict)


class ImportRequest(BaseModel):
    format: str = Field(pattern="^(jsonl|json|csv)$")
    content: str
    replace: bool = False


class RunCreate(BaseModel):
    dataset_id: int
    target_id: int
    name: str | None = None
    concurrency: int = Field(default=4, ge=1, le=32)
    timeout_s: float = Field(default=30.0, gt=0, le=300)
    retries: int = Field(default=2, ge=0, le=5)
    suites: list[str] | None = None
    limit: int | None = Field(default=None, ge=1)
    judge: bool = True


class DatasetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)
    description: str = ""
