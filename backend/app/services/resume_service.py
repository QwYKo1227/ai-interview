from sqlalchemy.orm import Session, defer, joinedload, selectinload
from app.models.models import (
    Resume, Position, Interview, InterviewPanel, DepartmentReview, User, Offer, CodingTest,
    ResumeStatus, ScreeningResult, RejectReasonCategory, ReviewRecommendation, PositionStatus,
    InterviewStatus,
    UserRole, OfferStatus,
)
from app.schemas.resume import (
    ResumeCreate, ResumeUpdate, ScreeningResult as ScreeningResultSchema,
    ResumeStatus as ResumeStatusSchema, DepartmentReviewCreate,
    DepartmentReviewUpdate, HRDecisionCreate, DuplicateCheckRequest
)
from uuid import UUID, uuid4
from fastapi import UploadFile, HTTPException
from app.utils.file_storage import (
    delete_object_file, save_upload_file, stage_file_deletions,
    stored_file_path, tenant_resource_files, unlink_file_locations, UPLOAD_ROOT,
)
from app.models.file_models import StoredFile
from app.services.ai_service import analyze_resume, generate_resume_markdown
from app.services.document_parser import extract_document_text
from app.services.task_queue import get_task_queue
import docx
import PyPDF2
import os
from typing import List, Optional, Dict, Any
from datetime import datetime, timedelta, timezone
from sqlalchemy import or_, and_, func, update, delete
import json
import logging
import re
from app.core.observability import background_task_context

from app.config.tenant_session import get_tenant_id, tenant_session
from app.services.public_token_service import get_or_issue_reusable_public_token, revoke_public_tokens
from app.services.recruitment_access import scope_resume_query

logger = logging.getLogger(__name__)

MAX_RESUME_UPLOAD_SIZE_MB = 10
MAX_RESUME_UPLOAD_SIZE = MAX_RESUME_UPLOAD_SIZE_MB * 1024 * 1024


EXTRACTED_PROFILE_FIELDS = (
    "highest_degree",
    "school",
    "major",
    "years_of_experience",
    "recent_company",
)

INVALID_EXTRACTED_IDENTITY_VALUES = {
    "",
    "-",
    "n/a",
    "none",
    "null",
    "unknown",
    "未知",
    "未填写",
    "未提供",
    "未识别",
    "候选人",
    "candidate",
    "candidate name",
    "姓名",
    "解析中",
    "解析中...",
    "解析中…",
    "解析失败",
}


def _clean_extracted_identity(value: Any) -> str:
    normalized = str(value or "").strip()
    if normalized.casefold() in INVALID_EXTRACTED_IDENTITY_VALUES:
        return ""
    return normalized


def _normalize_candidate_name(value: Any) -> str:
    name = _clean_extracted_identity(value)
    if not name or len(name) > 80 or "\n" in name or "\r" in name:
        return ""
    return name


def _normalize_contact(value: Any) -> str:
    contact = _clean_extracted_identity(value)
    digits = re.sub(r"\D", "", contact)
    if not 7 <= len(digits) <= 15:
        return ""
    return digits


def _normalize_email(value: Any) -> str:
    email = _clean_extracted_identity(value).casefold()
    if not re.fullmatch(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", email, re.IGNORECASE):
        return ""
    return email


def _contact_appears_in_document(contact: str, content: str) -> bool:
    if not contact:
        return False
    candidates = {contact}
    if len(contact) == 11 and contact.startswith("1"):
        candidates.add(contact[1:])
    return any(
        any(candidate in re.sub(r"\D", "", line) for candidate in candidates)
        for line in content.splitlines()
    )


def _email_appears_in_document(email: str, content: str) -> bool:
    compact_content = re.sub(r"\s", "", content).casefold()
    return bool(email) and email in compact_content


def _unique_document_contact(content: str) -> str:
    matches = {
        re.sub(r"\D", "", match.group(1))
        for match in re.finditer(
            r"(?<!\d)(?:\+?86[\s-]?)?(1[3-9]\d(?:[\s-]?\d){8})(?!\d)",
            content,
        )
    }
    return next(iter(matches)) if len(matches) == 1 else ""


def _unique_document_email(content: str) -> str:
    matches = {
        match.group(0).casefold()
        for match in re.finditer(
            r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}",
            content,
            re.IGNORECASE,
        )
    }
    return next(iter(matches)) if len(matches) == 1 else ""


def _resolve_resume_identity(
    parsed_data: Dict[str, Any],
    content: str,
    user_identity: Dict[str, Any] | None = None,
) -> Dict[str, str]:
    """Resolve identity once: user fields, then grounded LLM fields, then exact fallbacks."""
    contact_value, email_value = extract_contact_details(parsed_data)
    candidate_name = _normalize_candidate_name(parsed_data.get("candidate_name"))
    contact = _normalize_contact(contact_value)
    email = _normalize_email(email_value)

    if contact and not _contact_appears_in_document(contact, content):
        contact = ""
    if email and not _email_appears_in_document(email, content):
        email = ""
    if not contact:
        contact = _unique_document_contact(content)
    if not email:
        email = _unique_document_email(content)

    supplied = user_identity or {}
    # Reparse payloads from older versions protect every field, including empty
    # values and the upload placeholder. Only usable identities may override
    # the freshly extracted values.
    supplied_name = _normalize_candidate_name(supplied.get("candidate_name"))
    supplied_contact = _normalize_contact(supplied.get("contact"))
    supplied_email = _normalize_email(supplied.get("email"))
    if supplied_name:
        candidate_name = supplied_name
    if supplied_contact:
        contact = supplied_contact
    if supplied_email:
        email = supplied_email

    return {
        "candidate_name": candidate_name,
        "contact": contact,
        "email": email,
    }


def extract_contact_details(parsed_data: Dict[str, Any]) -> tuple[str, str]:
    """Read contact details from both supported AI response shapes."""
    contact_info = parsed_data.get("contact_info")
    nested_contact = contact_info if isinstance(contact_info, dict) else {}

    contact = (
        nested_contact.get("phone")
        or nested_contact.get("contact")
        or parsed_data.get("contact")
        or parsed_data.get("phone")
        or ""
    )
    email = nested_contact.get("email") or parsed_data.get("email") or ""
    return str(contact), str(email)

def read_file_content(file_path: str) -> str:
    _, ext = os.path.splitext(file_path)
    content = ""
    try:
        if ext == '.docx':
            doc = docx.Document(file_path)
            content = '\n'.join([para.text for para in doc.paragraphs])
        elif ext == '.pdf':
            with open(file_path, 'rb') as f:
                reader = PyPDF2.PdfReader(f)
                for page in reader.pages:
                    content += page.extract_text()
        elif ext in ('.txt', '.md', '.markdown'):
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()
        else:
            print(f"Unsupported file type: {ext}")
    except Exception as error:
        logger.error("Resume file read failed (%s)", type(error).__name__)
    return content

