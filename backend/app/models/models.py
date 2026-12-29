from sqlalchemy import Column, String, Boolean, DateTime, Text, Enum, JSON, Integer, Float, Index, UniqueConstraint, CheckConstraint, func, text
from sqlalchemy.dialects.postgresql import UUID, ARRAY, JSONB
import uuid
from datetime import datetime, timezone
from app.models.base import Base
import enum
from sqlalchemy.orm import relationship, validates
from app.models.tenant_models import TenantScopedMixin
from app.models.tenant_constraints import TenantForeignKeyConstraint


_JSONB = JSON().with_variant(JSONB(), "postgresql")


def _tenant_identity(table_name):
    return UniqueConstraint(
        "tenant_id", "id", name=f"uq_{table_name}_tenant_id_id"
    )


def _tenant_reference(
    table_name,
    column_name,
    target_table,
    ondelete=None,
    postgresql_set_null_columns=(),
):
    return TenantForeignKeyConstraint(
        ["tenant_id", column_name],
        [f"{target_table}.tenant_id", f"{target_table}.id"],
        name=f"fk_{table_name}_{column_name}_tenant",
        ondelete=ondelete,
        postgresql_set_null_columns=postgresql_set_null_columns,
    )

class UserRole(str, enum.Enum):
    ADMIN = "admin"
    HR = "hr"
    INTERVIEWER = "interviewer"

