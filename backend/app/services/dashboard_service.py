from collections import defaultdict
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func, desc, and_, or_
from app.models.models import (
    Position, Resume, Interview, Offer, QuestionBank, User, InterviewPanel, DepartmentReview,
    PositionStatus, ResumeStatus, InterviewStatus, InterviewResult, UserRole
)
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any, Optional
import statistics
from app.services.recruitment_access import is_admin, scope_resume_query
from app.services.interview_lifecycle_service import get_my_pending_human_review_count


CHINA_TIMEZONE = timezone(timedelta(hours=8))


def _assigned_interview_query(db: Session, interviewer_id, *entities):
    panel_assignment_exists = (
        db.query(InterviewPanel.id)
        .filter(
            InterviewPanel.interview_id == Interview.id,
            InterviewPanel.tenant_id == Interview.tenant_id,
            InterviewPanel.interviewer_id == interviewer_id,
        )
        .exists()
    )
    return (
        db.query(*(entities or (Interview,)))
        .filter(
            or_(
                Interview.interviewer_id == interviewer_id,
                panel_assignment_exists,
            )
        )
    )


def get_interviewer_dashboard(
    db: Session,
    current_user: User,
    *,
    now: datetime | None = None,
) -> Dict[str, Any]:
    """Return only actionable, assignment-scoped data for one interviewer."""

    now_utc = now or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    else:
        now_utc = now_utc.astimezone(timezone.utc)
    today_cn = now_utc.astimezone(CHINA_TIMEZONE)
    today_start = today_cn.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    today_end = today_start + timedelta(days=1)

    pending_reviews = (
        db.query(DepartmentReview)
        .filter(
            DepartmentReview.reviewer_id == current_user.id,
            DepartmentReview.is_completed.is_(False),
        )
        .count()
    )
    today_interviews = (
        _assigned_interview_query(db, current_user.id)
        .filter(
            Interview.interview_time >= today_start,
            Interview.interview_time < today_end,
            Interview.status != InterviewStatus.CANCELLED,
        )
        .count()
    )
    pending_feedback = get_my_pending_human_review_count(db, current_user)
    upcoming = (
        _assigned_interview_query(db, current_user.id)
        .options(joinedload(Interview.resume), joinedload(Interview.position))
        .filter(
            Interview.interview_time >= now_utc,
            Interview.status != InterviewStatus.CANCELLED,
            Interview.lifecycle_state == "scheduled",
        )
        .order_by(Interview.interview_time.asc())
        .limit(5)
        .all()
    )

    return {
        "metrics": {
            "pending_reviews": pending_reviews,
            "today_interviews": today_interviews,
            "pending_feedback": pending_feedback,
        },
        "upcoming_interviews": [
            {
                "id": str(interview.id),
                "candidate_name": interview.resume.candidate_name if interview.resume else None,
                "position_title": interview.position.title if interview.position else None,
                "interview_time": interview.interview_time,
                "interview_end_time": interview.interview_end_time,
                "interview_type": interview.interview_type,
                "interview_location": interview.interview_location,
                "meeting_link": interview.meeting_link,
            }
            for interview in upcoming
        ],
    }


def _position_query(db: Session, current_user: User | None, *entities):
    query = db.query(*(entities or (Position,))).filter(Position.deleted_at.is_(None))
    if current_user is not None and not is_admin(current_user):
        query = query.filter(Position.hiring_manager_id == current_user.id)
    return query


def _resume_query(db: Session, current_user: User | None, *entities):
    return scope_resume_query(db.query(*(entities or (Resume,))), current_user)


def _interview_query(db: Session, current_user: User | None, *entities):
    query = db.query(*(entities or (Interview,)))
    if current_user is not None and not is_admin(current_user):
        query = query.join(Position, Interview.position_id == Position.id).filter(
            Position.hiring_manager_id == current_user.id
        )
    return query


