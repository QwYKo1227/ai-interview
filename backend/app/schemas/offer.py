from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import List, Optional, Dict, Any, Literal
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID

class OfferStatus:
    DRAFT = "draft"
    PENDING = "pending"
    SENT = "sent"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    EXPIRED = "expired"
    WITHDRAWN = "withdrawn"
    DEPARTED = "departed"

class OfferBase(BaseModel):
    resume_id: UUID
    position_id: UUID
    candidate_name: str
    candidate_email: str
    
    salary_monthly: Optional[Decimal] = Field(None, description="月薪")
    salary_annual: Optional[Decimal] = Field(None, description="年薪")
    salary_structure: Optional[str] = Field(None, description="薪资结构说明")
    
    position_title: str = Field(..., description="岗位名称")
    department: Optional[str] = Field(None, description="部门")
    report_to: Optional[str] = Field(None, description="汇报对象")
    
    work_location: Optional[str] = Field(None, description="工作地点")
    work_hours: Optional[str] = Field(None, description="工作时间")
    
    onboard_date: Optional[datetime] = Field(None, description="入职日期")
    probation_months: Optional[int] = Field(3, description="试用期月数")
    
    benefits: Optional[str] = Field(None, description="福利待遇")
    bonus: Optional[str] = Field(None, description="奖金说明")
    
    special_terms: Optional[str] = Field(None, description="特殊条款")
    notes: Optional[str] = Field(None, description="备注")
    
    valid_until: Optional[datetime] = Field(None, description="Offer有效期至")

class OfferCreate(OfferBase):
    pass

class OfferUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    salary_monthly: Optional[Decimal] = None
    salary_annual: Optional[Decimal] = None
    salary_structure: Optional[str] = None
    position_title: Optional[str] = None
    department: Optional[str] = None
    report_to: Optional[str] = None
    work_location: Optional[str] = None
    work_hours: Optional[str] = None
    onboard_date: Optional[datetime] = None
    probation_months: Optional[int] = None
    benefits: Optional[str] = None
    bonus: Optional[str] = None
    special_terms: Optional[str] = None
    notes: Optional[str] = None
    valid_until: Optional[datetime] = None

class OfferResponse(BaseModel):
    id: UUID
    resume_id: UUID
    position_id: UUID
    candidate_name: str
    candidate_email: str
    
    salary_monthly: Optional[Decimal]
    salary_annual: Optional[Decimal]
    salary_structure: Optional[str]
    
    position_title: str
    department: Optional[str]
    report_to: Optional[str]
    
    work_location: Optional[str]
    work_hours: Optional[str]
    
    onboard_date: Optional[datetime]
    probation_months: Optional[int]
    
    benefits: Optional[str]
    bonus: Optional[str]
    
    special_terms: Optional[str]
    notes: Optional[str]
    
    valid_until: Optional[datetime]
    status: str
    
    sent_at: Optional[datetime]
    accepted_at: Optional[datetime]
    actual_onboarded_at: Optional[datetime] = None
    onboarding_recorded_at: Optional[datetime] = None
    onboarding_confirmed_by: Optional[UUID] = None
    departed_at: Optional[datetime] = None
    departure_recorded_by: Optional[UUID] = None
    departure_reason: Optional[str] = None
    departure_released_hc: Optional[bool] = None
    rejected_at: Optional[datetime]
    rejected_reason: Optional[str]
    
    created_at: datetime
    updated_at: Optional[datetime]
    created_by: Optional[UUID]
    
    position_info: Optional[Dict[str, Any]] = None
    resume_info: Optional[Dict[str, Any]] = None
    hiring_manager_id: Optional[UUID] = None
    hiring_manager_name: Optional[str] = None
    can_decide: bool = False

    @field_validator(
        "sent_at",
        "accepted_at",
        "actual_onboarded_at",
        "onboarding_recorded_at",
        "departed_at",
        "rejected_at",
        "created_at",
        "updated_at",
        mode="before",
    )
    @classmethod
    def mark_legacy_timestamps_as_utc(cls, value):
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    class Config:
        from_attributes = True

class OfferListResponse(BaseModel):
    items: List[OfferResponse]
    total: int
    page: int
    page_size: int
    total_pages: int

class OfferDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["accepted", "rejected"]
    rejection_reason: Optional[str] = None
    rejection_detail: Optional[str] = None
    correction_reason: Optional[str] = None


class OfferRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(min_length=1, max_length=1000)


class OfferDepartureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actual_departure_date: date
    release_hc: bool
    reason: Optional[str] = Field(default=None, max_length=1000)

class OfferStats(BaseModel):
    total_offers: int
    pending_offers: int
    sent_offers: int
    accepted_offers: int
    rejected_offers: int
    expired_offers: int
    acceptance_rate: float
    avg_response_days: Optional[float]
