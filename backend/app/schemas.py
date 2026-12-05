import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    nickname: str = Field(min_length=1, max_length=80)

    @field_validator("nickname")
    @classmethod
    def normalize_nickname(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("nickname must not be blank")
        return value

class LoginRequest(BaseModel):
    email: EmailStr
    password: str

class RefreshRequest(BaseModel):
    refresh_token: str

class LogoutRequest(BaseModel):
    refresh_token: str

class UserUpdate(BaseModel):
    nickname: str | None = Field(default=None, min_length=1, max_length=80)
    email: EmailStr | None = None

    @field_validator("nickname")
    @classmethod
    def normalize_nickname(cls, value: str) -> str:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("nickname must not be blank")
        return value

class PasswordUpdate(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)

class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    email: EmailStr
    nickname: str
    avatar_url: str | None
    created_at: datetime

class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserResponse

class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="新对话", min_length=1, max_length=200)
    mode: str = Field(default="normal", pattern="^(normal|acm_analysis|acm_solution)$")

    @field_validator("title")
    @classmethod
    def normalize_title(cls, value: str) -> str:
        title = value.strip()
        if not title:
            raise ValueError("title must not be blank")
        return title

class ConversationUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    pinned: bool | None = None

    @field_validator("title")
    @classmethod
    def normalize_title(cls, value):
        if value is None:
            return None
        title = value.strip()
        if not title:
            raise ValueError("title must not be blank")
        return title

    @model_validator(mode="after")
    def has_changes(self):
        if self.title is None and self.pinned is None:
            raise ValueError("at least one field is required")
        return self

class BulkConversationRequest(BaseModel):
    conversation_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    action: Literal["pin", "unpin", "delete"]

class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID; user_id: uuid.UUID; title: str; mode: str; pinned: bool; created_at: datetime; updated_at: datetime


class DashboardResponse(BaseModel):
    today_conversation_count: int
    recent_conversations: list[ConversationResponse]
    latest_conversation: ConversationResponse | None


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID; conversation_id: uuid.UUID; role: str; content: str; status: str; model: str | None; model_name_snapshot: str | None = None; retrieved_chunk_ids: list[uuid.UUID]
    duration_ms: int | None; problem_id: uuid.UUID | None
    mode: str; solution_language: str | None; tool_summary: dict | None = None
    created_at: datetime; position: int
class MessagePage(BaseModel):
    items: list[MessageResponse]
    has_more: bool
    next_before: int | None