from fastapi import BackgroundTasks

@background_task_context
def process_resume_task(tenant_id: UUID, resume_id: UUID, payload: Dict[str, Any]):
    with tenant_session(tenant_id) as db:
        return _process_resume_task(db, tenant_id, resume_id, payload)


AI_SCREENING_STATUSES = {
    ResumeStatus.PENDING_SCREENING,
    ResumeStatus.PENDING_REVIEW,
    ResumeStatus.AUTO_REJECTED_PENDING_REVIEW,
    ResumeStatus.WAITLIST,
}


def _can_refresh_ai_screening(db: Session, resume: Resume) -> bool:
    """Only AI-owned screening states may follow a new parsing result."""
    if (
        resume.status not in AI_SCREENING_STATUSES
        or resume.manual_screening_decision
        or resume.hr_review
        or resume.rejected_by
    ):
        return False
    return db.query(DepartmentReview.id).filter(
        DepartmentReview.resume_id == resume.id,
        or_(
            DepartmentReview.reviewed_position_id == resume.position_id,
            DepartmentReview.reviewed_position_id.is_(None),
        ),
    ).first() is None


def _process_resume_task(
    db: Session,
    tenant_id: UUID,
    resume_id: UUID,
    payload: Dict[str, Any],
):
    position_id = payload["position_id"]

    try:
        resume = db.query(Resume).filter(Resume.id == resume_id).first()
        if not resume:
            logger.warning(
                "Resume parse resource not found",
                extra={"tenant_id": str(tenant_id), "resource_id": str(resume_id)},
            )
            return
        resume.parse_status = "processing"
        resume.parse_error = None
        db.commit()

        file_path = resume.file_path
        if resume.file_id:
            stored = db.query(StoredFile).filter(StoredFile.id == resume.file_id).first()
            if stored:
                file_path = str(stored_file_path(stored))
        content = extract_document_text(file_path)
        if not content:
            resume.parse_status = "failed"
            resume.parse_error = "读取简历内容失败"
            db.commit()
            return

        resume.raw_text = content
        resume.resume_markdown = content

        position = db.query(Position).filter(Position.id == position_id).first()
        if not position:
            resume.parse_status = "failed"
            resume.parse_error = "未找到对应岗位"
            db.commit()
            return

        position_desc = f"{position.title}\n{position.description}\n{position.requirements}"

        # 获取其他相近岗位（状态为 OPEN 或 PUBLISHED，排除当前岗位）
        other_positions = db.query(Position).filter(
            Position.id != position_id,
            Position.deleted_at.is_(None),
            Position.status.in_([PositionStatus.OPEN, PositionStatus.PUBLISHED])
        ).limit(5).all()

        # 构建其他岗位信息字符串
        other_positions_info = ""
        if other_positions:
            positions_list = []
            for pos in other_positions:
                pos_info = {
                    "position_id": str(pos.id),
                    "position_title": pos.title,
                    "description": pos.description[:500] if pos.description else "",
                    "requirements": pos.requirements[:300] if pos.requirements else "",
                    "department": pos.department or "",
                }
                positions_list.append(pos_info)
            other_positions_info = json.dumps(positions_list, ensure_ascii=False)
        else:
            other_positions_info = "暂无其他相近岗位"

        parsed_data = analyze_resume(
            content, position_desc, other_positions_info, db=db
        )

        # 解析 AI 返回结果，兼容多种格式
        if not parsed_data:
            # Propagate failure so TaskQueue performs its bounded retries and
            # marks the record failed only after those attempts are exhausted.
            raise RuntimeError("AI analysis failed")

        # 提取 match_score（可能在顶层或在 main_job_evaluation/main_position_match 中）
        match_score = parsed_data.get("match_score")
        if match_score is None:
            main_eval = parsed_data.get("main_job_evaluation") or parsed_data.get("main_position_match") or {}
            match_score = main_eval.get("match_score", 0)
        if match_score is None:
            match_score = 0

        # 提取 ai_review
        ai_review = parsed_data.get("ai_review", "")
        if not ai_review:
            main_eval = parsed_data.get("main_job_evaluation") or parsed_data.get("main_position_match") or {}
            analysis = main_eval.get("analysis", {})
            if isinstance(analysis, dict):
                advantages = analysis.get("advantages", [])
                disadvantages = analysis.get("disadvantages", [])
                summary = analysis.get("summary", "")
                ai_review_parts = []
                if advantages:
                    ai_review_parts.append("### ✅ 优势\n- " + "\n- ".join(advantages))
                if disadvantages:
                    ai_review_parts.append("### ⚠️ 不足\n- " + "\n- ".join(disadvantages))
                if summary:
                    ai_review_parts.append("### 💡 综合建议\n" + summary)
                ai_review = "\n\n".join(ai_review_parts)
            elif isinstance(analysis, str):
                # analysis 是字符串的情况
                ai_review = f"### 💡 分析\n{analysis}"
            if not ai_review and parsed_data.get("recommendation"):
                ai_review = "### 💡 综合建议\n" + parsed_data.get("recommendation", "")

        protected_fields = set(payload.get("protected_identity_fields") or ())
        if payload.get("use_user_info", False):
            # Compatibility for tasks queued by an older application version.
            protected_fields.update({"candidate_name", "contact", "email"})
        user_identity = {
            field: getattr(resume, field)
            for field in protected_fields
            if field in {"candidate_name", "contact", "email"}
        }
        identity = _resolve_resume_identity(parsed_data, content, user_identity)
        candidate_name = identity["candidate_name"]
        contact = identity["contact"]
        email = identity["email"]

        for field, value in identity.items():
            if value:
                parsed_data[field] = value
            else:
                parsed_data.pop(field, None)

        # 提取其他岗位匹配信息
        other_matches = parsed_data.get("other_position_matches", [])

        # 更新简历信息
        resume.parsed_data = parsed_data
        resume.match_score = match_score if isinstance(match_score, int) else 0
        update_screening_state = (
            not payload.get("preserve_workflow_state")
            and _can_refresh_ai_screening(db, resume)
        )
        resume.ai_review = ai_review

        # 存储其他岗位匹配信息
        if other_matches:
            resume.other_position_matches = other_matches

        resume.candidate_name = candidate_name or "未识别"
        resume.contact = contact or None
        resume.email = email or None

        resume.parse_status = "success"
        resume.parse_error = None
        resume.parsed_at = datetime.utcnow()

        # 根据主岗位匹配分数和其他岗位匹配情况决定状态
        has_better_match = False
        if other_matches:
            for match in other_matches:
                if match.get("is_better_match") or match.get("match_score", 0) >= 70:
                    has_better_match = True
                    break

        if update_screening_state:
            if resume.match_score >= 60:
                resume.status = ResumeStatus.PENDING_REVIEW
                resume.screening_result = ScreeningResult.PASSED
            elif has_better_match:
                # 有更适合的其他岗位，设为备选状态
                resume.status = ResumeStatus.WAITLIST
                resume.screening_result = ScreeningResult.WAITLIST
            else:
                resume.status = ResumeStatus.AUTO_REJECTED_PENDING_REVIEW
                resume.screening_result = ScreeningResult.REJECTED

        db.commit()

    except Exception:
        db.rollback()
        raise RuntimeError("resume parsing failed") from None