def _offer_query(db: Session, current_user: User | None, *entities):
    query = db.query(*(entities or (Offer,)))
    if current_user is not None and not is_admin(current_user):
        query = query.join(Position, Offer.position_id == Position.id).filter(
            Position.hiring_manager_id == current_user.id
        )
    return query

def get_dashboard_stats(db: Session, current_user: User | None = None):
    active_positions_count = _position_query(db, current_user).filter(
        Position.status == PositionStatus.PUBLISHED
    ).count()
    
    pending_resumes_count = _resume_query(db, current_user).filter(
        (Resume.status == ResumeStatus.PENDING_SCREENING) | 
        (Resume.status == ResumeStatus.PENDING_REVIEW) |
        (Resume.status == ResumeStatus.PENDING_DEPT_REVIEW) |
        (Resume.status == ResumeStatus.PENDING_HR_DECISION)
    ).count()
    
    # 使用UTC时间进行比较
    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    today_end = today_start + timedelta(days=1)
    today_interviews_count = _interview_query(db, current_user).filter(
        Interview.interview_time >= today_start,
        Interview.interview_time < today_end,
        Interview.status != InterviewStatus.CANCELLED
    ).count()
    
    total_questions_count = db.query(QuestionBank).count()

    last_week = datetime.now(timezone.utc) - timedelta(days=7)
    last_week_positions = _position_query(db, current_user).filter(Position.created_at >= last_week).count()
    last_week_resumes = _resume_query(db, current_user).filter(Resume.created_at >= last_week).count()
    last_week_interviews = _interview_query(db, current_user).filter(Interview.created_at >= last_week).count()
    last_week_questions = db.query(QuestionBank).filter(QuestionBank.created_at >= last_week).count()

    trends = {
        "active_positions": last_week_positions,
        "pending_resumes": last_week_resumes,
        "today_interviews": last_week_interviews,
        "total_questions": last_week_questions
    }

    return {
        "active_positions": active_positions_count,
        "pending_resumes": pending_resumes_count,
        "today_interviews": today_interviews_count,
        "total_questions": total_questions_count,
        "trends": trends
    }

def get_recent_activities(db: Session, current_user: User | None = None, limit: int = 10):
    activities = []
    
    recent_interviews = _interview_query(db, current_user).order_by(desc(Interview.created_at)).limit(limit).all()
    for interview in recent_interviews:
        status_text = "待进行"
        color = "#F59E0B"
        if interview.status == InterviewStatus.COMPLETED:
            status_text = "已完成"
            color = "#10B981"
        elif interview.status == InterviewStatus.CANCELLED:
            status_text = "已取消"
            color = "#EF4444"
        elif interview.status == InterviewStatus.IN_PROGRESS:
            status_text = "进行中"
            color = "#3B82F6"
            
        activities.append({
            "id": str(interview.id),
            "title": f"面试：{interview.position.title if interview.position else '未知岗位'}",
            "time": interview.created_at,
            "status": status_text,
            "avatar_color": color,
            "type": "interview"
        })
        
    recent_resumes = _resume_query(db, current_user).order_by(desc(Resume.created_at)).limit(limit).all()
    for resume in recent_resumes:
        status_text = "新简历"
        color = "#3B82F6"
        if resume.status == ResumeStatus.REJECTED:
            status_text = "已淘汰"
            color = "#EF4444"
        elif resume.status in {
            ResumeStatus.PENDING_INTERVIEW,
            ResumeStatus.INTERVIEW_SCHEDULED,
            ResumeStatus.INTERVIEW_IN_PROGRESS,
            ResumeStatus.PENDING_INTERVIEW_RESULT,
            ResumeStatus.PENDING_NEXT_INTERVIEW,
        }:
            status_text = "待面试"
            color = "#F59E0B"
        elif resume.status in [ResumeStatus.OFFER_ACCEPTED, ResumeStatus.COMPLETED]:
            status_text = "已录用"
            color = "#10B981"
        elif resume.status == ResumeStatus.DEPARTED:
            status_text = "已离职"
            color = "#722ED1"
            
        activities.append({
            "id": str(resume.id),
            "title": f"{resume.candidate_name or '候选人'} 投递 {resume.position.title if resume.position else '岗位'}",
            "time": resume.created_at,
            "status": status_text,
            "avatar_color": color,
            "type": "resume"
        })

    activities.sort(key=lambda x: x['time'], reverse=True)
    return activities[:limit]

