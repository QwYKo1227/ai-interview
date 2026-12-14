from sqlalchemy.orm import Session
from sqlalchemy import desc, func, or_, update, case
from app.models.models import (
    Offer, OfferStatus, Resume, ResumeStatus, Position, PositionStatus, User,
    UserRole, OfferDecisionAudit, RecruitmentHcSlot, ResumeStatusEvent
)
from app.schemas.offer import OfferCreate, OfferUpdate, OfferStats
from datetime import date, datetime, time, timezone
from typing import List, Dict, Any, Optional
from uuid import UUID
from fastapi import HTTPException

from app.services.public_token_service import resolve_public_token, revoke_public_tokens
from app.config.tenant_session import get_tenant_id
from app.services.recruitment_performance_service import COMPANY_TZ, record_resume_status_event, sync_position_slots, position_reopen_events

DECISION_REASONS = {
    "salary",
    "other_offer",
    "position_mismatch",
    "location",
    "onboard_date",
    "personal",
    "unreachable",
    "other",
}


def can_decide_offer(offer: Offer, user: User) -> bool:
    if user.role == UserRole.ADMIN:
        return True
    manager_id = offer.position.hiring_manager_id if offer.position else None
    return manager_id == user.id


def _offer_access_query(db: Session, user: User):
    query = db.query(Offer)
    if user.role != UserRole.ADMIN:
        query = query.join(Position, Offer.position_id == Position.id).filter(
            Position.hiring_manager_id == user.id
        )
    return query


def _decision_fields(offer: Offer, current_user: Optional[User]) -> Dict[str, Any]:
    manager = offer.position.hiring_manager if offer.position else None
    return {
        "hiring_manager_id": str(manager.id) if manager else None,
        "hiring_manager_name": (manager.full_name or manager.email) if manager else None,
        "can_decide": bool(current_user and can_decide_offer(offer, current_user)),
    }

def create_offer(db: Session, offer_data: OfferCreate, user_id: UUID) -> Offer:
    # Serialize draft creation with restoring a rejected offer for this resume.
    resume = db.query(Resume).filter(Resume.id == offer_data.resume_id).with_for_update().first()
    if not resume:
        raise HTTPException(status_code=404, detail="Resume not found")
    
    position = db.query(Position).filter(Position.id == offer_data.position_id).first()
    if not position:
        raise HTTPException(status_code=404, detail="Position not found")
    
    existing_offer = db.query(Offer).filter(
        Offer.resume_id == offer_data.resume_id,
        Offer.status.in_([OfferStatus.DRAFT, OfferStatus.PENDING, OfferStatus.SENT])
    ).first()
    if existing_offer:
        raise ValueError("该候选人已有进行中的Offer")
    
    offer = Offer(
        resume_id=offer_data.resume_id,
        position_id=offer_data.position_id,
        candidate_name=offer_data.candidate_name,
        candidate_email=offer_data.candidate_email,
        salary_monthly=float(offer_data.salary_monthly) if offer_data.salary_monthly else None,
        salary_annual=float(offer_data.salary_annual) if offer_data.salary_annual else None,
        salary_structure=offer_data.salary_structure,
        position_title=offer_data.position_title,
        department=offer_data.department,
        report_to=offer_data.report_to,
        work_location=offer_data.work_location,
        work_hours=offer_data.work_hours,
        onboard_date=offer_data.onboard_date,
        probation_months=offer_data.probation_months or 3,
        benefits=offer_data.benefits,
        bonus=offer_data.bonus,
        special_terms=offer_data.special_terms,
        notes=offer_data.notes,
        valid_until=offer_data.valid_until,
        status=OfferStatus.DRAFT,
        created_by=user_id
    )
    
    db.add(offer)
    db.commit()
    db.refresh(offer)
    
    return offer

