from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


Identifier = Annotated[str, Field(min_length=1, max_length=100)]
Evidence = Annotated[str, Field(max_length=4096)]
Status = Literal["passed", "failed", "error", "skipped", "blocked"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Environment(Input):
    name: str = Field(min_length=1, max_length=64)
    container: str | None = Field(default=None, min_length=1, max_length=100)
    target_url: str | None = Field(default=None, max_length=2048)

    @model_validator(mode="after")
    def check_url(self):
        from urllib.parse import urlsplit

        if self.target_url:
            address = urlsplit(self.target_url)
            if address.scheme not in {"http", "https"} or not address.hostname or address.username or address.password or address.query or address.fragment:
                raise ValueError("target_url必须是不含凭据和查询参数的HTTP(S)地址")
        return self


class UpgradeCheck(Input):
    check_id: Identifier
    status: Literal["passed", "failed", "error"]
    evidence: Evidence


class Upgrade(Input):
    required: bool
    from_version: str | None = Field(max_length=100)
    expected_version: Identifier
    actual_version: str | None = Field(max_length=100)
    status: Literal["passed", "failed", "error", "not_required"]
    checks: list[UpgradeCheck] = Field(max_length=100)

    @model_validator(mode="after")
    def check_upgrade(self):
        if self.required == (self.status == "not_required"):
            raise ValueError("升级状态与required不一致")
        if len({item.check_id for item in self.checks}) != len(self.checks):
            raise ValueError("升级检查ID重复")
        if self.status in {"passed", "not_required"} and (self.actual_version != self.expected_version or any(item.status != "passed" for item in self.checks)):
            raise ValueError("升级通过必须有一致的实际版本和通过的检查结果")
        return self


class Stage(Input):
    stage_id: Identifier
    title: str = Field(min_length=1, max_length=200)
    status: Status
    exit_code: int | None

    @model_validator(mode="after")
    def check_exit(self):
        if self.status == "passed" and self.exit_code not in (0, None):
            raise ValueError("非零退出码不能标记为通过")
        return self


class Case(Input):
    case_id: Identifier
    stage_id: Identifier
    status: Status
    duration_ms: int | None = Field(ge=0)
    evidence: Evidence
    artifact_refs: list[Identifier] = Field(max_length=20)


class Artifact(Input):
    key: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")
    filename: str = Field(min_length=1, max_length=200)
    kind: Literal["full_report", "stage_report", "junit", "evidence", "log", "screenshot"]

    @model_validator(mode="after")
    def check_filename(self):
        if self.filename in {".", ".."} or any(character in '/\\:<>"|?*' or ord(character) < 32 or 127 <= ord(character) <= 159 for character in self.filename):
            raise ValueError("附件必须是合法文件名，不能包含路径或控制字符")
        return self


class ReportManifest(Input):
    schema_version: Literal[1]
    run_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    title: str = Field(min_length=1, max_length=200)
    target_version: Identifier
    environment: Environment
    started_at: AwareDatetime
    finished_at: AwareDatetime
    expected_case_count: int = Field(ge=1, le=2000)
    upgrade: Upgrade | None
    stages: list[Stage] = Field(min_length=1, max_length=100)
    cases: list[Case] = Field(max_length=2000)
    artifacts: list[Artifact] = Field(max_length=20)

    @model_validator(mode="after")
    def check_references(self):
        if self.finished_at < self.started_at:
            raise ValueError("结束时间不能早于开始时间")
        if len(self.cases) > self.expected_case_count:
            raise ValueError("实际用例数量超过计划数量")
        for values in ([item.case_id for item in self.cases], [item.stage_id for item in self.stages], [item.key for item in self.artifacts], [item.filename for item in self.artifacts]):
            if len(values) != len(set(values)):
                raise ValueError("用例、阶段及附件标识不能重复")
        stages = {item.stage_id for item in self.stages}
        artifacts = {item.key for item in self.artifacts}
        if any(item.stage_id not in stages or not set(item.artifact_refs).issubset(artifacts) for item in self.cases):
            raise ValueError("用例引用了不存在的阶段或附件")
        if self.upgrade and self.upgrade.expected_version != self.target_version:
            raise ValueError("升级预期版本与目标版本不一致")
        return self