def get_interview_trends(db: Session, current_user: User | None = None, days: int = 7):
    end_date = datetime.now(timezone.utc)
    start_date = end_date - timedelta(days=days)
    
    interviews = _interview_query(db, current_user, Interview.created_at).filter(
        Interview.created_at >= start_date,
        Interview.created_at <= end_date
    ).all()
    
    counts = {}
    current = start_date
    while current <= end_date:
        date_str = current.strftime("%Y-%m-%d")
        counts[date_str] = 0
        current += timedelta(days=1)
        
    for interview in interviews:
        date_str = interview[0].strftime("%Y-%m-%d")
        if date_str in counts:
            counts[date_str] += 1
            
    trends = [{"date": date, "count": count} for date, count in counts.items()]
    trends.sort(key=lambda x: x['date'])
    
    return trends

def get_recruitment_funnel(db: Session, current_user: User | None = None) -> Dict[str, Any]:
    stage_mapping = [
        ("resume_received", "简历投递", ResumeStatus),
        ("pending_screening", "待初筛", [ResumeStatus.PENDING_SCREENING]),
        ("screening_passed", "初筛通过", [
            ResumeStatus.PENDING_INTERVIEW, ResumeStatus.INTERVIEW_SCHEDULED,
            ResumeStatus.INTERVIEW_IN_PROGRESS, ResumeStatus.PENDING_INTERVIEW_RESULT,
            ResumeStatus.PENDING_NEXT_INTERVIEW, ResumeStatus.INTERVIEW_PASSED,
        ]),
        ("interview_scheduled", "面试安排", [
            ResumeStatus.INTERVIEW_SCHEDULED, ResumeStatus.INTERVIEW_IN_PROGRESS,
            ResumeStatus.PENDING_INTERVIEW_RESULT, ResumeStatus.PENDING_NEXT_INTERVIEW,
        ]),
        ("interview_completed", "面试完成", [ResumeStatus.INTERVIEW_PASSED, ResumeStatus.INTERVIEW_FAILED, ResumeStatus.OFFER_PENDING]),
        ("offer_sent", "Offer发放", [ResumeStatus.OFFER_PENDING, ResumeStatus.OFFER_ACCEPTED, ResumeStatus.OFFER_REJECTED, ResumeStatus.COMPLETED, ResumeStatus.DEPARTED]),
        ("current_employed", "当前在职", [ResumeStatus.COMPLETED]),
        ("cumulative_onboarded", "累计入职", [ResumeStatus.COMPLETED, ResumeStatus.DEPARTED]),
        ("departed", "已离职", [ResumeStatus.DEPARTED]),
    ]
    
    stages = []
    total_resumes = _resume_query(db, current_user).count()
    
    if total_resumes == 0:
        return {
            "stages": [{"stage": s[0], "stage_name": s[1], "count": 0, "percentage": 0} for s in stage_mapping],
            "total_resumes": 0,
            "conversion_rate": 0
        }
    
    resume_received_count = total_resumes
    stages.append({
        "stage": "resume_received",
        "stage_name": "简历投递",
        "count": resume_received_count,
        "percentage": 100.0
    })
    
    pending_screening = _resume_query(db, current_user).filter(
        Resume.status.in_([ResumeStatus.PENDING_SCREENING, ResumeStatus.PENDING_REVIEW, 
                          ResumeStatus.PENDING_DEPT_REVIEW, ResumeStatus.PENDING_HR_DECISION,
                          ResumeStatus.AUTO_REJECTED_PENDING_REVIEW])
    ).count()
    stages.append({
        "stage": "pending_screening",
        "stage_name": "待初筛",
        "count": pending_screening,
        "percentage": round(pending_screening / total_resumes * 100, 1) if total_resumes > 0 else 0
    })
    
    screening_passed = _resume_query(db, current_user).filter(
        Resume.status.in_([ResumeStatus.PENDING_INTERVIEW, ResumeStatus.INTERVIEW_SCHEDULED,
                          ResumeStatus.INTERVIEW_IN_PROGRESS, ResumeStatus.PENDING_INTERVIEW_RESULT,
                          ResumeStatus.PENDING_NEXT_INTERVIEW, ResumeStatus.INTERVIEW_PASSED,
                          ResumeStatus.INTERVIEW_FAILED, ResumeStatus.OFFER_PENDING,
                          ResumeStatus.OFFER_ACCEPTED, ResumeStatus.OFFER_REJECTED,
                          ResumeStatus.COMPLETED, ResumeStatus.DEPARTED])
    ).count()
    stages.append({
        "stage": "screening_passed",
        "stage_name": "初筛通过",
        "count": screening_passed,
        "percentage": round(screening_passed / total_resumes * 100, 1) if total_resumes > 0 else 0
    })
    
    interview_scheduled = _resume_query(db, current_user).filter(
        Resume.status.in_([
            ResumeStatus.INTERVIEW_SCHEDULED,
            ResumeStatus.INTERVIEW_IN_PROGRESS,
            ResumeStatus.PENDING_INTERVIEW_RESULT,
            ResumeStatus.PENDING_NEXT_INTERVIEW,
        ])
    ).count()
    stages.append({
        "stage": "interview_scheduled",
        "stage_name": "面试安排",
        "count": interview_scheduled,
        "percentage": round(interview_scheduled / total_resumes * 100, 1) if total_resumes > 0 else 0
    })
    
    interview_completed = _resume_query(db, current_user).filter(
        Resume.status.in_([ResumeStatus.INTERVIEW_PASSED, ResumeStatus.INTERVIEW_FAILED,
                          ResumeStatus.OFFER_PENDING, ResumeStatus.OFFER_ACCEPTED,
                          ResumeStatus.OFFER_REJECTED, ResumeStatus.COMPLETED, ResumeStatus.DEPARTED])
    ).count()
    stages.append({
        "stage": "interview_completed",
        "stage_name": "面试完成",
        "count": interview_completed,
        "percentage": round(interview_completed / total_resumes * 100, 1) if total_resumes > 0 else 0
    })
    
    offer_sent = _resume_query(db, current_user).filter(
        Resume.status.in_([ResumeStatus.OFFER_PENDING, ResumeStatus.OFFER_ACCEPTED,
                          ResumeStatus.OFFER_REJECTED, ResumeStatus.COMPLETED, ResumeStatus.DEPARTED])
    ).count()
    stages.append({
        "stage": "offer_sent",
        "stage_name": "Offer发放",
        "count": offer_sent,
        "percentage": round(offer_sent / total_resumes * 100, 1) if total_resumes > 0 else 0
    })
    
    current_employed = _resume_query(db, current_user).filter(
        Resume.status == ResumeStatus.COMPLETED
    ).count()
    cumulative_onboarded = _resume_query(db, current_user).filter(
        Resume.status.in_([ResumeStatus.COMPLETED, ResumeStatus.DEPARTED])
    ).count()
    departed = _resume_query(db, current_user).filter(
        Resume.status == ResumeStatus.DEPARTED
    ).count()
    stages.extend([
        {
            "stage": "current_employed", "stage_name": "当前在职", "count": current_employed,
            "percentage": round(current_employed / total_resumes * 100, 1),
        },
        {
            "stage": "cumulative_onboarded", "stage_name": "累计入职", "count": cumulative_onboarded,
            "percentage": round(cumulative_onboarded / total_resumes * 100, 1),
        },
        {
            "stage": "departed", "stage_name": "已离职", "count": departed,
            "percentage": round(departed / total_resumes * 100, 1),
        },
    ])
    
    conversion_rate = round(cumulative_onboarded / total_resumes * 100, 1) if total_resumes > 0 else 0
    
    return {
        "stages": stages,
        "total_resumes": total_resumes,
        "conversion_rate": conversion_rate
    }