def get_offers(
    db: Session,
    page: int = 1,
    page_size: int = 10,
    status: Optional[str] = None,
    position_id: Optional[UUID] = None,
    search: Optional[str] = None,
    current_user: Optional[User] = None,
    resume_id: Optional[UUID] = None,
) -> Dict[str, Any]:
    query = _offer_access_query(db, current_user) if current_user else db.query(Offer)
    
    if status:
        query = query.filter(Offer.status == status)
    
    if position_id:
        query = query.filter(Offer.position_id == position_id)

    if resume_id:
        query = query.filter(Offer.resume_id == resume_id)
    
    if search:
        query = query.filter(
            or_(
                Offer.candidate_name.ilike(f"%{search}%"),
                Offer.candidate_email.ilike(f"%{search}%"),
                Offer.position_title.ilike(f"%{search}%")
            )
        )
    
    total = query.count()
    total_pages = (total + page_size - 1) // page_size
    
    if current_user:
        manager_first = case(
            (Position.hiring_manager_id == current_user.id, 0),
            else_=1,
        )
        if current_user.role == UserRole.ADMIN:
            query = query.outerjoin(Position, Offer.position_id == Position.id)
        query = query.order_by(
            case((Offer.status == OfferStatus.SENT, 0), else_=1),
            manager_first,
            desc(Offer.created_at),
        )
    else:
        query = query.order_by(desc(Offer.created_at))
    offers = query.offset((page - 1) * page_size).limit(page_size).all()
    
    items = []
    for offer in offers:
        item = {
            "id": str(offer.id),
            "resume_id": str(offer.resume_id),
            "position_id": str(offer.position_id),
            "candidate_name": offer.candidate_name,
            "candidate_email": offer.candidate_email,
            "salary_monthly": offer.salary_monthly,
            "salary_annual": offer.salary_annual,
            "salary_structure": offer.salary_structure,
            "position_title": offer.position_title,
            "department": offer.department,
            "report_to": offer.report_to,
            "work_location": offer.work_location,
            "work_hours": offer.work_hours,
            "onboard_date": offer.onboard_date,
            "probation_months": offer.probation_months,
            "benefits": offer.benefits,
            "bonus": offer.bonus,
            "special_terms": offer.special_terms,
            "notes": offer.notes,
            "valid_until": offer.valid_until,
            "status": offer.status.value,
            "sent_at": offer.sent_at,
            "accepted_at": offer.accepted_at,
            "actual_onboarded_at": offer.actual_onboarded_at,
            "onboarding_recorded_at": offer.onboarding_recorded_at,
            "onboarding_confirmed_by": str(offer.onboarding_confirmed_by) if offer.onboarding_confirmed_by else None,
            "departed_at": offer.departed_at,
            "departure_recorded_by": str(offer.departure_recorded_by) if offer.departure_recorded_by else None,
            "departure_reason": offer.departure_reason,
            "departure_released_hc": offer.departure_released_hc,
            "rejected_at": offer.rejected_at,
            "rejected_reason": offer.rejected_reason,
            "created_at": offer.created_at,
            "updated_at": offer.updated_at,
            "created_by": str(offer.created_by) if offer.created_by else None,
            "position_info": {
                "id": str(offer.position.id),
                "title": offer.position.title,
                "department": offer.position.department,
                "location": offer.position.location,
                "salary_range": offer.position.salary_range
            } if offer.position else None,
            "resume_info": {
                "id": str(offer.resume.id),
                "candidate_name": offer.resume.candidate_name,
                "email": offer.resume.email,
                "match_score": offer.resume.match_score
            } if offer.resume else None
        }
        item.update(_decision_fields(offer, current_user))
        items.append(item)
    
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages
    }

def get_offer(
    db: Session, offer_id: UUID, current_user: Optional[User] = None
) -> Optional[Dict[str, Any]]:
    query = _offer_access_query(db, current_user) if current_user else db.query(Offer)
    offer = query.filter(Offer.id == offer_id).first()
    if not offer:
        return None
    
    result = {
        "id": str(offer.id),
        "resume_id": str(offer.resume_id),
        "position_id": str(offer.position_id),
        "candidate_name": offer.candidate_name,
        "candidate_email": offer.candidate_email,
        "salary_monthly": offer.salary_monthly,
        "salary_annual": offer.salary_annual,
        "salary_structure": offer.salary_structure,
        "position_title": offer.position_title,
        "department": offer.department,
        "report_to": offer.report_to,
        "work_location": offer.work_location,
        "work_hours": offer.work_hours,
        "onboard_date": offer.onboard_date,
        "probation_months": offer.probation_months,
        "benefits": offer.benefits,
        "bonus": offer.bonus,
        "special_terms": offer.special_terms,
        "notes": offer.notes,
        "valid_until": offer.valid_until,
        "status": offer.status.value,
        "sent_at": offer.sent_at,
        "accepted_at": offer.accepted_at,
        "actual_onboarded_at": offer.actual_onboarded_at,
        "onboarding_recorded_at": offer.onboarding_recorded_at,
        "onboarding_confirmed_by": str(offer.onboarding_confirmed_by) if offer.onboarding_confirmed_by else None,
        "departed_at": offer.departed_at,
        "departure_recorded_by": str(offer.departure_recorded_by) if offer.departure_recorded_by else None,
        "departure_reason": offer.departure_reason,
        "departure_released_hc": offer.departure_released_hc,
        "rejected_at": offer.rejected_at,
        "rejected_reason": offer.rejected_reason,
        "created_at": offer.created_at,
        "updated_at": offer.updated_at,
        "created_by": str(offer.created_by) if offer.created_by else None,
        "position_info": {
            "id": str(offer.position.id),
            "title": offer.position.title,
            "department": offer.position.department,
            "location": offer.position.location,
            "salary_range": offer.position.salary_range
        } if offer.position else None,
        "resume_info": {
            "id": str(offer.resume.id),
            "candidate_name": offer.resume.candidate_name,
            "email": offer.resume.email,
            "match_score": offer.resume.match_score
        } if offer.resume else None
    }
    result.update(_decision_fields(offer, current_user))
    return result