class User(TenantScopedMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_users_tenant_id_id"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email = Column(String, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    full_name = Column(String)
    role = Column(Enum(UserRole), default=UserRole.HR)
    is_active = Column(Boolean, default=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    deleted_email = Column(String, nullable=True)
    credential_version = Column(Integer, nullable=False, default=1, server_default="1")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    @validates("email")
    def normalize_email(self, _key, value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("email is required")
        return value.strip().lower()


Index(
    "uq_users_tenant_lower_email",
    User.tenant_id,
    func.lower(User.email),
    unique=True,
)

class PositionStatus(str, enum.Enum):
    OPEN = "open"
    CLOSED = "closed"
    PUBLISHED = "published"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class PositionEventType(str, enum.Enum):
    INITIAL_STATUS = "initial_status"
    STATUS_BASELINE = "status_baseline"
    STATUS_CHANGED = "status_changed"
    INITIAL_OWNER = "initial_owner"
    OWNER_CHANGED = "owner_changed"
    SOFT_DELETED = "soft_deleted"
    RESTORED = "restored"

class PositionCategory(str, enum.Enum):
    UNCATEGORIZED = "uncategorized"
    CAMPUS = "campus"
    DOMESTIC_FUNCTIONAL = "domestic_functional"
    DOMESTIC_RD = "domestic_rd"
    OVERSEAS = "overseas"
    EXECUTIVE_EXPERT = "executive_expert"

class PositionType(str, enum.Enum):
    FULL_TIME = "full_time"
    PART_TIME = "part_time"
    CONTRACT = "contract"
    INTERNSHIP = "internship"

class Position(TenantScopedMixin, Base):
    __tablename__ = "positions"
    __table_args__ = (
        _tenant_identity("positions"),
        _tenant_reference("positions", "hiring_manager_id", "users"),
        _tenant_reference(
            "positions",
            "deleted_by",
            "users",
            ondelete="SET NULL",
            postgresql_set_null_columns=("deleted_by",),
        ),
        CheckConstraint("priority BETWEEN 1 AND 5", name="ck_positions_priority_range"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=False)
    requirements = Column(Text)
    salary_range = Column(String)
    location = Column(String)
    department = Column(String)
    status = Column(Enum(PositionStatus), default=PositionStatus.OPEN)
    priority = Column(Integer, nullable=False, default=3, server_default="3")
    category = Column(
        Enum(PositionCategory),
        nullable=False,
        default=PositionCategory.UNCATEGORIZED,
        server_default=PositionCategory.UNCATEGORIZED.name,
    )
    position_type = Column(Enum(PositionType), default=PositionType.FULL_TIME)
    headcount = Column(Integer, default=1)
    hiring_manager_id = Column(UUID(as_uuid=True), nullable=True)
    hiring_manager_history = Column(JSON, nullable=False, default=list)
    deleted_at = Column(DateTime(timezone=True), nullable=True, index=True)
    deleted_by = Column(UUID(as_uuid=True), nullable=True)
    delete_reason = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    hiring_manager = relationship("User", foreign_keys=[hiring_manager_id])
    deleted_by_user = relationship("User", foreign_keys=[deleted_by])


class PositionEvent(TenantScopedMixin, Base):
    __tablename__ = "position_events"
    __table_args__ = (
        _tenant_identity("position_events"),
        _tenant_reference("position_events", "position_id", "positions"),
        _tenant_reference(
            "position_events",
            "actor_id",
            "users",
            ondelete="SET NULL",
            postgresql_set_null_columns=("actor_id",),
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    position_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    event_type = Column(Enum(PositionEventType), nullable=False, index=True)
    old_value = Column(String, nullable=True)
    new_value = Column(String, nullable=True)
    actor_id = Column(UUID(as_uuid=True), nullable=True)
    actor_name = Column(String, nullable=True)
    reason = Column(Text, nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), index=True)
    event_metadata = Column(JSON, nullable=False, default=dict)

    position = relationship("Position", foreign_keys=[position_id])
    actor = relationship("User", foreign_keys=[actor_id])

class QuestionCategory(str, enum.Enum):
    TECHNICAL = "technical"
    MANAGEMENT = "management"
    HR = "hr"
    OTHER = "other"

class QuestionDifficulty(str, enum.Enum):
    JUNIOR = "junior"
    INTERMEDIATE = "intermediate"
    SENIOR = "senior"

class QuestionBank(TenantScopedMixin, Base):
    __tablename__ = "question_banks"
    __table_args__ = (
        _tenant_identity("question_banks"),
        _tenant_reference("question_banks", "source_file_id", "stored_files"),
        _tenant_reference("question_banks", "position_id", "positions"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String, nullable=False)
    category = Column(Enum(QuestionCategory), default=QuestionCategory.TECHNICAL)
    difficulty = Column(Enum(QuestionDifficulty), default=QuestionDifficulty.INTERMEDIATE)
    tags = Column(ARRAY(String))
    questions = Column(JSON)
    source_file = Column(String)
    source_file_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    position_id = Column(UUID(as_uuid=True))
    created_at = Column(DateTime, default=datetime.utcnow)
    
    position = relationship("Position")

class ScreeningResult(str, enum.Enum):
    PENDING = "pending"
    PASSED = "passed"
    REJECTED = "rejected"
    WAITLIST = "waitlist"

class ResumeStatus(str, enum.Enum):
    PENDING_SCREENING = "pending_screening"
    PENDING_REVIEW = "pending_review"
    PENDING_DEPT_REVIEW = "pending_dept_review"  # 待用人部门初评
    PENDING_HR_DECISION = "pending_hr_decision"  # 待HR综合决策
    AUTO_REJECTED_PENDING_REVIEW = "auto_rejected_pending_review"  # AI建议淘汰，待人工确认
    PENDING_INTERVIEW = "pending_interview"
    INTERVIEW_SCHEDULED = "interview_scheduled"
    INTERVIEW_IN_PROGRESS = "interview_in_progress"
    PENDING_INTERVIEW_RESULT = "pending_interview_result"
    PENDING_NEXT_INTERVIEW = "pending_next_interview"
    INTERVIEW_PASSED = "interview_passed"  # Initial interview passed
    INTERVIEW_FAILED = "interview_failed"
    OFFER_PENDING = "offer_pending"
    OFFER_ACCEPTED = "offer_accepted"
    OFFER_REJECTED = "offer_rejected"
    ONBOARDING = "onboarding"  # Deprecated; retained for enum compatibility only.
    COMPLETED = "completed"
    DEPARTED = "departed"
    REJECTED = "rejected"
    WAITLIST = "waitlist"  # 备选

class RejectReasonCategory(str, enum.Enum):
    SKILLS_MISMATCH = "skills_mismatch"  # 技能不符合
    EXPERIENCE_INSUFFICIENT = "experience_insufficient"  # 经验不足
    EDUCATION_MISMATCH = "education_mismatch"  # 学历不符
    SALARY_EXPECTATION = "salary_expectation"  # 薪资期望不符
    CULTURE_FIT = "culture_fit"  # 文化匹配度低
    CANDIDATE_WITHDRAW = "candidate_withdraw"  # 候选人放弃
    OTHER = "other"  # 其他原因

class Resume(TenantScopedMixin, Base):
    __tablename__ = "resumes"
    __table_args__ = (
        _tenant_identity("resumes"),
        _tenant_reference("resumes", "position_id", "positions"),
        _tenant_reference("resumes", "file_id", "stored_files"),
        _tenant_reference(
            "resumes",
            "rejected_by",
            "users",
            ondelete="SET NULL",
            postgresql_set_null_columns=("rejected_by",),
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    candidate_name = Column(String)
    contact = Column(String)
    email = Column(String, index=True)  # 添加索引用于查重
    position_id = Column(UUID(as_uuid=True))
    file_path = Column(String)
    file_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    raw_text = Column(Text)
    resume_markdown = Column(Text)
    parsed_data = Column(JSON)
    match_score = Column(Integer)
    parse_status = Column(
        String,
        default="processing",
        server_default="processing",
        nullable=False,
    )
    parse_error = Column(Text)
    parsed_at = Column(DateTime)
    screening_result = Column(Enum(ScreeningResult), default=ScreeningResult.PENDING)
    manual_screening_decision = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    ai_review = Column(Text)
    hr_review = Column(Text)
    status = Column(Enum(ResumeStatus), default=ResumeStatus.PENDING_SCREENING)
    stage = Column(String, default="new")  # For Kanban: new, screening, interview, offer, hired, rejected
    # 其他岗位匹配信息（用于候选人更适合其他岗位的情况）
    other_position_matches = Column(JSON, nullable=True)
    # 淘汰相关字段
    reject_reason_category = Column(Enum(RejectReasonCategory, values_callable=lambda obj: [e.value for e in obj]), nullable=True)
    reject_reason_detail = Column(Text, nullable=True)
    rejected_at = Column(DateTime, nullable=True)
    rejected_by = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    position = relationship("Position")
    rejector = relationship("User", foreign_keys=[rejected_by])
    department_reviews = relationship(
        "DepartmentReview",
        back_populates="resume",
        foreign_keys="DepartmentReview.resume_id",
    )

class ReviewRecommendation(str, enum.Enum):
    RECOMMEND = "recommend"  # 推荐
    NOT_RECOMMEND = "not_recommend"  # 不推荐
    PENDING = "pending"  # 待定

class DepartmentReview(TenantScopedMixin, Base):
    """用人部门评审记录"""
    __tablename__ = "department_reviews"
    __table_args__ = (
        _tenant_identity("department_reviews"),
        _tenant_reference(
            "department_reviews", "resume_id", "resumes", ondelete="CASCADE"
        ),
        _tenant_reference(
            "department_reviews", "reviewer_id", "users", ondelete="CASCADE"
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    reviewer_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    reviewed_position_id = Column(UUID(as_uuid=True), nullable=True)
    reviewed_position_title = Column(String, nullable=True)
    technical_score = Column(Integer)  # 技术评分 1-10
    experience_score = Column(Integer)  # 经验评分 1-10
    overall_score = Column(Integer)  # 综合评分 1-10
    recommendation = Column(
        Enum(
            ReviewRecommendation,
            values_callable=lambda enum_type: [e.value for e in enum_type],
        ),
        nullable=True,
    )
    comment = Column(Text)  # 详细评价
    is_completed = Column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )  # 是否已完成评审
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    completed_at = Column(DateTime, nullable=True)
    last_reminded_at = Column(DateTime, nullable=True)

    resume = relationship(
        "Resume", back_populates="department_reviews", foreign_keys=[resume_id]
    )
    reviewer = relationship("User", foreign_keys=[reviewer_id])

class InterviewResult(str, enum.Enum):
    PENDING = "pending"
    PASSED = "passed"
    REJECTED = "rejected"
    WAITLIST = "waitlist"
    HIRED = "hired"  # 录用
    NEXT_ROUND = "next_round"  # 进入下一轮

class InterviewStatus(str, enum.Enum):
    SCHEDULED = "scheduled"
    IN_PROGRESS = "in_progress"
    ANALYZING = "analyzing"
    COMPLETED = "completed"
    CANCELLED = "cancelled"

class Interview(TenantScopedMixin, Base):
    __tablename__ = "interviews"
    __table_args__ = (
        _tenant_identity("interviews"),
        _tenant_reference("interviews", "resume_id", "resumes"),
        _tenant_reference("interviews", "position_id", "positions"),
        _tenant_reference("interviews", "interviewer_id", "users"),
        _tenant_reference("interviews", "recording_owner_id", "users"),
        _tenant_reference("interviews", "final_decision_by", "users"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id = Column(UUID(as_uuid=True))
    position_id = Column(UUID(as_uuid=True))
    interviewer_id = Column(UUID(as_uuid=True), nullable=True) # Link to User
    interviewer = Column(String) # Keep for backward compatibility or display name
    round = Column(Integer, default=1) # Interview round
    interview_time = Column(DateTime(timezone=True))
    interview_end_time = Column(DateTime(timezone=True), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True) # 面试实际开始时间
    interview_type = Column(String, default="onsite")  # onsite, video, phone - 面试形式
    interview_category = Column(String, default="technical")  # hr, technical, manager, ceo, comprehensive - 面试类型
    interview_location = Column(String, nullable=True)  # 面试地点
    meeting_link = Column(String, nullable=True)  # 会议链接
    questions = Column(JSON)
    scores = Column(JSON)
    comments = Column(JSON)
    total_score = Column(Integer)
    panel_members = Column(JSON) # List of user IDs for the panel
    audio_records = Column(JSON) # Audio file paths per question (aggregated or primary)
    transcripts = Column(JSON) # Transcribed text per question (aggregated or primary)
    result = Column(Enum(InterviewResult, values_callable=lambda obj: [e.value for e in obj]), default=InterviewResult.PENDING)
    evaluation = Column(Text)
    suggestion = Column(Text)
    status = Column(Enum(InterviewStatus, values_callable=lambda obj: [e.value for e in obj]), default=InterviewStatus.SCHEDULED)
    # The interview lifecycle, recording lifecycle, AI analysis, and final
    # decision deliberately evolve independently. ``status`` remains for
    # compatibility with older clients while new code uses these fields.
    lifecycle_state = Column(String, nullable=False, default="scheduled")
    ended_at = Column(DateTime(timezone=True), nullable=True)
    end_reason = Column(Text, nullable=True)
    recording_session_id = Column(UUID(as_uuid=True), nullable=True)
    recording_owner_id = Column(UUID(as_uuid=True), nullable=True)
    recording_state = Column(String, nullable=False, default="idle")
    recording_reservation_expires_at = Column(DateTime(timezone=True), nullable=True)
    recording_heartbeat_at = Column(DateTime(timezone=True), nullable=True)
    recording_chunks = Column(_JSONB, nullable=False, default=list)
    recording_delete_after = Column(DateTime(timezone=True), nullable=True)
    ai_analysis_status = Column(String, nullable=False, default="pending")
    ai_analysis = Column(_JSONB, nullable=True)
    ai_analysis_error = Column(Text, nullable=True)
    ai_analysis_version = Column(Integer, nullable=False, default=0)
    ai_analysis_started_at = Column(DateTime(timezone=True), nullable=True)
    ai_analysis_completed_at = Column(DateTime(timezone=True), nullable=True)
    asr_job_id = Column(String, nullable=True)
    asr_job_status = Column(String, nullable=False, default="pending")
    asr_job_attempts = Column(Integer, nullable=False, default=0)
    asr_job_next_poll_at = Column(DateTime(timezone=True), nullable=True)
    asr_job_history = Column(_JSONB, nullable=False, default=list)
    asr_job_delete_pending = Column(Boolean, nullable=False, default=False)
    final_decision_by = Column(UUID(as_uuid=True), nullable=True)
    final_decision_at = Column(DateTime(timezone=True), nullable=True)
    decision_history = Column(_JSONB, nullable=False, default=list)
    cancel_reason = Column(Text, nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)
    notes_revealed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    resume = relationship("Resume", foreign_keys=[resume_id])
    position = relationship("Position", foreign_keys=[position_id])
    interviewer_user = relationship("User", foreign_keys=[interviewer_id])
    recording_owner_user = relationship("User", foreign_keys=[recording_owner_id])
    final_decision_user = relationship("User", foreign_keys=[final_decision_by])
    panels = relationship(
        "InterviewPanel",
        back_populates="interview",
        foreign_keys="InterviewPanel.interview_id",
    )

class InterviewPanel(TenantScopedMixin, Base):
    __tablename__ = "interview_panels"
    __table_args__ = (
        _tenant_identity("interview_panels"),
        _tenant_reference("interview_panels", "interview_id", "interviews"),
        _tenant_reference("interview_panels", "interviewer_id", "users"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    interview_id = Column(UUID(as_uuid=True))
    interviewer_id = Column(UUID(as_uuid=True))
    scores = Column(JSON) # Individual scores
    comments = Column(JSON) # Individual comments
    audio_records = Column(JSON) # Audio file paths per question
    transcripts = Column(JSON) # Transcribed text per question
    total_score = Column(Integer)
    is_submitted = Column(Boolean, default=False)
    live_notes = Column(Text, nullable=True)
    note_supplements = Column(_JSONB, nullable=False, default=list)
    notes_frozen_at = Column(DateTime(timezone=True), nullable=True)
    human_scores = Column(_JSONB, nullable=True)
    human_comments = Column(Text, nullable=True)
    human_recommendation = Column(String, nullable=True)
    human_review_submitted_at = Column(DateTime(timezone=True), nullable=True)
    human_review_updated_at = Column(DateTime(timezone=True), nullable=True)
    human_review_reminder_sent_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    interview = relationship(
        "Interview", back_populates="panels", foreign_keys=[interview_id]
    )
    interviewer_user = relationship("User", foreign_keys=[interviewer_id])

    @property
    def interviewer_name(self):
        user = self.interviewer_user
        if user is None:
            return str(self.interviewer_id)
        return user.full_name or user.email or str(self.interviewer_id)

class OfferStatus(str, enum.Enum):
    DRAFT = "draft"
    PENDING = "pending"
    SENT = "sent"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    EXPIRED = "expired"
    WITHDRAWN = "withdrawn"
    DEPARTED = "departed"

class Offer(TenantScopedMixin, Base):
    __tablename__ = "offers"
    __table_args__ = (
        _tenant_identity("offers"),
        _tenant_reference("offers", "resume_id", "resumes"),
        _tenant_reference("offers", "position_id", "positions"),
        _tenant_reference("offers", "created_by", "users"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id = Column(UUID(as_uuid=True), nullable=False)
    position_id = Column(UUID(as_uuid=True), nullable=False)
    candidate_name = Column(String, nullable=False)
    candidate_email = Column(String, nullable=False)
    
    salary_monthly = Column(Float)
    salary_annual = Column(Float)
    salary_structure = Column(Text)
    
    position_title = Column(String, nullable=False)
    department = Column(String)
    report_to = Column(String)
    
    work_location = Column(String)
    work_hours = Column(String)
    
    onboard_date = Column(DateTime)
    probation_months = Column(Integer, default=3)
    
    benefits = Column(Text)
    bonus = Column(Text)
    
    special_terms = Column(Text)
    notes = Column(Text)
    
    valid_until = Column(DateTime)
    status = Column(Enum(OfferStatus), default=OfferStatus.DRAFT)
    token = Column(String, unique=True, nullable=True)
    
    sent_at = Column(DateTime)
    accepted_at = Column(DateTime)
    actual_onboarded_at = Column(DateTime(timezone=True), nullable=True)
    onboarding_recorded_at = Column(DateTime(timezone=True), nullable=True)
    onboarding_confirmed_by = Column(UUID(as_uuid=True), nullable=True)
    departed_at = Column(DateTime(timezone=True), nullable=True)
    departure_recorded_by = Column(UUID(as_uuid=True), nullable=True)
    departure_reason = Column(Text, nullable=True)
    departure_released_hc = Column(Boolean, nullable=True)
    rejected_at = Column(DateTime)
    rejected_reason = Column(Text)
    
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    created_by = Column(UUID(as_uuid=True))
    
    resume = relationship("Resume", foreign_keys=[resume_id])
    position = relationship("Position", foreign_keys=[position_id])
    creator = relationship("User", foreign_keys=[created_by])


class RecruitmentPerformanceConfig(TenantScopedMixin, Base):
    __tablename__ = "recruitment_performance_configs"
    __table_args__ = (
        _tenant_identity("recruitment_performance_configs"),
        UniqueConstraint("tenant_id", "effective_year", "effective_quarter", "version", name="uq_recruitment_performance_config_period_version"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    effective_year = Column(Integer, nullable=False)
    effective_quarter = Column(Integer, nullable=False)
    version = Column(Integer, nullable=False, default=1)
    target_days = Column(JSON, nullable=False, default=dict)
    time_coefficients = Column(JSON, nullable=False, default=dict)
    result_coefficients = Column(JSON, nullable=False, default=dict)
    status = Column(String, nullable=False, default="published")
    created_by = Column(UUID(as_uuid=True), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))


class RecruitmentHcSlot(TenantScopedMixin, Base):
    __tablename__ = "recruitment_hc_slots"
    __table_args__ = (
        _tenant_identity("recruitment_hc_slots"),
        _tenant_reference("recruitment_hc_slots", "position_id", "positions", ondelete="CASCADE"),
        UniqueConstraint(
            "tenant_id",
            "position_id",
            "slot_number",
            "recruitment_round",
            name="uq_recruitment_hc_slot_round",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    position_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    slot_number = Column(Integer, nullable=False)
    status = Column(String, nullable=False, default="active")
    assigned_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    round_started_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    accepted_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    candidate_resume_id = Column(UUID(as_uuid=True), nullable=True)
    recruitment_round = Column(Integer, nullable=False, default=1)
    status_reason = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    position = relationship("Position", foreign_keys=[position_id])


class RecruitmentPause(TenantScopedMixin, Base):
    __tablename__ = "recruitment_pauses"
    __table_args__ = (
        _tenant_identity("recruitment_pauses"),
        _tenant_reference("recruitment_pauses", "slot_id", "recruitment_hc_slots", ondelete="CASCADE"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    slot_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    requested_by = Column(UUID(as_uuid=True), nullable=True)
    approved_by = Column(UUID(as_uuid=True), nullable=True)
    start_at = Column(DateTime(timezone=True), nullable=False)
    end_at = Column(DateTime(timezone=True), nullable=True)
    reason = Column(Text, nullable=False)
    status = Column(String, nullable=False, default="pending")
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    decided_at = Column(DateTime(timezone=True), nullable=True)

    slot = relationship("RecruitmentHcSlot", foreign_keys=[slot_id])


class ResumeStatusEvent(TenantScopedMixin, Base):
    __tablename__ = "resume_status_events"
    __table_args__ = (
        _tenant_identity("resume_status_events"),
        _tenant_reference("resume_status_events", "resume_id", "resumes", ondelete="CASCADE"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    old_status = Column(String, nullable=True)
    new_status = Column(String, nullable=False)
    source = Column(String, nullable=False)
    source_id = Column(UUID(as_uuid=True), nullable=True)
    actor_id = Column(UUID(as_uuid=True), nullable=True)
    reason = Column(Text, nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), index=True)


class RecruitmentSettlement(TenantScopedMixin, Base):
    __tablename__ = "recruitment_settlements"
    __table_args__ = (
        _tenant_identity("recruitment_settlements"),
        UniqueConstraint("tenant_id", "period", "version", name="uq_recruitment_settlement_version"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    period = Column(String, nullable=False, index=True)
    version = Column(Integer, nullable=False, default=1)
    status = Column(String, nullable=False, default="settled")
    snapshot = Column(JSON, nullable=False)
    reason = Column(Text, nullable=True)
    settled_by = Column(UUID(as_uuid=True), nullable=True)
    settled_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

class OfferDecisionAudit(TenantScopedMixin, Base):
    __tablename__ = "offer_decision_audits"
    __table_args__ = (
        _tenant_identity("offer_decision_audits"),
        _tenant_reference("offer_decision_audits", "offer_id", "offers", ondelete="CASCADE"),
        _tenant_reference("offer_decision_audits", "actor_id", "users"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    offer_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    actor_id = Column(UUID(as_uuid=True), nullable=False)
    previous_status = Column(String, nullable=False)
    new_status = Column(String, nullable=False)
    rejection_reason = Column(String)
    rejection_detail = Column(Text)
    correction_reason = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    offer = relationship("Offer", foreign_keys=[offer_id])
    actor = relationship("User", foreign_keys=[actor_id])

class OfferTemplate(TenantScopedMixin, Base):
    __tablename__ = "offer_templates"
    __table_args__ = (
        _tenant_identity("offer_templates"),
        _tenant_reference("offer_templates", "position_id", "positions"),
        _tenant_reference("offer_templates", "created_by", "users"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String, nullable=False)
    position_id = Column(UUID(as_uuid=True), nullable=True)
    
    salary_monthly = Column(Float)
    salary_annual = Column(Float)
    salary_structure = Column(Text)
    
    department = Column(String)
    report_to = Column(String)
    
    work_location = Column(String)
    work_hours = Column(String)
    
    probation_months = Column(Integer, default=3)
    
    benefits = Column(Text)
    bonus = Column(Text)
    
    special_terms = Column(Text)
    notes = Column(Text)
    
    valid_days = Column(Integer, default=7)
    
    is_default = Column(Boolean, default=False)
    is_active = Column(Boolean, default=True)
    
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    created_by = Column(UUID(as_uuid=True))
    
    position = relationship("Position", foreign_keys=[position_id])
    creator = relationship("User", foreign_keys=[created_by])

class CodingTestStatus(str, enum.Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    CLOSED = "closed"

class CodingTestType(str, enum.Enum):
    ALGORITHM = "algorithm"
    CHOICE = "choice"
    ESSAY = "essay"

class CodingTest(TenantScopedMixin, Base):
    __tablename__ = "coding_tests"
    __table_args__ = (
        _tenant_identity("coding_tests"),
        Index("ix_coding_tests_public_token", "public_token"),
        _tenant_reference("coding_tests", "question_bank_id", "question_banks"),
        _tenant_reference("coding_tests", "created_by", "users"),
        _tenant_reference("coding_tests", "resume_id", "resumes"),
        _tenant_reference("coding_tests", "position_id", "positions"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title = Column(String, nullable=False)
    description = Column(Text)
    test_type = Column(String(20), default="algorithm")
    difficulty = Column(String, default="intermediate")
    language = Column(String, default="javascript")
    starter_code = Column(Text)
    test_cases = Column(JSON)
    time_limit_ms = Column(Integer, default=3000)
    memory_limit_mb = Column(Integer, default=256)
    public_token = Column(String, unique=True, nullable=False)
    status = Column(Enum(CodingTestStatus), default=CodingTestStatus.DRAFT)
    question_bank_id = Column(UUID(as_uuid=True), nullable=True)
    questions = Column(JSON)
    question_generation_status = Column(String(20), default="pending")
    duration_minutes = Column(Integer, default=60)
    created_by = Column(UUID(as_uuid=True))
    resume_id = Column(UUID(as_uuid=True), nullable=True)
    position_id = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    creator = relationship("User", foreign_keys=[created_by])
    resume = relationship("Resume", foreign_keys=[resume_id])
    position = relationship("Position", foreign_keys=[position_id])
    question_bank = relationship("QuestionBank", foreign_keys=[question_bank_id])
    submissions = relationship("CodingSubmission", back_populates="coding_test")

class CodingSubmissionStatus(str, enum.Enum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    EVALUATED = "evaluated"

class CodingSubmission(TenantScopedMixin, Base):
    __tablename__ = "coding_submissions"
    __table_args__ = (
        _tenant_identity("coding_submissions"),
        _tenant_reference("coding_submissions", "coding_test_id", "coding_tests"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    coding_test_id = Column(UUID(as_uuid=True))
    candidate_name = Column(String)
    candidate_email = Column(String)
    language = Column(String)
    code = Column(Text)
    answers = Column(JSON)
    run_result = Column(JSON)
    passed = Column(Boolean, default=False)
    score = Column(Integer, default=0)
    ai_evaluation = Column(Text)
    status = Column(Enum(CodingSubmissionStatus), default=CodingSubmissionStatus.DRAFT)
    created_at = Column(DateTime, default=datetime.utcnow)
    submitted_at = Column(DateTime)
    evaluated_at = Column(DateTime)

    coding_test = relationship("CodingTest", back_populates="submissions")

class SystemConfig(TenantScopedMixin, Base):
    __tablename__ = "system_configs"
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_system_configs_tenant"),
        _tenant_identity("system_configs"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    singleton_key = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    llm_provider = Column(String, default="dashscope")
    llm_base_url = Column(String, default="https://dashscope.aliyuncs.com/compatible-mode/v1")
    llm_api_key = Column(String)
    llm_model = Column(String, default="qwen3.5-plus")
    llm_temperature = Column(Float, default=0.2)
    llm_max_tokens = Column(Integer)
    asr_provider = Column(String, nullable=False, default="openai_compatible")
    asr_base_url = Column(String)
    asr_model = Column(String, nullable=False, default="paraformer-offline")
    asr_api_key = Column(String)
    # 邮件服务配置
    smtp_host = Column(String)
    smtp_port = Column(Integer, default=465)
    smtp_username = Column(String)
    smtp_password = Column(String)
    smtp_security = Column(String, nullable=False, default="ssl", server_default=text("'ssl'"))
    mail_from = Column(String)  # 发件人邮箱
    mail_from_name = Column(String, default="招聘系统")  # 发件人名称
    mail_enabled = Column(Boolean, default=False)  # 是否启用邮件通知
    # 前端URL配置（用于生成邮件中的链接）
    frontend_url = Column(String, default="http://localhost:5173")
    # 提示词配置（存储所有提示词的 JSON）
    prompt_configs = Column(JSON, default=dict)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

# Register process-quality models and their shared transition guard.
from app.models import recruitment_quality  # noqa: E402,F401