def get_position_analytics(db: Session, current_user: User | None = None) -> Dict[str, Any]:
    positions = _position_query(db, current_user).all()
    position_analytics = []
    
    total_all_resumes = 0
    total_all_hired = 0
    
    by_position = defaultdict(list)
    for row in db.query(
        Resume.position_id, Resume.status, Resume.match_score, Resume.parsed_at, Resume.created_at,
    ).filter(Resume.position_id.in_([position.id for position in positions])):
        by_position[row.position_id].append(row)
    for position in positions:
        resumes = by_position[position.id]
        total_resumes = len(resumes)
        total_all_resumes += total_resumes
        
        pending_screening = sum(1 for r in resumes if r.status in [
            ResumeStatus.PENDING_SCREENING, ResumeStatus.PENDING_REVIEW,
            ResumeStatus.PENDING_DEPT_REVIEW, ResumeStatus.PENDING_HR_DECISION,
            ResumeStatus.AUTO_REJECTED_PENDING_REVIEW
        ])
        
        pending_interview = sum(1 for r in resumes if r.status in {
            ResumeStatus.PENDING_INTERVIEW,
            ResumeStatus.INTERVIEW_SCHEDULED,
            ResumeStatus.INTERVIEW_IN_PROGRESS,
            ResumeStatus.PENDING_INTERVIEW_RESULT,
            ResumeStatus.PENDING_NEXT_INTERVIEW,
        })
        
        interview_completed = sum(1 for r in resumes if r.status in [
            ResumeStatus.INTERVIEW_PASSED, ResumeStatus.INTERVIEW_FAILED,
            ResumeStatus.OFFER_PENDING, ResumeStatus.OFFER_ACCEPTED,
            ResumeStatus.OFFER_REJECTED, ResumeStatus.ONBOARDING, ResumeStatus.COMPLETED,
            ResumeStatus.DEPARTED,
        ])
        
        offer_sent = sum(1 for r in resumes if r.status in [
            ResumeStatus.OFFER_PENDING, ResumeStatus.OFFER_ACCEPTED,
            ResumeStatus.OFFER_REJECTED, ResumeStatus.ONBOARDING, ResumeStatus.COMPLETED,
            ResumeStatus.DEPARTED,
        ])
        
        current_employed = sum(r.status == ResumeStatus.COMPLETED for r in resumes)
        cumulative_onboarded = sum(
            r.status in {ResumeStatus.COMPLETED, ResumeStatus.DEPARTED}
            for r in resumes
        )
        departed = sum(r.status == ResumeStatus.DEPARTED for r in resumes)
        hired = current_employed
        total_all_hired += cumulative_onboarded
        
        rejected = sum(1 for r in resumes if r.status == ResumeStatus.REJECTED)
        
        match_scores = [r.match_score for r in resumes if r.match_score is not None]
        avg_match_score = round(statistics.mean(match_scores), 1) if match_scores else None
        
        processing_times = []
        for r in resumes:
            if r.status in [ResumeStatus.OFFER_ACCEPTED, ResumeStatus.ONBOARDING, ResumeStatus.COMPLETED, ResumeStatus.DEPARTED]:
                if r.parsed_at:
                    parsed_at = r.parsed_at.replace(tzinfo=timezone.utc) if r.parsed_at.tzinfo is None else r.parsed_at
                    days = (datetime.now(timezone.utc) - parsed_at).days
                    processing_times.append(days)
        avg_processing_days = round(statistics.mean(processing_times), 1) if processing_times else None
        
        conversion_rate = round(cumulative_onboarded / total_resumes * 100, 1) if total_resumes > 0 else 0
        
        position_analytics.append({
            "id": str(position.id),
            "title": position.title,
            "department": position.department or "未分配",
            "status": position.status.value,
            "total_resumes": total_resumes,
            "pending_screening": pending_screening,
            "pending_interview": pending_interview,
            "interview_completed": interview_completed,
            "offer_sent": offer_sent,
            "hired": hired,
            "current_employed": current_employed,
            "cumulative_onboarded": cumulative_onboarded,
            "departed": departed,
            "rejected": rejected,
            "avg_match_score": avg_match_score,
            "avg_processing_days": avg_processing_days,
            "conversion_rate": conversion_rate
        })
    
    position_analytics.sort(key=lambda x: x['total_resumes'], reverse=True)
    
    summary = {
        "total_positions": len(positions),
        "active_positions": sum(1 for p in positions if p.status == PositionStatus.PUBLISHED),
        "total_resumes": total_all_resumes,
        "total_hired": total_all_hired,
        "overall_conversion_rate": round(total_all_hired / total_all_resumes * 100, 1) if total_all_resumes > 0 else 0
    }
    
    return {
        "positions": position_analytics,
        "summary": summary
    }