def get_offer_record(
    db: Session, offer_id: UUID, current_user: User
) -> Optional[Offer]:
    """Return an ORM offer only when the caller may manage its position."""
    return _offer_access_query(db, current_user).filter(Offer.id == offer_id).first()

def update_offer(db: Session, offer_id: UUID, offer_data: OfferUpdate) -> Optional[Offer]:
    offer = db.query(Offer).filter(Offer.id == offer_id).first()
    if not offer:
        return None
    
    update_fields = [
        'salary_monthly', 'salary_annual', 'salary_structure', 'position_title',
        'department', 'report_to', 'work_location', 'work_hours', 'onboard_date',
        'probation_months', 'benefits', 'bonus', 'special_terms', 'notes', 'valid_until'
    ]
    
    # Only update fields present in the request. Explicit null values are kept so
    # optional content (for example notes or an onboarding date) can be cleared.
    submitted_fields = offer_data.model_fields_set
    for field in update_fields:
        if field not in submitted_fields:
            continue
        value = getattr(offer_data, field)
        if field == 'position_title' and value is None:
            raise ValueError("岗位名称不能为空")
        if field in ['salary_monthly', 'salary_annual'] and value is not None:
            value = float(value)
        setattr(offer, field, value)
    
    db.commit()
    db.refresh(offer)
    
    return offer

def mark_offer_pending_confirmation(db: Session, offer_id: UUID) -> Dict[str, Any]:
    offer = db.query(Offer).filter(Offer.id == offer_id).first()
    if not offer:
        raise ValueError("Offer不存在")
    
    if offer.status not in [OfferStatus.DRAFT, OfferStatus.PENDING]:
        raise ValueError("当前状态不允许发送")
    
    resume = db.query(Resume).filter(Resume.id == offer.resume_id).first()
    revoke_public_tokens(db, offer.tenant_id, "offer", offer.id)
    offer.token = None
    offer.status = OfferStatus.SENT
    offer.sent_at = datetime.utcnow()
    if resume:
        old_status = resume.status
        resume.status = ResumeStatus.OFFER_PENDING
        record_resume_status_event(
            db, resume, old_status, ResumeStatus.OFFER_PENDING,
            source="offer_sent", source_id=offer.id, occurred_at=offer.sent_at.replace(tzinfo=timezone.utc),
        )
    db.commit()
    
    return {
        "success": True,
        "status": OfferStatus.SENT.value,
    }


def record_offer_decision(
    db: Session,
    offer_id: UUID,
    actor: User,
    decision: str,
    rejection_reason: Optional[str] = None,
    rejection_detail: Optional[str] = None,
    correction_reason: Optional[str] = None,
) -> Offer:
    # Recheck the decision state under the same lock used by admin rollback.
    offer = db.query(Offer).filter(Offer.id == offer_id).with_for_update().populate_existing().first()
    if not offer:
        raise ValueError("Offer不存在")
    if not can_decide_offer(offer, actor):
        raise PermissionError("只有该岗位的招聘负责人可以登记Offer结果")

    allowed_statuses = {
        OfferStatus.SENT,
        OfferStatus.EXPIRED,
        OfferStatus.ACCEPTED,
        OfferStatus.REJECTED,
    }
    if offer.status not in allowed_statuses:
        raise ValueError("当前状态不允许登记Offer结果")
    if offer.actual_onboarded_at is not None:
        raise ValueError("已确认入职的候选人不能改为Offer结果，请使用登记离职")

    new_status = OfferStatus.ACCEPTED if decision == "accepted" else OfferStatus.REJECTED
    previous_status = offer.status
    is_correction = previous_status in {OfferStatus.ACCEPTED, OfferStatus.REJECTED}
    if is_correction:
        if previous_status == new_status:
            raise ValueError("更正结果必须与当前结果不同")
        if not correction_reason or not correction_reason.strip():
            raise ValueError("更正结果时必须填写更正原因")

    if new_status == OfferStatus.REJECTED:
        if rejection_reason not in DECISION_REASONS:
            raise ValueError("请选择有效的拒绝原因")
        if rejection_reason == "other" and not (rejection_detail or "").strip():
            raise ValueError("选择其他原因时必须填写说明")

    now = datetime.utcnow()
    offer.status = new_status
    if new_status == OfferStatus.ACCEPTED:
        offer.accepted_at = now
        offer.rejected_at = None
        offer.rejected_reason = None
    else:
        offer.rejected_at = now
        offer.accepted_at = None
        offer.rejected_reason = rejection_reason
        if rejection_detail:
            offer.rejected_reason = f"{rejection_reason}: {rejection_detail.strip()}"

    resume = db.query(Resume).filter(Resume.id == offer.resume_id).first()
    if resume:
        old_status = resume.status
        resume.status = (
            ResumeStatus.OFFER_ACCEPTED
            if new_status == OfferStatus.ACCEPTED
            else ResumeStatus.OFFER_REJECTED
        )
        record_resume_status_event(
            db,
            resume,
            old_status,
            resume.status,
            source="offer_decision",
            source_id=offer.id,
            actor_id=actor.id,
            reason=correction_reason or rejection_detail,
            occurred_at=now.replace(tzinfo=timezone.utc),
        )

    db.add(OfferDecisionAudit(
        tenant_id=offer.tenant_id,
        offer_id=offer.id,
        actor_id=actor.id,
        previous_status=previous_status.value,
        new_status=new_status.value,
        rejection_reason=rejection_reason if new_status == OfferStatus.REJECTED else None,
        rejection_detail=(rejection_detail or "").strip() or None,
        correction_reason=(correction_reason or "").strip() or None,
    ))
    db.commit()
    db.refresh(offer)
    return offer