@background_task_context
def on_resume_parse_failure(tenant_id: UUID, resume_id: UUID, error: str):
    with tenant_session(tenant_id) as db:
        return _on_resume_parse_failure(db, resume_id, error)


def _on_resume_parse_failure(db: Session, resume_id: UUID, error: str):
    try:
        resume = db.query(Resume).filter(Resume.id == resume_id).first()
        if resume:
            resume.parse_status = "failed"
            resume.parse_error = f"解析失败（重试后）: {error[:400]}"
            db.commit()
            print(f"[TaskQueue] Updated resume {resume_id} status to failed")
    except Exception:
        print("[TaskQueue] Failed to update resume status")


@background_task_context
def process_resume_background(
    tenant_id: UUID,
    resume_id: UUID,
    position_id: UUID,
    protected_identity_fields: List[str] | None = None,
    preserve_workflow_state: bool = False,
):
    queue = get_task_queue()
    queue.submit(
        tenant_id=tenant_id,
        resource_id=resume_id,
        task_id=str(resume_id),
        task_type="resume_parse",
        payload={
            "tenant_id": tenant_id,
            "resume_id": resume_id,
            "position_id": position_id,
            "protected_identity_fields": protected_identity_fields or [],
            "preserve_workflow_state": preserve_workflow_state,
        },
        callback=process_resume_task,
        on_failure=on_resume_parse_failure,
    )

def upload_resume(db: Session, file: UploadFile, position_id: UUID, background_tasks: BackgroundTasks,
                  candidate_name: str = None, email: str = None, contact: str = None):
    """
    上传简历
    - 公开链接上传时，candidate_name/email/contact 由应聘者填写，解析时不会覆盖
    - 后台上传时，这些字段为空，解析时会从简历中提取
    """
    position = db.query(Position).filter(
        Position.id == position_id,
        Position.deleted_at.is_(None),
        Position.status.in_([PositionStatus.OPEN, PositionStatus.PUBLISHED]),
    ).first()
    if not position:
        raise HTTPException(status_code=400, detail="当前岗位不接收新简历")

    tenant_id = get_tenant_id(db)
    try:
        stored = save_upload_file(
            file,
            tenant_id,
            "resumes",
            resource_type="resume",
            max_size=MAX_RESUME_UPLOAD_SIZE,
        )
    except ValueError as exc:
        if str(exc) == "uploaded file is too large":
            raise HTTPException(
                status_code=413,
                detail=(
                    f"单个简历文件不能超过 "
                    f"{MAX_RESUME_UPLOAD_SIZE_MB} MB"
                ),
            ) from exc
        raise

    # 2. Create initial record
    # 如果有应聘者填写的信息，直接使用；否则显示"解析中..."
    db_resume = Resume(
        tenant_id=position.tenant_id,
        id=uuid4(),
        file_path=f"/api/files/{stored.id}",
        file_id=stored.id,
        position_id=position_id,
        status=ResumeStatus.PENDING_SCREENING,
        candidate_name=candidate_name or "解析中...",
        email=email or None,
        contact=contact or None,
        parse_status="processing",
    )

    stored.resource_id = db_resume.id
    db.add_all([stored, db_resume])
    try:
        db.commit()
    except Exception:
        db.rollback()
        delete_object_file(UPLOAD_ROOT, tenant_id, stored.object_key)
        raise
    db.refresh(db_resume)

    # 3. Protect only identity fields actually supplied by the applicant.
    protected_identity_fields = [
        field
        for field, value in (
            ("candidate_name", candidate_name),
            ("email", email),
            ("contact", contact),
        )
        if str(value or "").strip()
    ]
    background_tasks.add_task(
        process_resume_background,
        db_resume.tenant_id,
        db_resume.id,
        position_id,
        protected_identity_fields,
    )

    return db_resume


def upload_public_resume(
    db: Session, file: UploadFile, position_id: UUID,
    background_tasks: BackgroundTasks, candidate_name: str = None,
    email: str = None, contact: str = None,
):
    position = db.query(Position).filter(
        Position.id == position_id,
        Position.deleted_at.is_(None),
        Position.status == PositionStatus.PUBLISHED,
    ).first()
    if position is None:
        raise HTTPException(status_code=404, detail="Public resource not found")
    return upload_resume(
        db, file, position_id, background_tasks, candidate_name, email, contact
    )

def batch_upload_resumes(db: Session, files: List[UploadFile], position_id: UUID, background_tasks: BackgroundTasks):
    from app.services.tenant_reference_service import require_tenant_entity

    require_tenant_entity(db, Position, position_id, "Position not found")
    uploaded_resumes = []
    for file in files:
        resume = upload_resume(db, file, position_id, background_tasks)
        uploaded_resumes.append(resume)
    return uploaded_resumes

def reparse_resume(db: Session, resume_id: UUID, background_tasks: BackgroundTasks):
    resume = db.query(Resume).filter(Resume.id == resume_id).first()
    if not resume:
        return None
    if not resume.position_id:
        raise HTTPException(status_code=400, detail="Resume missing position_id")

    preserve_workflow_state = not _can_refresh_ai_screening(db, resume)
    protected_identity_fields = [
        field
        for field, normalize in (
            ("candidate_name", _normalize_candidate_name),
            ("contact", _normalize_contact),
            ("email", _normalize_email),
        )
        if normalize(getattr(resume, field))
    ]

    resume.parse_status = "processing"
    resume.parse_error = None
    resume.parsed_at = None
    resume.parsed_data = None
    resume.match_score = None
    resume.ai_review = None
    db.commit()
    db.refresh(resume)

    background_tasks.add_task(
        process_resume_background,
        resume.tenant_id,
        resume.id,
        resume.position_id,
        protected_identity_fields,
        preserve_workflow_state,
    )
    return resume


COMPLETED_PARSE_STATUSES = ("success", "completed")
INVALID_DUPLICATE_IDENTITY_VALUES = {
    "",
    "-",
    "n/a",
    "none",
    "unknown",
    "未知",
    "未填写",
    "未识别",
    "解析中...",
    "解析失败",
}


def _duplicate_identity(resume: Resume) -> Optional[tuple[str, str]]:
    """Return the exact, trim-only identity used for duplicate resume grouping."""
    if resume.parse_status not in COMPLETED_PARSE_STATUSES:
        return None

    candidate_name = (resume.candidate_name or "").strip()
    contact = (resume.contact or "").strip()
    if (
        candidate_name.casefold() in INVALID_DUPLICATE_IDENTITY_VALUES
        or contact.casefold() in INVALID_DUPLICATE_IDENTITY_VALUES
    ):
        return None
    return candidate_name, contact