def get_interviewer_analytics(db: Session, current_user: User | None = None) -> Dict[str, Any]:
    interviewers = db.query(User).filter(User.role.in_([UserRole.ADMIN, UserRole.HR, UserRole.INTERVIEWER])).all()
    interviewer_stats = []
    
    total_all_interviews = 0
    total_all_completed = 0
    
    # Share the same visibility filter for lead and panel assignments.
    rows = _interview_query(
        db, current_user, Interview.id, Interview.interviewer_id,
        Interview.status, Interview.total_score,
    ).all()
    interviews = {row.id: row for row in rows}
    assignments = defaultdict(set)
    for row in rows:
        assignments[row.interviewer_id].add(row.id)
    panels = _interview_query(
        db, current_user, Interview.id, InterviewPanel.interviewer_id,
    ).join(InterviewPanel, InterviewPanel.interview_id == Interview.id)
    for interview_id, interviewer_id in panels:
        assignments[interviewer_id].add(interview_id)

    for interviewer in interviewers:
        interview_ids = assignments[interviewer.id]
        total_interviews = len(interview_ids)
        total_all_interviews += total_interviews
        
        completed = 0
        pending = 0
        all_scores = []
        
        for interview_id in interview_ids:
            interview = interviews.get(interview_id)
            if interview:
                if interview.status == InterviewStatus.COMPLETED:
                    completed += 1
                    if interview.total_score is not None:
                        all_scores.append(interview.total_score)
                elif interview.status in [InterviewStatus.SCHEDULED, InterviewStatus.IN_PROGRESS]:
                    pending += 1
        
        total_all_completed += completed
        completion_rate = round(completed / total_interviews * 100, 1) if total_interviews > 0 else 0
        avg_score = round(statistics.mean(all_scores), 1) if all_scores else None
        score_std = round(statistics.stdev(all_scores), 2) if len(all_scores) > 1 else None
        
        if score_std is None:
            consistency_rating = "数据不足"
        elif score_std < 1:
            consistency_rating = "非常一致"
        elif score_std < 2:
            consistency_rating = "较为一致"
        else:
            consistency_rating = "波动较大"
        
        interviewer_stats.append({
            "id": str(interviewer.id),
            "name": interviewer.full_name or interviewer.email,
            "total_interviews": total_interviews,
            "completed_interviews": completed,
            "pending_interviews": pending,
            "completion_rate": completion_rate,
            "avg_score": avg_score,
            "score_std": score_std,
            "consistency_rating": consistency_rating
        })
    
    interviewer_stats.sort(key=lambda x: x['total_interviews'], reverse=True)
    
    summary = {
        "total_interviewers": len(interviewers),
        "total_interviews": total_all_interviews,
        "total_completed": total_all_completed,
        "overall_completion_rate": round(total_all_completed / total_all_interviews * 100, 1) if total_all_interviews > 0 else 0
    }
    
    return {
        "interviewers": interviewer_stats,
        "summary": summary
    }