def confirm_onboarding(db: Session, offer_id: UUID, actual_onboard_date: date, actor: User) -> Offer:
    offer = db.query(Offer).filter(Offer.id == offer_id).first()
    if offer is None:
        raise ValueError("Offer不存在")
    if not can_decide_offer(offer, actor):
        raise PermissionError("只有该岗位招聘负责人或管理员可以确认入职")
    # Serialize HC allocation and closure with updates/reopens of this position.
    position = db.query(Position).filter(Position.id == offer.position_id).with_for_update().populate_existing().one()
    db.refresh(offer)
    if offer.actual_onboarded_at is not None:
        return offer
    if offer.status != OfferStatus.ACCEPTED:
        raise ValueError("只有已接受Offer才能确认入职")
    onboarded_at = datetime.combine(actual_onboard_date, time.min, COMPANY_TZ).astimezone(timezone.utc)
    if actual_onboard_date > datetime.now(COMPANY_TZ).date():
        raise ValueError("实际入职日期不能晚于今天")
    accepted_at = offer.accepted_at.replace(tzinfo=timezone.utc) if offer.accepted_at and offer.accepted_at.tzinfo is None else offer.accepted_at
    if accepted_at and actual_onboard_date < accepted_at.astimezone(COMPANY_TZ).date():
        raise ValueError("实际入职日期不能早于接受Offer日期")
    resume = db.query(Resume).filter(Resume.id == offer.resume_id).first()
    if resume is None:
        raise ValueError("关联简历不存在")
    old_status = resume.status
    resume.status = ResumeStatus.COMPLETED
    offer.actual_onboarded_at = onboarded_at
    offer.onboarding_recorded_at = datetime.now(timezone.utc)
    offer.onboarding_confirmed_by = actor.id
    record_resume_status_event(
        db,
        resume,
        old_status,
        ResumeStatus.COMPLETED,
        source="onboarding_confirmation",
        source_id=offer.id,
        actor_id=actor.id,
        occurred_at=onboarded_at,
    )
    slots = sync_position_slots(db, position, assigned_at=offer.onboarding_recorded_at)
    old_candidate = db.query(RecruitmentHcSlot).filter(
        RecruitmentHcSlot.position_id == position.id,
        RecruitmentHcSlot.candidate_resume_id == resume.id,
        RecruitmentHcSlot.completed_at.isnot(None),
    ).first()
    if old_candidate is not None and old_candidate not in slots:
        raise ValueError("该候选人已计入历史招聘轮次，不能重复占用本轮HC")
    slot = next((item for item in slots if item.candidate_resume_id == resume.id), None)
    slot = slot or next((item for item in slots if item.status == "active" and item.completed_at is None), None)
    if slot is None:
        raise ValueError("没有可用于确认入职的HC名额")
    slot.candidate_resume_id = resume.id
    slot.accepted_at = accepted_at
    slot.completed_at = onboarded_at
    slot.status = "completed"
    occupied = sum(item.status == "completed" for item in slots)
    if occupied >= max(position.headcount or 1, 1) and position.status in {
        PositionStatus.OPEN, PositionStatus.PUBLISHED, PositionStatus.PAUSED,
    }:
        from app.models.models import PositionEventType
        from app.services.position_service import _add_position_event

        old_position_status = position.status
        position.status = PositionStatus.CLOSED
        _add_position_event(
            db, position, PositionEventType.STATUS_CHANGED, actor=actor,
            occurred_at=offer.onboarding_recorded_at,
            old_value=old_position_status.value, new_value=PositionStatus.CLOSED.value,
            reason="本轮HC已全部确认入职，自动关闭岗位",
            event_metadata={"automatic": True, "headcount": position.headcount},
        )
    db.commit()
    db.refresh(offer)
    return offer