class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=20000)
    mode: str = Field(default="normal", pattern="^(normal|acm_analysis|acm_solution)$")
    solution_language: str | None = Field(default=None, pattern="^(cpp|java|python)$")
    reuse_last_user: bool = False
    problem_id: uuid.UUID | None = None

    @field_validator("content")
    @classmethod
    def normalize_content(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("content must not be blank")
        return value

def _clean_text(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("value must not be blank")
    return value


def _clean_unique_strings(values: list[str]) -> list[str]:
    result = []
    for value in values:
        value = value.strip()
        if value and value not in result:
            result.append(value)
    return result


SUPPORTED_LANGUAGE_IDS = ("cpp17", "python3")
DEFAULT_JUDGE_CONFIG = "type: default\ntime: 1s\nmemory: 256m\n"


class ProblemExample(BaseModel):
    model_config = ConfigDict(extra="ignore")
    input: str = ""
    output: str = ""
    explanation: str | None = None


class ProblemFields(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    difficulty: str = Field(min_length=1, max_length=30)
    tags: list[str] = Field(default_factory=list, max_length=20)
    statement: str = Field(min_length=1, max_length=50000)
    input_description: str = Field(min_length=1, max_length=20000)
    output_description: str = Field(min_length=1, max_length=20000)
    examples: list[ProblemExample] = Field(default_factory=list, max_length=20)
    constraints: str = Field(min_length=1, max_length=20000)
    supported_languages: list[str] = Field(
        default_factory=lambda: list(SUPPORTED_LANGUAGE_IDS), max_length=10
    )
    time_limit_ms: int = Field(default=1000, ge=100, le=60000)
    memory_limit_kb: int = Field(default=262144, ge=16384, le=524288)
    judge_config: str | None = Field(default=None, max_length=65536)

    @field_validator(
        "title",
        "difficulty",
        "statement",
        "input_description",
        "output_description",
        "constraints",
    )
    @classmethod
    def normalize_problem_text(cls, value: str) -> str:
        return _clean_text(value)

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, value: list[str]) -> list[str]:
        return _clean_unique_strings(value)

    @field_validator("supported_languages")
    @classmethod
    def normalize_languages(cls, value: list[str]) -> list[str]:
        result = _clean_unique_strings(value)
        if not result:
            raise ValueError("at least one supported language is required")
        unsupported = [item for item in result if item not in SUPPORTED_LANGUAGE_IDS]
        if unsupported:
            raise ValueError(f"unsupported languages: {', '.join(unsupported)}")
        return result


class ProblemCreate(ProblemFields):
    pass


class ProblemUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    difficulty: str | None = Field(default=None, min_length=1, max_length=30)
    tags: list[str] | None = Field(default=None, max_length=20)
    statement: str | None = Field(default=None, min_length=1, max_length=50000)
    input_description: str | None = Field(default=None, min_length=1, max_length=20000)
    output_description: str | None = Field(default=None, min_length=1, max_length=20000)
    examples: list[ProblemExample] | None = Field(default=None, max_length=20)
    constraints: str | None = Field(default=None, min_length=1, max_length=20000)
    supported_languages: list[str] | None = Field(default=None, max_length=10)
    time_limit_ms: int | None = Field(default=None, ge=100, le=60000)
    memory_limit_kb: int | None = Field(default=None, ge=16384, le=524288)
    judge_config: str | None = Field(default=None, max_length=65536)

    @field_validator(
        "title",
        "difficulty",
        "statement",
        "input_description",
        "output_description",
        "constraints",
    )
    @classmethod
    def normalize_optional_problem_text(cls, value: str | None) -> str | None:
        return _clean_text(value) if value is not None else value

    @field_validator("tags")
    @classmethod
    def normalize_optional_tags(cls, value: list[str] | None) -> list[str] | None:
        return _clean_unique_strings(value) if value is not None else value

    @field_validator("supported_languages")
    @classmethod
    def normalize_optional_languages(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        result = _clean_unique_strings(value)
        if not result:
            raise ValueError("at least one supported language is required")
        unsupported = [item for item in result if item not in SUPPORTED_LANGUAGE_IDS]
        if unsupported:
            raise ValueError(f"unsupported languages: {', '.join(unsupported)}")
        return result

    @model_validator(mode="after")
    def validate_update(self):
        if not self.model_fields_set:
            raise ValueError("at least one field is required")
        return self


class FileSummary(BaseModel):
    count: int = 0
    size_bytes: int = 0


class ProblemSummary(BaseModel):
    id: uuid.UUID
    display_id: int | None
    source_type: str
    slug: str
    title: str
    difficulty: str
    tags: list[str]
    supported_languages: list[str]
    time_limit_ms: int
    memory_limit_kb: int
    testdata_status: str = "unknown"
    solved: bool = False
    n_submit: int = 0
    n_accept: int = 0
    updated_at: datetime


class ProblemDetail(ProblemSummary):
    statement: str
    input_description: str
    output_description: str
    examples: list[ProblemExample]
    constraints: str
    checker_type: str
    judge_config: str
    files_summary: dict[str, FileSummary] = Field(default_factory=dict)
    testdata_verified_at: datetime | None = None
    testdata_verification_method: str | None = None
    testdata_error: str | None = None
    created_at: datetime


ProblemResponse = ProblemDetail


class ProblemShareCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    include_testdata: bool = True
    expires_in_days: int | None = Field(default=30, ge=1, le=3650)


class ProblemShareResponse(BaseModel):
    id: uuid.UUID
    code: str
    display_code: str
    include_testdata: bool
    testdata_size_bytes: int
    import_count: int = 0
    created_at: datetime
    expires_at: datetime | None


class ProblemSharePreview(BaseModel):
    code: str
    title: str
    difficulty: str
    tags: list[str]
    statement_excerpt: str
    include_testdata: bool
    testdata_count: int
    testdata_size_bytes: int
    testdata_status: str
    created_at: datetime
    expires_at: datetime | None


class ProblemPage(BaseModel):
    items: list[ProblemSummary]
    page: int
    page_size: int
    total: int


class ProblemFacets(BaseModel):
    difficulties: list[str]
    tags: list[str]


FileKind = Literal["testdata", "additional"]


class ProblemFileMeta(BaseModel):
    name: str
    kind: str
    size_bytes: int
    sha256: str
    content_type: str
    updated_at: datetime
    synthetic: bool = False


class ProblemFileList(BaseModel):
    items: list[ProblemFileMeta]
    total_size_bytes: int


class ProblemFileRename(BaseModel):
    new_name: str = Field(min_length=1, max_length=255)


class ProblemFileText(BaseModel):
    content: str = Field(max_length=65536)


class ZipImportResult(BaseModel):
    imported: list[str] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class JudgeConfigResponse(BaseModel):
    yaml: str
    parsed: dict
    warnings: list[str] = Field(default_factory=list)


class JudgeConfigUpdate(BaseModel):
    yaml: str = Field(max_length=65536)


class SubmissionCreate(BaseModel):
    problem_id: str = Field(min_length=1, max_length=40)
    language: str = Field(pattern="^(cpp17|python3)$")
    code: str = Field(min_length=1, max_length=65536)


class SubmissionRun(SubmissionCreate):
    input: str = Field(default="", max_length=65536)


class SubmissionCreated(BaseModel):
    id: uuid.UUID
    status: int = 0


class SubmissionSummary(BaseModel):
    id: uuid.UUID
    problem_id: uuid.UUID
    problem_display_id: int | None
    problem_title: str
    language: str
    status: int
    score: int
    time_ms: int
    memory_kb: int
    type: str
    created_at: datetime
    judged_at: datetime | None


class SubmissionCaseResponse(BaseModel):
    case_no: int
    subtask_id: int | None
    status: int
    score: int
    time_ms: int
    memory_kb: int
    message: str | None


class SubmissionDetail(SubmissionSummary):
    code: str
    compile_output: str | None
    stdout: str | None = None
    stderr: str | None = None
    message: str | None
    rejudge_count: int
    cases: list[SubmissionCaseResponse] = Field(default_factory=list)


class SubmissionPage(BaseModel):
    items: list[SubmissionSummary]
    page: int
    page_size: int
    total: int


class CaseStat(BaseModel):
    case_no: int
    total: int
    passed: int


class ProblemStatistics(BaseModel):
    total_submissions: int
    accepted_submissions: int
    acceptance_rate: float
    status_counts: dict[str, int]
    case_stats: list[CaseStat]
    avg_time_ms: float
    max_time_ms: int
    avg_memory_kb: float
    max_memory_kb: int
    language_counts: dict[str, int]
    recent: list[SubmissionSummary]


class LanguageInfo(BaseModel):
    id: str
    name: str
    version: str
    source_file: str
    time_rate: float
    memory_rate: float


class ProblemCopyResult(ProblemDetail):
    pass

class RetryRequest(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=20000)

    @field_validator("content")
    @classmethod
    def normalize_content(cls, value):
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("content must not be blank")
        return stripped


KnowledgeKind = Literal["material", "code"]


class DocumentVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    document_id: uuid.UUID
    version_no: int
    original_filename: str
    mime_type: str
    extension: str
    size_bytes: int
    sha256: str
    status: str
    error_code: str | None
    error_message: str | None
    created_at: datetime
    indexed_at: datetime | None
    storage_deleted_at: datetime | None = None
    content_deleted_at: datetime | None = None
    cleanup_pending: bool = False


class DocumentJobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    document_version_id: uuid.UUID
    status: str
    stage: str
    attempts: int
    total_chunks: int = 0
    completed_chunks: int = 0
    available_at: datetime
    error_code: str | None = None
    error_message: str | None = None
    finished_at: datetime | None = None
    acknowledged_at: datetime | None = None


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    user_id: uuid.UUID
    kind: str = "material"
    title: str
    created_at: datetime
    updated_at: datetime
    latest_version: DocumentVersionResponse | None = None
    active_version: DocumentVersionResponse | None = None
    operation: DocumentJobResponse | None = None
    cleanup_status: str | None = None
    cleanup_error: str | None = None
    deleted_at: datetime | None = None


class DocumentPreviewResponse(BaseModel):
    document: DocumentResponse
    version: DocumentVersionResponse
    text: str


class DocumentKindUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: KnowledgeKind


class SourceQuote(BaseModel):
    chunk_id: uuid.UUID | None
    message_id: uuid.UUID
    quote: str


class SourceDocument(BaseModel):
    document_id: uuid.UUID
    kind: str
    title: str
    filename: str | None
    cited: bool
    hits: int
    last_used_at: datetime
    deleted: bool = False
    quotes: list[SourceQuote] = Field(default_factory=list)


class TemporaryFileSummary(BaseModel):
    id: str
    original_filename: str | None = None
    title: str | None = None
    status: str | None = None


class SessionSourcesResponse(BaseModel):
    documents: list[SourceDocument]
    temporary_files: list[TemporaryFileSummary]


class CitationSourceResponse(BaseModel):
    source_deleted: bool = False
    id: uuid.UUID
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    original_filename: str
    kind: str
    quote: str
    score: float
    rank: int
    locator: dict
    citation_marker: str


class DocumentUploadPolicyResponse(BaseModel):
    extensions: list[str]
    max_size_bytes: int
    format_description: str


ModelKind = Literal["chat", "embedding", "reranker"]


class ModelConfigCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: ModelKind
    name: str = Field(min_length=1, max_length=100)
    base_url: str = Field(min_length=1, max_length=500)
    model_name: str = Field(min_length=1, max_length=200)
    api_key: str = Field(min_length=1, max_length=500)
    context_window_tokens: int | None = Field(default=None, ge=256, le=2_000_000)

    @field_validator("name", "base_url", "model_name", "api_key")
    @classmethod
    def normalize_config_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value

    @model_validator(mode="after")
    def validate_context_window(self):
        if self.kind != "chat" and self.context_window_tokens is not None:
            raise ValueError("context_window_tokens is only available for chat models")
        return self


class ModelConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str | None = Field(default=None, min_length=1, max_length=500)
    model_name: str | None = Field(default=None, min_length=1, max_length=200)
    api_key: str | None = Field(default=None, min_length=1, max_length=500)
    context_window_tokens: int | None = Field(default=None, ge=256, le=2_000_000)

    @field_validator("name", "base_url", "model_name", "api_key")
    @classmethod
    def normalize_optional_config_text(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value

    @model_validator(mode="after")
    def has_changes(self):
        if not self.model_fields_set:
            raise ValueError("at least one field is required")
        return self


class ModelConfigResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    kind: str
    name: str
    base_url: str
    model_name: str
    context_window_tokens: int | None = None
    enabled: bool = False
    status: str = "unverified"
    verification_error: str | None = None
    usability_status: str = "unverified"
    usability_error: str | None = None
    usability_tested_at: datetime | None = None
    tool_capability: str = "unknown"
    tool_probe_error: str | None = None
    tool_tested_at: datetime | None = None
    last_tested_at: datetime | None = None
    has_api_key: bool = False
    created_at: datetime
    updated_at: datetime


class RemoteModelsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: str = Field(min_length=1, max_length=500)
    api_key: str = Field(min_length=1, max_length=500)

    @field_validator("base_url", "api_key")
    @classmethod
    def normalize_remote_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value


class RemoteModelsResponse(BaseModel):
    items: list[str] = Field(default_factory=list)
    error: str | None = None