def _annotate_duplicate_resume_counts(
    db: Session, resumes: List[Resume]
) -> List[Resume]:
    """Attach duplicate counts without expanding every row with history details."""
    identities = {
        (resume.tenant_id, identity[0], identity[1])
        for resume in resumes
        if (identity := _duplicate_identity(resume)) is not None
    }
    counts: Dict[tuple[UUID, str, str], int] = {}

    if identities:
        conditions = [
            and_(
                Resume.tenant_id == tenant_id,
                func.trim(Resume.candidate_name) == candidate_name,
                func.trim(Resume.contact) == contact,
                Resume.parse_status.in_(COMPLETED_PARSE_STATUSES),
            )
            for tenant_id, candidate_name, contact in identities
        ]
        rows = (
            db.query(
                Resume.tenant_id,
                func.trim(Resume.candidate_name),
                func.trim(Resume.contact),
                func.count(Resume.id),
            )
            .filter(or_(*conditions))
            .group_by(
                Resume.tenant_id,
                func.trim(Resume.candidate_name),
                func.trim(Resume.contact),
            )
            .all()
        )
        counts = {
            (tenant_id, candidate_name, contact): count
            for tenant_id, candidate_name, contact, count in rows
        }

    for resume in resumes:
        identity = _duplicate_identity(resume)
        resume.duplicate_resume_count = (
            counts.get((resume.tenant_id, identity[0], identity[1]), 1)
            if identity
            else 1
        )
    return resumes


def get_resumes(
    db: Session,
    skip: int = 0,
    limit: int | None = None,
    candidate_name: str = None,
    status: str = None,
    position_id: UUID = None,
    reviewer_id: UUID = None,
    current_user: User | None = None,
):
    query = scope_resume_query(
        db.query(Resume).options(
            defer(Resume.raw_text), defer(Resume.resume_markdown),
            selectinload(Resume.position), selectinload(Resume.department_reviews),
        ), current_user,
    )

    if candidate_name:
        query = query.filter(Resume.candidate_name.ilike(f"%{candidate_name}%"))

    if status:
        query = query.filter(Resume.status == status)

    if position_id:
        query = query.filter(Resume.position_id == position_id)

    if reviewer_id:
        query = query.filter(
            Resume.department_reviews.any(
                and_(
                    DepartmentReview.reviewer_id == reviewer_id,
                    DepartmentReview.is_completed.is_(False),
                )
            )
        )

    query = query.order_by(Resume.created_at.desc())

    query = query.offset(skip)
    if limit is not None:
        query = query.limit(limit)
    resumes = query.all()
    return _annotate_duplicate_resume_counts(db, resumes)

def get_resume(db: Session, resume_id: UUID):
    return db.query(Resume).options(joinedload(Resume.position)).filter(Resume.id == resume_id).first()


def get_duplicate_resumes(db: Session, resume_id: UUID) -> Optional[List[Resume]]:
    """Return other parsed resumes with the same trim-only name and contact."""
    resume = db.query(Resume).filter(Resume.id == resume_id).first()
    if resume is None:
        return None

    identity = _duplicate_identity(resume)
    if identity is None:
        return []

    candidate_name, contact = identity
    return (
        db.query(Resume)
        .options(joinedload(Resume.position))
        .filter(
            Resume.id != resume.id,
            Resume.tenant_id == resume.tenant_id,
            func.trim(Resume.candidate_name) == candidate_name,
            func.trim(Resume.contact) == contact,
            Resume.parse_status.in_(COMPLETED_PARSE_STATUSES),
        )
        .order_by(Resume.created_at.desc())
        .all()
    )


def update_resume(db: Session, resume_id: UUID, resume: ResumeUpdate):
    db_resume = db.query(Resume).filter(Resume.id == resume_id).first()
    if not db_resume:
        return None
    
    update_data = resume.dict(exclude_unset=True)
    requested_status = update_data.get("status")
    if requested_status == ResumeStatus.DEPARTED:
        raise HTTPException(status_code=409, detail="已离职状态只能通过Offer登记离职产生")
    if db_resume.status == ResumeStatus.DEPARTED and requested_status is not None:
        raise HTTPException(status_code=409, detail="已离职是终态，不能直接修改简历状态")
    extracted_profile_updates = {
        key: update_data.pop(key)
        for key in EXTRACTED_PROFILE_FIELDS
        if key in update_data
    }

    if extracted_profile_updates:
        parsed_data = dict(db_resume.parsed_data or {})
        parsed_data.update(extracted_profile_updates)
        db_resume.parsed_data = parsed_data

    if "status" in update_data or "screening_result" in update_data:
        db_resume.manual_screening_decision = True

    for key, value in update_data.items():
        setattr(db_resume, key, value)
    
    db.commit()
    db.refresh(db_resume)
    return db_resume

def delete_resume(db: Session, resume_id: UUID):
    db_resume = db.query(Resume).filter(Resume.id == resume_id).first()
    if not db_resume:
        return None

    tenant_id = db_resume.tenant_id
    file_records = tenant_resource_files(db, tenant_id, "resume", resume_id, "resumes")
    # Get interview IDs for this resume
    interview_ids = [i.id for i in db.query(Interview).filter(Interview.resume_id == resume_id).all()]
    for interview_id in interview_ids:
        file_records.extend(tenant_resource_files(
            db, tenant_id, "interview", interview_id, "interview_audio"
        ))

    # Delete associated interview panels first (due to foreign key constraint)
    if interview_ids:
        panels = db.query(InterviewPanel).filter(InterviewPanel.interview_id.in_(interview_ids)).all()
        for panel in panels:
            db.delete(panel)

    # Delete associated interviews
    interviews = db.query(Interview).filter(Interview.resume_id == resume_id).all()
    for interview in interviews:
        db.delete(interview)

    # Delete associated department reviews
    department_reviews = db.query(DepartmentReview).filter(DepartmentReview.resume_id == resume_id).all()
    for review in department_reviews:
        db.delete(review)

    # Delete associated offers
    offers = db.query(Offer).filter(Offer.resume_id == resume_id).all()
    for offer in offers:
        db.delete(offer)

    # Preserve assessments while removing their reference to the deleted resume.
    coding_tests = db.query(CodingTest).filter(
        CodingTest.tenant_id == tenant_id,
        CodingTest.resume_id == resume_id,
    ).all()
    for coding_test in coding_tests:
        coding_test.resume_id = None

    # Solution: Eager load position before deletion, so it's in memory.
    # Re-query with options
    db_resume = db.query(Resume).options(joinedload(Resume.position)).filter(Resume.id == resume_id).first()

    db.delete(db_resume)
    try:
        # Remove all business references before deleting their stored-file metadata.
        db.flush()
        file_locations = stage_file_deletions(db, file_records)
        db.commit()
    except Exception:
        db.rollback()
        raise
    unlink_file_locations(file_locations, root=UPLOAD_ROOT)
    return db_resume