def record_departure(
    db: Session,
    offer_id: UUID,
    actual_departure_date: date,
    release_hc: bool,
    actor: User,
    reason: Optional[str] = None,
) -> Offer:
    offer = db.query(Offer).filter(Offer.id == offer_id).first()
    if offer is None:
        raise ValueError("Offer不存在")
    if offer.actual_onboarded_at is None:
        raise ValueError("只有已确认入职的候选人才能登记离职")
    if offer.departed_at is not None or offer.status == OfferStatus.DEPARTED:
        raise ValueError("该候选人已登记离职")

    departed_at = datetime.combine(actual_departure_date, time.min, COMPANY_TZ).astimezone(timezone.utc)
    if actual_departure_date > datetime.now(COMPANY_TZ).date():
        raise ValueError("实际离职日期不能晚于今天")
    onboarded_at = (
        offer.actual_onboarded_at.replace(tzinfo=timezone.utc)
        if offer.actual_onboarded_at.tzinfo is None
        else offer.actual_onboarded_at
    )
    if actual_departure_date < onboarded_at.astimezone(COMPANY_TZ).date():
        raise ValueError("实际离职日期不能早于实际入职日期")

    resume = db.query(Resume).filter(Resume.id == offer.resume_id).first()
    if resume is None:
        raise ValueError("关联简历不存在")
    slot = (
        db.query(RecruitmentHcSlot)
        .filter(
            RecruitmentHcSlot.position_id == offer.position_id,
            RecruitmentHcSlot.candidate_resume_id == resume.id,
            RecruitmentHcSlot.completed_at.isnot(None),
        )
        .first()
    )
    if slot is None:
        raise ValueError("未找到该候选人占用的HC名额")

    offer.status = OfferStatus.DEPARTED
    offer.departed_at = departed_at
    offer.departure_recorded_by = actor.id
    offer.departure_reason = (reason or "").strip() or None
    offer.departure_released_hc = release_hc

    old_status = resume.status
    resume.status = ResumeStatus.DEPARTED
    record_resume_status_event(
        db,
        resume,
        old_status,
        ResumeStatus.DEPARTED,
        source="departure_registration",
        source_id=offer.id,
        actor_id=actor.id,
        reason=offer.departure_reason,
        occurred_at=departed_at,
    )

    reopens = position_reopen_events(db, offer.position)
    slot_assigned_at = slot.assigned_at.replace(tzinfo=timezone.utc) if slot.assigned_at.tzinfo is None else slot.assigned_at
    latest_start = reopens[-1].occurred_at if reopens else None
    if latest_start is not None and latest_start.tzinfo is None:
        latest_start = latest_start.replace(tzinfo=timezone.utc)
    belongs_to_current_cycle = latest_start is None or slot_assigned_at >= latest_start
    if release_hc:
        slot.status = "released"
        slot.status_reason = "员工离职，HC已释放，历史积分已冻结"
        next_round = (
            db.query(func.max(RecruitmentHcSlot.recruitment_round))
            .filter(
                RecruitmentHcSlot.position_id == offer.position_id,
                RecruitmentHcSlot.slot_number == slot.slot_number,
            )
            .scalar()
            or slot.recruitment_round
        ) + 1
        if belongs_to_current_cycle:
            db.add(RecruitmentHcSlot(
                tenant_id=slot.tenant_id,
                position_id=slot.position_id,
                slot_number=slot.slot_number,
                status="active",
                assigned_at=departed_at,
                round_started_at=departed_at,
                recruitment_round=next_round,
                status_reason="离职释放HC后开始新一轮招聘",
            ))
    else:
        slot.status = "departed_retained"
        slot.status_reason = "员工离职，HC未释放，历史积分已冻结"

    db.commit()
    db.refresh(offer)
    return offer


def get_offer_decision_audits(db: Session, offer_id: UUID) -> List[Dict[str, Any]]:
    rows = (
        db.query(OfferDecisionAudit)
        .filter(OfferDecisionAudit.offer_id == offer_id)
        .order_by(desc(OfferDecisionAudit.created_at))
        .all()
    )
    return [
        {
            "id": str(row.id),
            "previous_status": row.previous_status,
            "new_status": row.new_status,
            "rejection_reason": row.rejection_reason,
            "rejection_detail": row.rejection_detail,
            "correction_reason": row.correction_reason,
            "actor_id": str(row.actor_id),
            "actor_name": row.actor.full_name or row.actor.email,
            "created_at": row.created_at,
        }
        for row in rows
    ]