def get_timeline_analytics(db: Session, current_user: User | None = None, days: int = 30) -> Dict[str, Any]:
    end_date = datetime.now(timezone.utc)
    start_date = end_date - timedelta(days=days)
    
    timeline_data = []
    current = start_date
    
    total_resumes = 0
    total_interviews = 0
    total_completed = 0
    total_offers = 0
    total_hires = 0
    total_departures = 0
    
    # Preserve the original rolling 24-hour windows, including the last day.
    until = end_date + timedelta(days=1)
    buckets = defaultdict(lambda: defaultdict(int))

    def bucket(timestamp):
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        return buckets[(timestamp - start_date).days]

    offered = {
        ResumeStatus.OFFER_PENDING, ResumeStatus.OFFER_ACCEPTED, ResumeStatus.OFFER_REJECTED,
        ResumeStatus.ONBOARDING, ResumeStatus.COMPLETED, ResumeStatus.DEPARTED,
    }
    for created, status in _resume_query(db, current_user, Resume.created_at, Resume.status).filter(
        Resume.created_at >= start_date, Resume.created_at < until,
    ):
        counts = bucket(created)
        counts["resumes"] += 1
        counts["offers"] += int(status in offered)
    for created, status in _interview_query(db, current_user, Interview.created_at, Interview.status).filter(
        Interview.created_at >= start_date, Interview.created_at < until,
    ):
        counts = bucket(created)
        counts["scheduled"] += 1
        counts["completed"] += int(status == InterviewStatus.COMPLETED)
    for field, key in [(Offer.actual_onboarded_at, "hires"), (Offer.departed_at, "departures")]:
        for (timestamp,) in _offer_query(db, current_user, field).filter(field >= start_date, field < until):
            bucket(timestamp)[key] += 1

    while current <= end_date:
        date_str = current.strftime("%Y-%m-%d")
        next_day = current + timedelta(days=1)
        counts = buckets[(current - start_date).days]
        resumes_count = counts["resumes"]
        interviews_scheduled = counts["scheduled"]
        interviews_completed = counts["completed"]
        offers_sent = counts["offers"]
        hires = counts["hires"]
        departures = counts["departures"]

        timeline_data.append({
            "date": date_str,
            "resumes_received": resumes_count,
            "interviews_scheduled": interviews_scheduled,
            "interviews_completed": interviews_completed,
            "offers_sent": offers_sent,
            "hires": hires,
            "departures": departures,
        })
        
        total_resumes += resumes_count
        total_interviews += interviews_scheduled
        total_completed += interviews_completed
        total_offers += offers_sent
        total_hires += hires
        total_departures += departures
        
        current = next_day
    
    summary = {
        "period_days": days,
        "total_resumes_received": total_resumes,
        "total_interviews_scheduled": total_interviews,
        "total_interviews_completed": total_completed,
        "total_offers_sent": total_offers,
        "total_hires": total_hires,
        "total_departures": total_departures,
        "avg_resumes_per_day": round(total_resumes / days, 1) if days > 0 else 0,
        "avg_interviews_per_day": round(total_interviews / days, 1) if days > 0 else 0
    }
    
    return {
        "timeline": timeline_data,
        "summary": summary
    }