# ==================== 简历查重 ====================

def check_duplicate_resume(db: Session, email: Optional[str], contact: Optional[str], position_id: UUID) -> Optional[Resume]:
    """
    检查同一岗位下是否存在相同邮箱或手机号的简历
    返回已存在的简历或 None
    """
    position = db.query(Position).filter(Position.id == position_id).first()
    if position is None:
        raise HTTPException(status_code=404, detail="岗位不存在")

    conditions = []

    if email:
        conditions.append(Resume.email == email.strip().lower())

    if contact:
        conditions.append(Resume.contact == contact.strip())

    if not conditions:
        return None

    # 查找同一岗位下邮箱或手机号匹配的简历
    existing = db.query(Resume).filter(
        Resume.position_id == position_id,
        or_(*conditions)
    ).first()

    return existing


# ==================== 部门评审 ====================

def get_public_review_payload(db: Session, review: DepartmentReview) -> Dict[str, Any]:
    if review.is_completed:
        return {"completed": True}

    resume = db.query(Resume).options(joinedload(Resume.position)).filter(
        Resume.id == review.resume_id
    ).first()
    if resume is None:
        raise HTTPException(status_code=404, detail="Public resource not found")
    return {
        "completed": False,
        "resume": {
            "id": str(resume.id), "candidate_name": resume.candidate_name,
            "email": resume.email, "contact": resume.contact,
            "match_score": resume.match_score, "ai_review": resume.ai_review,
            "hr_review": resume.hr_review,
            "resume_markdown": resume.resume_markdown, "parsed_data": resume.parsed_data,
            "file_available": resume.file_id is not None,
            "status": resume.status.value if resume.status else None,
            "position": {
                "id": str(resume.position.id), "title": resume.position.title,
                "description": resume.position.description,
                "requirements": resume.position.requirements,
            } if resume.position else None,
        },
        "existing_review": {
            "id": str(review.id), "technical_score": review.technical_score,
            "experience_score": review.experience_score,
            "overall_score": review.overall_score,
            "recommendation": review.recommendation, "comment": review.comment,
            "is_completed": review.is_completed,
        },
    }


def get_public_review_file(db: Session, review: DepartmentReview) -> StoredFile:
    if review.is_completed:
        raise HTTPException(status_code=404, detail="Public resource not found")
    resume = db.query(Resume).filter(
        Resume.id == review.resume_id,
        Resume.tenant_id == review.tenant_id,
    ).first()
    if resume is None or resume.file_id is None:
        raise HTTPException(status_code=404, detail="Public resource not found")
    record = db.query(StoredFile).filter(
        StoredFile.id == resume.file_id,
        StoredFile.tenant_id == review.tenant_id,
        StoredFile.resource_type == "resume",
        StoredFile.resource_id == resume.id,
    ).first()
    if record is None:
        raise HTTPException(status_code=404, detail="Public resource not found")
    return record


def submit_public_department_review(
    db: Session, review: DepartmentReview, *, technical_score: int | None,
    experience_score: int | None, overall_score: int | None,
    recommendation: str | None, comment: str | None,
) -> Dict[str, str]:
    tenant_id = get_tenant_id(db)
    review_id, resume_id = review.id, review.resume_id
    resume = db.query(Resume).filter(Resume.id == resume_id).first()
    if resume is None:
        raise HTTPException(status_code=404, detail="Public resource not found")
    from app.services.recruitment_quality_service import validate_public_review
    validate_public_review(db, resume, review, recommendation=recommendation,
                           comment=comment, overall_score=overall_score)
    transition = db.execute(
        update(DepartmentReview).where(
            DepartmentReview.id == review_id,
            DepartmentReview.tenant_id == tenant_id,
            DepartmentReview.is_completed.is_(False),
        ).values(
            technical_score=technical_score,
            experience_score=experience_score,
            overall_score=overall_score,
            recommendation=recommendation,
            comment=comment,
            is_completed=True,
            updated_at=datetime.utcnow(),
            completed_at=datetime.utcnow(),
        )
    )
    if transition.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=404, detail="Public resource not found")
    incomplete = db.query(DepartmentReview).filter(
        DepartmentReview.resume_id == resume_id,
        DepartmentReview.is_completed.is_(False),
    ).count()
    if incomplete == 0:
        db.execute(
            update(Resume).where(
                Resume.id == resume_id, Resume.tenant_id == tenant_id
            ).values(status=ResumeStatus.PENDING_HR_DECISION)
        )
    db.commit()
    return {"message": "Review submitted", "review_id": str(review_id)}


def create_department_review(db: Session, resume_id: UUID, reviewer_id: UUID) -> DepartmentReview:
    """
    创建部门评审记录（指派评审人）
    """
    # 检查简历是否存在
    resume = db.query(Resume).filter(Resume.id == resume_id).first()
    if not resume:
        raise HTTPException(status_code=404, detail="简历不存在")

    reviewer = db.query(User).filter(User.id == reviewer_id).first()
    if reviewer is None:
        raise HTTPException(status_code=404, detail="评审人不存在")

    # 检查是否已经指派过该评审人
    existing = db.query(DepartmentReview).filter(
        DepartmentReview.resume_id == resume_id,
        DepartmentReview.reviewer_id == reviewer_id,
        or_(
            DepartmentReview.reviewed_position_id == resume.position_id,
            DepartmentReview.reviewed_position_id.is_(None),
        ),
    ).first()

    if existing:
        raise HTTPException(status_code=400, detail="该评审人已被指派")

    # 创建评审记录
    review = DepartmentReview(
        tenant_id=resume.tenant_id,
        resume_id=resume_id,
        reviewer_id=reviewer_id,
        reviewed_position_id=resume.position_id,
        reviewed_position_title=resume.position.title if resume.position else None,
        is_completed=False
        # 不设置 recommendation 默认值，让它为 None
    )
    db.add(review)
    db.commit()
    db.refresh(review)
    review.public_token = get_or_issue_reusable_public_token(
        db,
        review.tenant_id,
        "department_review",
        review.id,
        lifetime=timedelta(days=14),
    )

    # 更新简历状态为待部门评审
    if resume.status == ResumeStatus.PENDING_REVIEW:
        # 首次指派评审人时，更新状态
        resume.status = ResumeStatus.PENDING_DEPT_REVIEW
        db.commit()

    return review