def rollback_rejected_offer(db: Session, offer_id: UUID, actor: User, reason: str) -> Offer:
    if actor.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="只有管理员可以回退Offer")
    offer = _offer_access_query(db, actor).filter(Offer.id == offer_id).with_for_update().first()
    if not offer:
        raise HTTPException(status_code=404, detail="Offer不存在")
    if offer.status != OfferStatus.REJECTED or offer.actual_onboarded_at or offer.departed_at:
        raise HTTPException(status_code=400, detail="只能回退未入职、未离职的已拒绝Offer")

    resume = db.query(Resume).filter(Resume.id == offer.resume_id).with_for_update().first()
    if not resume or resume.status != ResumeStatus.OFFER_REJECTED:
        raise HTTPException(status_code=409, detail="简历状态与Offer不一致，请核实后再操作")
    conflict = db.query(Offer.id).filter(
        Offer.resume_id == resume.id,
        Offer.id != offer.id,
        or_(Offer.created_at > offer.created_at, Offer.status.in_([
            OfferStatus.DRAFT, OfferStatus.PENDING, OfferStatus.SENT, OfferStatus.ACCEPTED,
        ])),
    ).first()
    if conflict:
        raise HTTPException(status_code=409, detail="该候选人已有更新或进行中的Offer，无法回退")

    sent_event = db.query(ResumeStatusEvent).filter(
        ResumeStatusEvent.resume_id == resume.id,
        ResumeStatusEvent.source_id == offer.id,
        ResumeStatusEvent.source == "offer_sent",
    ).order_by(ResumeStatusEvent.occurred_at.desc()).first()
    # Legacy offers may have no send event. Only restore pre-offer stages.
    restored = ResumeStatus.INTERVIEW_PASSED
    if sent_event and sent_event.old_status == ResumeStatus.OFFER_PENDING.value:
        restored = ResumeStatus.OFFER_PENDING

    revoke_public_tokens(db, offer.tenant_id, "offer", offer.id)
    offer.token = None
    offer.sent_at = offer.accepted_at = offer.rejected_at = None
    offer.rejected_reason = None
    offer.status = OfferStatus.DRAFT
    db.add(OfferDecisionAudit(
        tenant_id=offer.tenant_id, offer_id=offer.id, actor_id=actor.id,
        previous_status=OfferStatus.REJECTED.value, new_status=offer.status.value,
        correction_reason=reason,
    ))
    record_resume_status_event(
        db, resume, resume.status, restored, source="offer_rollback",
        source_id=offer.id, actor_id=actor.id, reason=reason,
    )
    resume.status = restored
    db.commit()
    return offer


def withdraw_offer(db: Session, offer_id: UUID, reason: Optional[str] = None) -> Offer:
    offer = db.query(Offer).filter(Offer.id == offer_id).first()
    if not offer:
        raise ValueError("Offer不存在")
    
    if offer.status not in [OfferStatus.DRAFT, OfferStatus.PENDING, OfferStatus.SENT]:
        raise ValueError("当前状态不允许撤回")
    
    offer.status = OfferStatus.WITHDRAWN
    if reason:
        offer.notes = (offer.notes or "") + f"\n撤回原因: {reason}"
    
    db.commit()
    
    return offer

def reopen_offer(db: Session, offer_id: UUID) -> Offer:
    offer = db.query(Offer).filter(Offer.id == offer_id).first()
    if not offer:
        raise ValueError("Offer不存在")
    
    if offer.status != OfferStatus.WITHDRAWN:
        raise ValueError("当前状态不允许重新打开")
    
    old_status = offer.status.value
    # Reopening invalidates the old public link; an HR user must explicitly
    # send the offer again to issue and deliver a fresh credential.
    offer.status = OfferStatus.PENDING
    offer.token = None
    revoke_public_tokens(db, offer.tenant_id, "offer", offer.id)
    offer.notes = (offer.notes or "") + f"\n重新打开（原状态：{old_status}）"
    
    db.commit()
    
    resume = db.query(Resume).filter(Resume.id == offer.resume_id).first()
    if resume:
        resume.status = ResumeStatus.OFFER_PENDING
        db.commit()
    
    return offer