def get_overview(db: Session, current_user: User | None = None) -> Dict[str, Any]:
    total_positions = _position_query(db, current_user).count()
    active_positions = _position_query(db, current_user).filter(
        Position.status == PositionStatus.PUBLISHED
    ).count()
    
    total_resumes = _resume_query(db, current_user).count()
    pending_resumes = _resume_query(db, current_user).filter(
        Resume.status.in_([ResumeStatus.PENDING_SCREENING, ResumeStatus.PENDING_REVIEW,
                          ResumeStatus.PENDING_DEPT_REVIEW, ResumeStatus.PENDING_HR_DECISION])
    ).count()
    
    total_interviews = _interview_query(db, current_user).count()
    completed_interviews = _interview_query(db, current_user).filter(
        Interview.status == InterviewStatus.COMPLETED
    ).count()
    
    total_offers = _resume_query(db, current_user).filter(
        Resume.status.in_([ResumeStatus.OFFER_PENDING, ResumeStatus.OFFER_ACCEPTED,
                          ResumeStatus.OFFER_REJECTED, ResumeStatus.ONBOARDING, ResumeStatus.COMPLETED,
                          ResumeStatus.DEPARTED])
    ).count()
    
    accepted_offers = _resume_query(db, current_user).filter(
        Resume.status.in_([ResumeStatus.OFFER_ACCEPTED, ResumeStatus.ONBOARDING, ResumeStatus.COMPLETED,
                          ResumeStatus.DEPARTED])
    ).count()
    
    hired_resumes = _resume_query(db, current_user).filter(
        Resume.status.in_([ResumeStatus.COMPLETED, ResumeStatus.DEPARTED])
    ).all()
    current_employed = _resume_query(db, current_user).filter(
        Resume.status == ResumeStatus.COMPLETED
    ).count()
    cumulative_onboarded = len(hired_resumes)
    departed = _resume_query(db, current_user).filter(
        Resume.status == ResumeStatus.DEPARTED
    ).count()
    
    time_to_hire_list = []
    for resume in hired_resumes:
        if resume.parsed_at:
            parsed_at = resume.parsed_at.replace(tzinfo=timezone.utc) if resume.parsed_at.tzinfo is None else resume.parsed_at
            days = (datetime.now(timezone.utc) - parsed_at).days
            time_to_hire_list.append(days)
    avg_time_to_hire = round(statistics.mean(time_to_hire_list), 1) if time_to_hire_list else None
    
    match_scores = _resume_query(db, current_user, Resume.match_score).filter(Resume.match_score.isnot(None)).all()
    avg_match_score = round(statistics.mean([s[0] for s in match_scores]), 1) if match_scores else None
    
    passed_interviews = _interview_query(db, current_user).filter(
        Interview.result == InterviewResult.PASSED
    ).count()
    interview_pass_rate = round(passed_interviews / completed_interviews * 100, 1) if completed_interviews > 0 else 0
    
    offer_accept_rate = round(accepted_offers / total_offers * 100, 1) if total_offers > 0 else 0
    
    metrics = {
        "total_positions": total_positions,
        "active_positions": active_positions,
        "total_resumes": total_resumes,
        "pending_resumes": pending_resumes,
        "total_interviews": total_interviews,
        "completed_interviews": completed_interviews,
        "total_offers": total_offers,
        "accepted_offers": accepted_offers,
        "current_employed": current_employed,
        "cumulative_onboarded": cumulative_onboarded,
        "departed": departed,
        "avg_time_to_hire": avg_time_to_hire,
        "avg_match_score": avg_match_score,
        "interview_pass_rate": interview_pass_rate,
        "offer_accept_rate": offer_accept_rate
    }
    
    funnel = get_recruitment_funnel(db, current_user)
    recent_activities = get_recent_activities(db, current_user, limit=5)
    
    return {
        "metrics": metrics,
        "funnel": funnel,
        "recent_activities": recent_activities
    }