def delete_department_reviewer(
    db: Session, resume_id: UUID, review_id: UUID,
) -> Dict[str, str]:
    """Remove an unfinished assignment and reconcile the screening state atomically."""
    resume = (
        db.query(Resume).filter(Resume.id == resume_id)
        .populate_existing().with_for_update().first()
    )
    if resume is None:
        raise HTTPException(status_code=404, detail="简历不存在")
    if resume.status != ResumeStatus.PENDING_DEPT_REVIEW:
        raise HTTPException(status_code=400, detail="仅待部门评审的简历可删除评审人")

    review = db.query(DepartmentReview).filter(
        DepartmentReview.id == review_id,
        DepartmentReview.resume_id == resume_id,
        DepartmentReview.tenant_id == resume.tenant_id,
    ).first()
    if review is None:
        raise HTTPException(status_code=404, detail="评审记录不存在")
    if review.is_completed:
        raise HTTPException(status_code=400, detail="已完成的评审不可删除评审人")

    try:
        # Keep a concurrently completed review even if it was pending when loaded.
        deleted = db.execute(
            delete(DepartmentReview).where(
                DepartmentReview.id == review_id,
                DepartmentReview.resume_id == resume_id,
                DepartmentReview.tenant_id == resume.tenant_id,
                DepartmentReview.is_completed.is_(False),
            ).execution_options(synchronize_session="fetch")
        )
        if deleted.rowcount != 1:
            raise HTTPException(status_code=409, detail="评审记录已变更，请刷新后重试")
        revoke_public_tokens(db, resume.tenant_id, "department_review", review_id)

        remaining = db.query(DepartmentReview).filter(
            DepartmentReview.resume_id == resume_id,
            DepartmentReview.tenant_id == resume.tenant_id,
        ).all()
        if not remaining:
            resume.status = ResumeStatus.PENDING_REVIEW
        elif all(record.is_completed for record in remaining):
            resume.status = ResumeStatus.PENDING_HR_DECISION
        else:
            resume.status = ResumeStatus.PENDING_DEPT_REVIEW
        new_status = resume.status
        db.commit()
    except Exception:
        db.rollback()
        raise

    if new_status == ResumeStatus.PENDING_HR_DECISION:
        _send_hr_review_notification(db, resume, remaining)
    return {"message": "部门评审人已删除", "status": new_status.value}


def reassign_department_reviewer(
    db: Session,
    resume_id: UUID,
    review_id: UUID,
    reviewer_id: UUID,
) -> DepartmentReview:
    review = db.query(DepartmentReview).filter(
        DepartmentReview.id == review_id,
        DepartmentReview.resume_id == resume_id,
    ).first()
    if review is None:
        raise HTTPException(status_code=404, detail="评审记录不存在")
    if review.is_completed:
        raise HTTPException(status_code=400, detail="已完成的评审不可修改评审人")

    reviewer = db.query(User).filter(User.id == reviewer_id).first()
    if reviewer is None:
        raise HTTPException(status_code=404, detail="评审人不存在")

    duplicate = db.query(DepartmentReview).filter(
        DepartmentReview.resume_id == resume_id,
        DepartmentReview.reviewer_id == reviewer_id,
        DepartmentReview.id != review_id,
        DepartmentReview.reviewed_position_id == review.reviewed_position_id,
    ).first()
    if duplicate is not None:
        raise HTTPException(status_code=400, detail="该评审人已被指派")

    review.reviewer_id = reviewer_id
    review.last_reminded_at = None
    review.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(review)
    review.public_token = reissue_department_review_link(
        db, resume_id, review_id, force_rotate=True
    )
    return review


def reissue_department_review_link(
    db: Session,
    resume_id: UUID,
    review_id: UUID,
    *,
    force_rotate: bool = False,
) -> str:
    review = db.query(DepartmentReview).filter(
        DepartmentReview.id == review_id,
        DepartmentReview.resume_id == resume_id,
    ).first()
    if review is None:
        raise HTTPException(status_code=404, detail="评审记录不存在")

    return get_or_issue_reusable_public_token(
        db,
        review.tenant_id,
        "department_review",
        review.id,
        lifetime=timedelta(days=14),
        force_rotate=force_rotate,
    )


def get_department_reviews(db: Session, resume_id: UUID) -> List[DepartmentReview]:
    """
    获取简历的所有部门评审记录
    """
    reviews = db.query(DepartmentReview).options(
        joinedload(DepartmentReview.reviewer)
    ).filter(DepartmentReview.resume_id == resume_id).all()
    return reviews