def get_offer_stats(db: Session, current_user: Optional[User] = None) -> Dict[str, Any]:
    query = _offer_access_query(db, current_user) if current_user else db.query(Offer)
    total_offers = query.count()
    pending_offers = query.filter(Offer.status == OfferStatus.PENDING).count()
    sent_offers = query.filter(Offer.status == OfferStatus.SENT).count()
    accepted_offers = query.filter(
        Offer.status.in_([OfferStatus.ACCEPTED, OfferStatus.DEPARTED])
    ).count()
    rejected_offers = query.filter(Offer.status == OfferStatus.REJECTED).count()
    expired_offers = query.filter(Offer.status == OfferStatus.EXPIRED).count()
    
    total_decided = accepted_offers + rejected_offers
    acceptance_rate = round(accepted_offers / total_decided * 100, 1) if total_decided > 0 else 0
    
    accepted_offers_list = query.filter(
        Offer.status == OfferStatus.ACCEPTED,
        Offer.sent_at.isnot(None),
        Offer.accepted_at.isnot(None)
    ).all()
    
    response_days = []
    for offer in accepted_offers_list:
        if offer.sent_at and offer.accepted_at:
            days = (offer.accepted_at - offer.sent_at).days
            response_days.append(days)
    
    avg_response_days = round(sum(response_days) / len(response_days), 1) if response_days else None
    
    return {
        "total_offers": total_offers,
        "pending_offers": pending_offers,
        "sent_offers": sent_offers,
        "accepted_offers": accepted_offers,
        "rejected_offers": rejected_offers,
        "expired_offers": expired_offers,
        "acceptance_rate": acceptance_rate,
        "avg_response_days": avg_response_days
    }


def get_my_pending_offer_count(db: Session, current_user: User) -> int:
    query = db.query(Offer).join(Position, Offer.position_id == Position.id).filter(
        Offer.status == OfferStatus.SENT
    )
    if current_user.role == UserRole.ADMIN:
        query = query.filter(
            or_(
                Position.hiring_manager_id == current_user.id,
                Position.hiring_manager_id.is_(None),
            )
        )
    else:
        query = query.filter(Position.hiring_manager_id == current_user.id)
    return query.count()

def get_pending_offers_for_resume(db: Session, resume_id: UUID) -> List[Offer]:
    return db.query(Offer).filter(
        Offer.resume_id == resume_id,
        Offer.status.in_([OfferStatus.DRAFT, OfferStatus.PENDING, OfferStatus.SENT])
    ).all()

def mark_expired_offers(db: Session) -> int:
    expired_offers = db.query(Offer).filter(
        Offer.status == OfferStatus.SENT,
        Offer.valid_until < datetime.utcnow()
    ).all()
    for offer in expired_offers:
        offer.status = OfferStatus.EXPIRED
    
    db.commit()
    return len(expired_offers)

def get_offer_by_token(db: Session, token: str) -> Optional[Dict[str, Any]]:
    offer = resolve_public_token(db, token, "offer").resource
    
    return {
        "id": str(offer.id),
        "resume_id": str(offer.resume_id),
        "position_id": str(offer.position_id),
        "candidate_name": offer.candidate_name,
        "candidate_email": offer.candidate_email,
        "salary_monthly": offer.salary_monthly,
        "salary_annual": offer.salary_annual,
        "salary_structure": offer.salary_structure,
        "position_title": offer.position_title,
        "department": offer.department,
        "report_to": offer.report_to,
        "work_location": offer.work_location,
        "work_hours": offer.work_hours,
        "onboard_date": offer.onboard_date,
        "probation_months": offer.probation_months,
        "benefits": offer.benefits,
        "bonus": offer.bonus,
        "special_terms": offer.special_terms,
        "notes": offer.notes,
        "valid_until": offer.valid_until,
        "status": offer.status.value,
        "sent_at": offer.sent_at,
        "created_at": offer.created_at,
        "position_info": {
            "id": str(offer.position.id),
            "title": offer.position.title,
            "department": offer.position.department,
            "location": offer.position.location,
            "salary_range": offer.position.salary_range
        } if offer.position else None,
        "resume_info": {
            "id": str(offer.resume.id),
            "candidate_name": offer.resume.candidate_name,
            "email": offer.resume.email,
            "match_score": offer.resume.match_score
        } if offer.resume else None
    }

def confirm_offer_by_token(
    db: Session, token: str, action: str, reason: Optional[str] = None,
    accepted_salary: Optional[float] = None,
    accepted_onboard_date: Optional[datetime] = None,
) -> Dict[str, Any]:
    offer = resolve_public_token(db, token, "offer").resource
    tenant_id = get_tenant_id(db)
    offer_id, resume_id = offer.id, offer.resume_id
    if offer.valid_until and datetime.utcnow() > offer.valid_until:
        db.execute(
            update(Offer).where(
                Offer.id == offer_id,
                Offer.tenant_id == tenant_id,
                Offer.status == OfferStatus.SENT,
            ).values(status=OfferStatus.EXPIRED)
        )
        revoke_public_tokens(db, tenant_id, "offer", offer_id)
        db.commit()
        return {"success": False, "error": "Offer expired"}

    if action == "accept":
        values = {"status": OfferStatus.ACCEPTED, "accepted_at": datetime.utcnow()}
        if accepted_salary is not None:
            values["salary_monthly"] = accepted_salary
        if accepted_onboard_date is not None:
            values["onboard_date"] = accepted_onboard_date
        resume_status, action_name = ResumeStatus.OFFER_ACCEPTED, "accepted"
    elif action == "reject":
        values = {
            "status": OfferStatus.REJECTED,
            "rejected_at": datetime.utcnow(),
            "rejected_reason": reason,
        }
        resume_status, action_name = ResumeStatus.OFFER_REJECTED, "rejected"
    else:
        return {"success": False, "error": "Invalid action"}

    transition = db.execute(
        update(Offer).where(
            Offer.id == offer_id,
            Offer.tenant_id == tenant_id,
            Offer.status == OfferStatus.SENT,
        ).values(**values)
    )
    if transition.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=404, detail="Public resource not found")
    db.execute(
        update(Resume).where(
            Resume.id == resume_id, Resume.tenant_id == tenant_id
        ).values(status=resume_status)
    )
    # Public replies use atomic bulk updates, so explicitly retain the same
    # actual-operation evidence that ORM paths collect in before_flush.
    from app.models.recruitment_quality import QualityAction, QualityBinding
    from app.services.recruitment_quality_service import subject
    binding = db.query(QualityBinding).filter(
        QualityBinding.subject_key == subject(offer.position_id, resume_id),
        QualityBinding.tenant_id == tenant_id,
    ).first()
    if binding:
        db.add(QualityAction(
            tenant_id=tenant_id, binding_id=binding.id, node_key=f"offer:{offer_id}",
            kind="offer_transition", actor_id=None, reason="候选人公开链接答复",
            details={"offer_id": str(offer_id), "old_status": "sent", "new_status": resume_status.value.removeprefix("offer_"),
                     "valid_until": offer.valid_until.isoformat() if offer.valid_until else None,
                     "onboard_date": offer.onboard_date.isoformat() if offer.onboard_date else None},
            occurred_at=datetime.now(timezone.utc),
        ))
    db.add(ResumeStatusEvent(
        tenant_id=tenant_id, resume_id=resume_id, old_status=ResumeStatus.OFFER_PENDING.value,
        new_status=resume_status.value, source="offer_public_response", source_id=offer_id,
        occurred_at=datetime.now(timezone.utc),
    ))
    revoke_public_tokens(db, tenant_id, "offer", offer_id)
    db.commit()
    return {"success": True, "action": action_name, "message": "Offer response recorded"}


def _confirm_offer_by_token_legacy(db: Session, token: str, action: str, reason: Optional[str] = None,
                           accepted_salary: Optional[float] = None, accepted_onboard_date: Optional[datetime] = None) -> Dict[str, Any]:
    offer = resolve_public_token(db, token, "offer").resource
    if not offer:
        return {"success": False, "error": "无效的确认链接"}
    
    if offer.status != OfferStatus.SENT:
        status_text = {
            OfferStatus.ACCEPTED: "已接受",
            OfferStatus.REJECTED: "已拒绝",
            OfferStatus.EXPIRED: "已过期",
            OfferStatus.WITHDRAWN: "已撤回",
            OfferStatus.DRAFT: "未发送",
            OfferStatus.PENDING: "待发送"
        }.get(offer.status, "未知状态")
        return {"success": False, "error": f"Offer当前状态为：{status_text}"}
    
    if offer.valid_until and datetime.utcnow() > offer.valid_until:
        offer.status = OfferStatus.EXPIRED
        db.commit()
        return {"success": False, "error": "Offer已过期"}
    
    if action == "accept":
        offer.status = OfferStatus.ACCEPTED
        offer.accepted_at = datetime.utcnow()
        if accepted_salary:
            offer.salary_monthly = accepted_salary
        if accepted_onboard_date:
            offer.onboard_date = accepted_onboard_date
        
        resume = db.query(Resume).filter(Resume.id == offer.resume_id).first()
        if resume:
            resume.status = ResumeStatus.OFFER_ACCEPTED
        
        db.commit()
        return {"success": True, "action": "accepted", "message": "您已成功接受Offer！"}
    
    elif action == "reject":
        offer.status = OfferStatus.REJECTED
        offer.rejected_at = datetime.utcnow()
        if reason:
            offer.rejected_reason = reason
        
        resume = db.query(Resume).filter(Resume.id == offer.resume_id).first()
        if resume:
            resume.status = ResumeStatus.OFFER_REJECTED
        
        db.commit()
        return {"success": True, "action": "rejected", "message": "您已拒绝此Offer。"}
    
    else:
        return {"success": False, "error": "无效的操作"}