def get_assigned_department_reviews(
    db: Session,
    reviewer_id: UUID,
    *,
    completed: bool = False,
    page: int = 1,
    page_size: int = 10,
    search: Optional[str] = None,
) -> Dict[str, Any]:
    base_query = (
        db.query(DepartmentReview)
        .join(Resume, DepartmentReview.resume_id == Resume.id)
        .outerjoin(Position, Resume.position_id == Position.id)
        .options(
            joinedload(DepartmentReview.resume).joinedload(Resume.position)
        )
        .filter(DepartmentReview.reviewer_id == reviewer_id)
    )
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        base_query = base_query.filter(
            or_(
                Resume.candidate_name.ilike(pattern),
                DepartmentReview.reviewed_position_title.ilike(pattern),
                Position.title.ilike(pattern),
            )
        )

    pending_total = base_query.filter(
        DepartmentReview.is_completed.is_(False)
    ).count()
    completed_total = base_query.filter(
        DepartmentReview.is_completed.is_(True)
    ).count()
    total = completed_total if completed else pending_total
    total_pages = (total + page_size - 1) // page_size

    order_column = (
        func.coalesce(
            DepartmentReview.completed_at,
            DepartmentReview.updated_at,
            DepartmentReview.created_at,
        ).desc()
        if completed
        else DepartmentReview.created_at.desc()
    )
    reviews = (
        base_query.filter(DepartmentReview.is_completed.is_(completed))
        .order_by(order_column, DepartmentReview.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    items = [
        {
            "review_id": review.id,
            "resume_id": review.resume_id,
            "candidate_name": review.resume.candidate_name,
            "position_title": review.reviewed_position_title or (
                review.resume.position.title if review.resume.position is not None else None
            ),
            "match_score": review.resume.match_score,
            "status": review.resume.status,
            "is_completed": review.is_completed,
            "overall_score": review.overall_score,
            "recommendation": review.recommendation,
            "created_at": review.created_at,
            "completed_at": review.completed_at or (
                review.updated_at if review.is_completed else None
            ),
        }
        for review in reviews
        if review.resume is not None
    ]
    return {
        "items": items,
        "total": total,
        "pending_total": pending_total,
        "completed_total": completed_total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def complete_department_review(db: Session, resume_id: UUID, review_id: UUID, reviewer_id: UUID, review_data: DepartmentReviewUpdate) -> DepartmentReview:
    """
    完成部门评审
    """
    review = db.query(DepartmentReview).filter(
        DepartmentReview.id == review_id,
        DepartmentReview.resume_id == resume_id,
        DepartmentReview.reviewer_id == reviewer_id
    ).first()

    if not review:
        raise HTTPException(status_code=404, detail="评审记录不存在")

    if review.is_completed:
        raise HTTPException(status_code=400, detail="该评审已完成，不可修改")

    # 更新评审数据
    update_data = review_data.dict(exclude_unset=True)
    for key, value in update_data.items():
        setattr(review, key, value)

    review.is_completed = True
    review.updated_at = datetime.utcnow()
    review.completed_at = review.updated_at

    db.commit()
    db.refresh(review)

    # 检查是否所有评审人都已完成
    _check_and_update_resume_status(db, review.resume_id)

    return review


def _check_and_update_resume_status(db: Session, resume_id: UUID):
    """
    检查所有评审人是否已完成，如果是则更新简历状态并发送HR通知邮件
    """
    reviews = db.query(DepartmentReview).filter(
        DepartmentReview.resume_id == resume_id
    ).all()

    if not reviews:
        return

    all_completed = all(r.is_completed for r in reviews)

    if all_completed:
        resume = db.query(Resume).filter(Resume.id == resume_id).first()
        if resume:
            resume.status = ResumeStatus.PENDING_HR_DECISION
            db.commit()
            
            _send_hr_review_notification(db, resume, reviews)


def _send_hr_review_notification(db: Session, resume: Resume, reviews: List[DepartmentReview]):
    """
    发送HR审核通知邮件
    """
    try:
        from app.services.mail_service import MailService
        from app.services.system_config_service import get_system_config
        
        position = resume.position
        if position is None or position.hiring_manager_id is None:
            return

        hr_users = db.query(User).filter(
            User.id == position.hiring_manager_id,
            User.role.in_([UserRole.ADMIN, UserRole.HR]),
            User.is_active.is_(True),
        ).all()
        
        if not hr_users:
            return
        
        mail_service = MailService(db)
        if not mail_service.config.is_valid():
            return
        
        system_config = get_system_config(db)
        frontend_url = system_config.frontend_url if system_config else "http://localhost:5173"
        
        recommend_count = sum(1 for r in reviews if r.recommendation == ReviewRecommendation.RECOMMEND)
        not_recommend_count = sum(1 for r in reviews if r.recommendation == ReviewRecommendation.NOT_RECOMMEND)
        
        overall_scores = [r.overall_score for r in reviews if r.overall_score is not None]
        avg_score = sum(overall_scores) / len(overall_scores) if overall_scores else 0
        
        for hr in hr_users:
            if not hr.email:
                continue
                
            review_url = f"{frontend_url}/resumes/{resume.id}"
            
            subject = f"【HR审核通知】部门评审完成 - {resume.candidate_name}"
            
            html_content = f"""
            <html>
            <body style="font-family: Arial, sans-serif; line-height: 1.6; color: #333;">
                <div style="max-width: 600px; margin: 0 auto; padding: 20px;">
                    <h2 style="color: #1890ff;">HR 审核通知</h2>
                    <p>尊敬的 {hr.full_name or 'HR'}，</p>
                    <p>候选人 <strong>{resume.candidate_name}</strong> 的部门评审已完成，请进行最终审核：</p>
                    
                    <div style="background-color: #f5f5f5; padding: 15px; border-radius: 5px; margin: 20px 0;">
                        <p><strong>应聘岗位：</strong>{position.title if position else '未知'}</p>
                        <p><strong>匹配度评分：</strong>{resume.match_score}分</p>
                        <p><strong>部门评审结果：</strong></p>
                        <ul>
                            <li>推荐：{recommend_count}人</li>
                            <li>不推荐：{not_recommend_count}人</li>
                            <li>平均综合评分：{avg_score:.1f}分</li>
                        </ul>
                    </div>
                    
                    <p>请点击下方链接查看详情并进行最终决策：</p>
                    <p style="text-align: center; margin: 30px 0;">
                        <a href="{review_url}" style="background-color: #52c41a; color: white; padding: 12px 24px; text-decoration: none; border-radius: 5px; display: inline-block;">立即审核</a>
                    </p>
                    
                    <p style="color: #999; font-size: 12px;">此邮件由系统自动发送，请勿直接回复。</p>
                </div>
            </body>
            </html>
            """
            
            mail_service._send_email(hr.email, subject, html_content)
            
    except Exception as error:
        logger.error(
            "HR review notification failed (%s)", type(error).__name__
        )


def aggregate_department_reviews(db: Session, resume_id: UUID) -> Dict[str, Any]:
    """
    聚合多人评审结果
    """
    resume = db.query(Resume).filter(Resume.id == resume_id).first()
    if resume is None:
        raise HTTPException(status_code=404, detail="Resume not found")

    reviews = get_department_reviews(db, resume_id)

    if not reviews:
        return {
            "resume_id": resume_id,
            "total_reviewers": 0,
            "completed_reviewers": 0,
            "avg_technical_score": None,
            "avg_experience_score": None,
            "avg_overall_score": None,
            "recommend_count": 0,
            "not_recommend_count": 0,
            "pending_count": 0,
            "recommend_ratio": 0.0,
            "comments": [],
            "reviews": []
        }

    completed_reviews = [r for r in reviews if r.is_completed]

    # 计算平均分
    technical_scores = [r.technical_score for r in completed_reviews if r.technical_score is not None]
    experience_scores = [r.experience_score for r in completed_reviews if r.experience_score is not None]
    overall_scores = [r.overall_score for r in completed_reviews if r.overall_score is not None]

    # 统计推荐情况
    recommend_count = sum(1 for r in completed_reviews if r.recommendation == ReviewRecommendation.RECOMMEND)
    not_recommend_count = sum(1 for r in completed_reviews if r.recommendation == ReviewRecommendation.NOT_RECOMMEND)
    pending_count = sum(1 for r in completed_reviews if r.recommendation == ReviewRecommendation.PENDING)

    # 汇总评语
    comments = [r.comment for r in completed_reviews if r.comment]

    total_completed = len(completed_reviews)
    recommend_ratio = recommend_count / total_completed if total_completed > 0 else 0.0

    # 构建响应
    review_responses = []
    for r in reviews:
        reviewer_name = r.reviewer.full_name if r.reviewer else None
        review_responses.append({
            "id": r.id,
            "resume_id": r.resume_id,
            "reviewer_id": r.reviewer_id,
            "technical_score": r.technical_score,
            "experience_score": r.experience_score,
            "overall_score": r.overall_score,
            "recommendation": r.recommendation,
            "comment": r.comment,
            "is_completed": r.is_completed,
            "created_at": r.created_at,
            "updated_at": r.updated_at,
            "last_reminded_at": r.last_reminded_at,
            "reviewer_name": reviewer_name
        })

    return {
        "resume_id": resume_id,
        "total_reviewers": len(reviews),
        "completed_reviewers": len(completed_reviews),
        "avg_technical_score": sum(technical_scores) / len(technical_scores) if technical_scores else None,
        "avg_experience_score": sum(experience_scores) / len(experience_scores) if experience_scores else None,
        "avg_overall_score": sum(overall_scores) / len(overall_scores) if overall_scores else None,
        "recommend_count": recommend_count,
        "not_recommend_count": not_recommend_count,
        "pending_count": pending_count,
        "recommend_ratio": recommend_ratio,
        "comments": comments,
        "reviews": review_responses
    }


# ==================== HR决策 ====================

def submit_hr_decision(db: Session, resume_id: UUID, hr_id: UUID, decision_data: HRDecisionCreate) -> Resume:
    """
    HR提交最终决策
    """
    resume = db.query(Resume).filter(Resume.id == resume_id).first()
    if not resume:
        raise HTTPException(status_code=404, detail="简历不存在")

    # 验证状态流转
    valid_states = [
        ResumeStatus.PENDING_HR_DECISION,
        ResumeStatus.PENDING_DEPT_REVIEW,
        ResumeStatus.PENDING_REVIEW,
        ResumeStatus.AUTO_REJECTED_PENDING_REVIEW
    ]

    if resume.status not in valid_states:
        raise HTTPException(status_code=400, detail=f"当前状态 [{resume.status.value}] 不允许HR决策")

    decision = decision_data.decision

    # 更新简历状态
    resume.status = decision
    resume.manual_screening_decision = True
    resume.hr_review = decision_data.hr_comment

    # 如果是淘汰，记录淘汰原因
    if decision == ResumeStatus.REJECTED:
        if not decision_data.reject_reason_category:
            raise HTTPException(status_code=400, detail="淘汰时必须选择淘汰原因")
        resume.reject_reason_category = decision_data.reject_reason_category
        resume.reject_reason_detail = decision_data.reject_reason_detail
        resume.rejected_at = datetime.utcnow()
        resume.rejected_by = hr_id

    # 如果是备选
    elif decision == ResumeStatus.WAITLIST:
        resume.reject_reason_category = None
        resume.reject_reason_detail = None

    db.commit()
    db.refresh(resume)

    return resume


def confirm_rejection(db: Session, resume_id: UUID, hr_id: UUID,
                      reason_category: RejectReasonCategory, reason_detail: Optional[str] = None) -> Resume:
    """
    确认淘汰低分简历（从 AUTO_REJECTED_PENDING_REVIEW 状态）
    """
    resume = db.query(Resume).filter(Resume.id == resume_id).first()
    if not resume:
        raise HTTPException(status_code=404, detail="简历不存在")

    if resume.status != ResumeStatus.AUTO_REJECTED_PENDING_REVIEW:
        raise HTTPException(status_code=400, detail="当前状态不允许此操作")

    resume.status = ResumeStatus.REJECTED
    resume.reject_reason_category = reason_category
    resume.reject_reason_detail = reason_detail
    resume.rejected_at = datetime.utcnow()
    resume.rejected_by = hr_id

    db.commit()
    db.refresh(resume)

    return resume


def override_rejection(db: Session, resume_id: UUID, hr_id: UUID) -> Resume:
    """
    覆盖AI淘汰建议（从 AUTO_REJECTED_PENDING_REVIEW 恢复到评审流程）
    """
    resume = db.query(Resume).filter(Resume.id == resume_id).first()
    if not resume:
        raise HTTPException(status_code=404, detail="简历不存在")

    if resume.status != ResumeStatus.AUTO_REJECTED_PENDING_REVIEW:
        raise HTTPException(status_code=400, detail="当前状态不允许此操作")

    # 恢复到部门评审流程
    resume.status = ResumeStatus.PENDING_REVIEW
    resume.manual_screening_decision = True
    resume.reject_reason_category = None
    resume.reject_reason_detail = None

    db.commit()
    db.refresh(resume)

    return resume


def get_resume_with_reviews(db: Session, resume_id: UUID) -> Optional[Resume]:
    """
    获取简历详情（包含部门评审记录）
    """
    resume = db.query(Resume).options(
        joinedload(Resume.position),
        joinedload(Resume.department_reviews).joinedload(DepartmentReview.reviewer)
    ).filter(Resume.id == resume_id).first()

    return resume


def transfer_resume_position(
    db: Session,
    resume_id: UUID,
    new_position_id: UUID,
    background_tasks,
    *,
    current_user: User | None = None,
) -> Resume:
    """
    将简历转岗到其他岗位，并重新解析
    """
    if current_user is not None:
        from app.services.recruitment_access import (
            require_position_access,
            require_resume_access,
        )

        resume = require_resume_access(db, resume_id, current_user, manage=True)
    else:
        resume = db.query(Resume).filter(Resume.id == resume_id).first()
    if not resume:
        raise HTTPException(status_code=404, detail="简历不存在")

    # 检查新岗位是否存在
    if current_user is not None:
        new_position = require_position_access(db, new_position_id, current_user)
    else:
        new_position = db.query(Position).filter(Position.id == new_position_id).first()
    if not new_position:
        raise HTTPException(status_code=404, detail="目标岗位不存在")

    active_interview = db.query(Interview.id).filter(
        Interview.resume_id == resume_id,
        Interview.status.notin_([InterviewStatus.COMPLETED, InterviewStatus.CANCELLED]),
    ).first()
    active_offer = db.query(Offer.id).filter(
        Offer.resume_id == resume_id,
        Offer.status.in_([OfferStatus.DRAFT, OfferStatus.PENDING, OfferStatus.SENT]),
    ).first()
    if active_interview or active_offer:
        raise HTTPException(status_code=409, detail="存在进行中的面试或 Offer，不能转岗")

    # 更新岗位
    old_position_id = resume.position_id
    old_position_title = resume.position.title if resume.position else None
    resume.position_id = new_position_id

    # 清除之前的解析结果
    resume.parse_status = "processing"
    resume.parse_error = None
    resume.parsed_at = None
    resume.parsed_data = None
    resume.match_score = None
    resume.ai_review = None
    resume.screening_result = ScreeningResult.PENDING
    resume.manual_screening_decision = False
    resume.other_position_matches = None
    resume.status = ResumeStatus.PENDING_SCREENING

    # 保留已完成评审作为历史记录，只清除尚未完成的指派。
    department_reviews = db.query(DepartmentReview).filter(DepartmentReview.resume_id == resume_id).all()
    for review in department_reviews:
        if review.is_completed:
            if review.reviewed_position_id is None:
                review.reviewed_position_id = old_position_id
            if not review.reviewed_position_title:
                review.reviewed_position_title = old_position_title
        else:
            db.delete(review)

    # 清除HR评审
    resume.hr_review = None
    resume.reject_reason_category = None
    resume.reject_reason_detail = None
    resume.rejected_at = None
    resume.rejected_by = None

    db.commit()
    db.refresh(resume)

    # 触发重新解析
    background_tasks.add_task(
        process_resume_background,
        resume.tenant_id,
        resume.id,
        resume.position_id,
        False,
    )

    return resume
