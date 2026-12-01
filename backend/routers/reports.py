
"""
routers/reports.py
Attendance table/calendar reports, employee-wise summaries (now including
Paid/LWP/Privilege leave and carry-forward/encashment status), leave
summary, CSV export, and Daily Reports for admins.
"""

import csv
import io
from datetime import date, datetime, timedelta
from typing import Optional, List

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import func, and_

from auth import has_permission, require_admin, require_admin_permission, get_current_user, require_roles, effective_role_key
from team_scope import is_team_member, require_team_permission, require_team_member_access, get_team_member_ids
from database import get_db
from models import (
    Attendance, ChangedLog, User, LeaveRequest, LeaveEncashmentRequest, Holiday,
    DailyReport, ReportDepartment, ReportType, ReportSubtype,
    Department, DynamicReportType, DynamicReportSubtype, DynamicReportField,
    ReportDefaultRow, UserDailyRow, DailyReportData, UserDepartment, ActivityLog, WFHRequest,
    PastReportSubmissionRequest, TeamMember
)
from utils.leave_calculator import (
    get_used_paid_leave_days,
    get_remaining_leave,
    accrue_monthly_leave,
    count_leave_category_days,
)
from utils.logger import log_activity
from services.notifications import create_notification, get_admin_user_ids, get_approver_user_ids
from utils.attendance_status import (
    determine_attendance_status_for_date,
    load_grace_change_history,
    update_summary_counts,
    holiday_applies_to_user,
    is_weekly_off,
)
from utils.date_helpers import iso_with_offset
from routers.changed_logs import record_changed_log
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# ============================================================
# SCHEMAS IMPORT - ADD THIS
# ============================================================
from schemas import (
    ReportCreate, ReportOut, ReportWithUserOut, ReportStatusResponse,
    DepartmentCreate, DepartmentOut,
    DynamicReportTypeCreate, DynamicReportTypeUpdate, DynamicReportTypeOut,
    DynamicReportSubtypeCreate, DynamicReportSubtypeUpdate, DynamicReportSubtypeOut,
    DynamicReportFieldCreate, DynamicReportFieldOut,
    ReportDefaultRowCreate, ReportDefaultRowOut,
    UserDailyRowCreate, UserDailyRowOut,
    DailyReportDataCreate, DailyReportDataOut,
    ReportStructureResponse, UserDailyReportResponse
)

router = APIRouter()


LEAVE_CATEGORIES = ("Paid", "Carried", "Unpaid", "Privilege", "Emergency", "Sick")


def _count_final_leave_category_days(
    db: Session,
    user_id: int,
    leave_requests: list[LeaveRequest],
    start_date: date,
    end_date: date,
    *,
    grace_history: list[ChangedLog] | None = None,
) -> dict[str, int]:
    """Count leave categories only for dates whose final attendance is On Leave.

    Leave requests are entitlement records, while Attendance is the source of
    truth for a day's final status.  This prevents an original Paid/LWP leave
    allocation from being counted after an admin overrides that day to Present,
    Late, WFH, Half Day, or Absent.
    """
    categories_by_date: dict[date, str] = {}
    for leave_request in leave_requests:
        allocated_categories = {
            allocation.allocation_date: allocation.leave_category
            for allocation in leave_request.allocations
            if start_date <= allocation.allocation_date < end_date
        }
        if not allocated_categories:
            current_date = max(leave_request.from_date, start_date)
            final_date = min(leave_request.to_date, end_date - timedelta(days=1))
            while current_date <= final_date:
                allocated_categories[current_date] = leave_request.leave_category
                current_date += timedelta(days=1)

        is_manual_leave = leave_request.manual_override_attendance_id is not None
        for leave_date, category in allocated_categories.items():
            if category not in LEAVE_CATEGORIES:
                continue
            if determine_attendance_status_for_date(
                db,
                user_id,
                leave_date,
                grace_history=grace_history,
            ) != "On Leave":
                continue
            if is_manual_leave or leave_date not in categories_by_date:
                categories_by_date[leave_date] = category

    counts = {category: 0 for category in LEAVE_CATEGORIES}
    for category in categories_by_date.values():
        counts[category] += 1
    return counts


# ============================================================
# HELPER FUNCTIONS FOR REPORT FORMATTING
# ============================================================

def _format_single_report(report: DailyReport, db: Session) -> str:
    """
    Format a single report for display.
    """
    if not report:
        return ""
    
    # Get department name
    dept = db.query(ReportDepartment).filter(ReportDepartment.id == report.department_id).first()
    dept_name = dept.name if dept else "Unknown"
    
    # HR and IT - plain description
    if dept_name in ["HR", "IT"]:
        return f"{dept_name}: {report.description or 'No description'}"
    
    # B2B and B2C - hierarchy with quantity/duration
    type_name = ""
    subtype_name = ""
    
    if report.type_id:
        report_type = db.query(ReportType).filter(ReportType.id == report.type_id).first()
        if report_type:
            type_name = report_type.name
    
    if report.subtype_id:
        report_subtype = db.query(ReportSubtype).filter(ReportSubtype.id == report.subtype_id).first()
        if report_subtype:
            subtype_name = report_subtype.name
    
    result = dept_name
    if type_name:
        result += f" → {type_name}"
    if subtype_name:
        result += f" → {subtype_name}"
    
    details = []
    if report.quantity is not None and report.quantity != 0:
        details.append(f"Qty: {report.quantity}")
    if report.duration and report.duration.strip():
        details.append(f"Duration: {report.duration}")
    
    if details:
        result += f" ({', '.join(details)})"
    
    return result


def get_all_reports_for_date(db: Session, user_id: int, target_date: date) -> str:
    """
    Get all reports for a specific user and date, formatted for display.
    """
    # ✅ FIXED: Check DailyReportData table instead of DailyReport
    reports = db.query(DailyReportData).filter(
        DailyReportData.user_id == user_id,
        DailyReportData.attendance_date == target_date
    ).all()
    
    if not reports:
        return "Not Submitted"
    
    # Format each report. Use the department referenced by the report row
    # (dynamic `departments` table) for logic. `User.department` is retained
    # only as a display/cached field and not used for business decisions.
    formatted_reports = []
    for report in reports:
        dept = db.query(Department).filter(Department.id == report.department_id).first() if report.department_id else None
        if dept and dept.name in ["HR", "IT"]:
            formatted_reports.append(report.description or "No description")
            continue

        subtype = db.query(DynamicReportSubtype).filter(DynamicReportSubtype.id == report.subtype_id).first()
        report_type = db.query(DynamicReportType).filter(DynamicReportType.id == subtype.type_id).first() if subtype else None

        parts = []
        if report_type and subtype:
            parts.append(f"{report_type.name} → {subtype.name}")
        elif subtype:
            parts.append(subtype.name)

        details = []
        if report.quantity is not None:
            details.append(f"Qty: {report.quantity}")
        if report.duration:
            details.append(f"Duration: {report.duration}")
        if details:
            parts.append(f"({', '.join(details)})")

        formatted_reports.append(" | ".join(parts) if parts else "No details")
    
    if not formatted_reports:
        return "Not Submitted"
    
    return "\n".join(formatted_reports)


def _normalize_department_name(value: Optional[str]) -> str:
    """Normalize department names for comparison."""
    return "".join(ch for ch in (value or "").lower() if ch.isalnum())


def _get_default_rows(db: Session, department_id: int) -> List[int]:
    """Get default subtype IDs for a department.

    If no default rows were configured, fall back to all active subtypes for the
    department so newly added report structure entries appear automatically.
    """
    default_rows = db.query(ReportDefaultRow).filter(
        ReportDefaultRow.department_id == department_id,
        ReportDefaultRow.is_default == 1
    ).all()
    if default_rows:
        return [row.subtype_id for row in default_rows]

    dept_types = db.query(DynamicReportType).filter(
        DynamicReportType.department_id == department_id,
        DynamicReportType.is_active == 1
    ).all()
    if not dept_types:
        return []

    type_ids = [t.id for t in dept_types]
    subtypes = db.query(DynamicReportSubtype).filter(
        DynamicReportSubtype.type_id.in_(type_ids),
        DynamicReportSubtype.is_active == 1
    ).all()
    return [subtype.id for subtype in subtypes]


def _get_user_rows_for_date(db: Session, user_id: int, target_date: date) -> List[UserDailyRow]:
    """Get user's custom rows for a specific date."""
    return db.query(UserDailyRow).filter(
        UserDailyRow.user_id == user_id,
        UserDailyRow.attendance_date == target_date
    ).all()


def _get_user_department_assignments(db: Session, user_id: int) -> List[UserDepartment]:
    return db.query(UserDepartment).filter(UserDepartment.user_id == user_id).all()


def _get_user_department_id(db: Session, user_id: int, requested_department_id: Optional[int] = None) -> int:
    """Get the active department id for a user.

    Prefers explicit user department assignments. If a single assignment
    exists, it is used automatically. If multiple assignments exist, the
    primary assignment is preferred, otherwise the first assignment is used.
    Legacy user.department fallback is preserved for backward compatibility.
    """
    assignments = _get_user_department_assignments(db, user_id)
    if assignments:
        if requested_department_id is not None:
            for assignment in assignments:
                if assignment.department_id == requested_department_id:
                    return requested_department_id
            raise HTTPException(status_code=400, detail="Requested department is not assigned to this user")

        if len(assignments) == 1:
            return assignments[0].department_id

        primary_assignment = next((a for a in assignments if a.is_primary == 1), None)
        if primary_assignment:
            return primary_assignment.department_id

        return assignments[0].department_id
    # No explicit assignments found: do not infer department from the
    # legacy `User.department` string. Require explicit `UserDepartment`
    # assignments for multi-department correctness.
    raise HTTPException(status_code=400, detail="User has no department assignments")


def _get_report_data_for_date(db: Session, user_id: int, target_date: date, department_id: Optional[int] = None, subtype_id: Optional[int] = None) -> List[DailyReportData]:
    """Get report data for a specific user, date, and department."""
    query = db.query(DailyReportData).filter(
        DailyReportData.user_id == user_id,
        DailyReportData.attendance_date == target_date
    )
    if department_id is not None:
        query = query.filter(DailyReportData.department_id == department_id)
    if subtype_id is not None:
        query = query.filter(DailyReportData.subtype_id == subtype_id)
    return query.all()


# ============================================================
# ATTENDANCE REPORTS
# ============================================================

@router.get("/attendance")
def attendance_report(
    year: int,
    month: int,
    department_id: Optional[int] = Query(None),
    department: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    team_member_ids = require_team_permission(db, current_user, "reports.team_view")
    # Compute start (first day) and end (first day of next month) to cover entire month
    start_date = date(year, month, 1)
    if month == 12:
        end_date = date(year + 1, 1, 1)
    else:
        end_date = date(year, month + 1, 1)

    query = db.query(Attendance).join(User).filter(
        Attendance.attendance_date >= start_date,
        Attendance.attendance_date < end_date,
    )
    if effective_role_key(current_user) == "team_leader":
        query = query.filter(Attendance.user_id.in_(team_member_ids))
    if department_id is not None:
        query = query.join(UserDepartment, User.id == UserDepartment.user_id).filter(
            UserDepartment.department_id == department_id
        )
    elif department:
        # Resolve department name to dynamic Department and filter by assignment
        department_obj = db.query(Department).filter(func.lower(func.trim(Department.name)) == department.strip().lower(), Department.is_active == 1).first()
        if not department_obj:
            raise HTTPException(status_code=404, detail="Department not found")
        query = query.join(UserDepartment, User.id == UserDepartment.user_id).filter(
            UserDepartment.department_id == department_obj.id
        )

    records = query.all()
    grace_history = (
        load_grace_change_history(db)
        if any(record.check_in for record in records)
        else None
    )
    result = []
    for r in records:
        # Get all reports for this date
        report_display = get_all_reports_for_date(db, r.user_id, r.attendance_date)
        status = determine_attendance_status_for_date(
            db, r.user_id, r.attendance_date, grace_history=grace_history
        )
        result.append({
            "user_id": r.user_id,
            "user_name": r.user.name,
            "department": r.user.department,
            "date": r.attendance_date.isoformat(),
            "check_in": iso_with_offset(r.check_in),
            "check_out": iso_with_offset(r.check_out),
            "status": status,
            "reason": r.reason,
            "report": report_display,
            "has_report": report_display != "Not Submitted",
        })
    
    return result



@router.get("/attendance/export")
def export_attendance_csv(
    year: int,
    month: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not has_permission(current_user, "reports.export", db):
        raise HTTPException(status_code=403, detail="You do not have permission to export reports")
    team_member_ids = require_team_permission(db, current_user, "reports.team_view")
    start_date = date(year, month, 1)
    if month == 12:
        end_date = date(year + 1, 1, 1)
    else:
        end_date = date(year, month + 1, 1)

    records_query = (
        db.query(Attendance)
        .join(User)
        .filter(Attendance.attendance_date >= start_date, Attendance.attendance_date < end_date)
    )
    if effective_role_key(current_user) == "team_leader":
        records_query = records_query.filter(Attendance.user_id.in_(team_member_ids))
    records = records_query.all()
    grace_history = (
        load_grace_change_history(db)
        if any(record.check_in for record in records)
        else None
    )

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Employee", "Department", "Date", "Check In", "Check Out", "Total Hours", "Status", "Report"])
    for r in records:
        total_hours = ""
        if r.check_in and r.check_out:
            minutes = int((r.check_out - r.check_in).total_seconds() // 60)
            total_hours = f"{minutes // 60}h {minutes % 60}m"
        
        # Get all reports for this date
        report_display = get_all_reports_for_date(db, r.user_id, r.attendance_date)
        status = determine_attendance_status_for_date(
            db, r.user_id, r.attendance_date, grace_history=grace_history
        )

        writer.writerow(
            [
                r.user.name,
                r.user.department,
                r.attendance_date.isoformat(),
                iso_with_offset(r.check_in) if r.check_in else "",
                iso_with_offset(r.check_out) if r.check_out else "",
                total_hours,
                status,
                report_display.replace("\n", " | "),
            ]
        )
    buffer.seek(0)

    filename = f"attendance_report_{year}_{month:02d}.csv"
    return StreamingResponse(
        buffer,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ============================================================
# EMPLOYEE SUMMARY
# ============================================================

@router.get("/employee-summary")
def employee_wise_summary(
    year: int,
    month: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    One row per active employee, covering the given month:
    attendance counts, Paid/LWP(Unpaid)/Privilege leave days taken, their
    current Carry Forward balance, and whether they have any pending or
    approved Encashment request on record.
    """
    if not has_permission(current_user, "monthly_summary.view", db):
        raise HTTPException(status_code=403, detail="You do not have permission to view monthly summary")
    team_member_ids = require_team_permission(db, current_user, "reports.team_view")
    users_query = db.query(User).filter(User.status == "active")
    if effective_role_key(current_user) == "team_leader":
        users_query = users_query.filter(User.id.in_(team_member_ids))
    users = [user for user in users_query.all() if effective_role_key(user) != "superadmin"]
    results = []

    start_date = date(year, month, 1)
    end_date = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    grace_history = load_grace_change_history(db) if users else None

    for user in users:
        accrue_monthly_leave(db, user)

        raw_records = (
            db.query(Attendance)
            .filter(
                Attendance.user_id == user.id,
                Attendance.attendance_date >= start_date,
                Attendance.attendance_date < end_date,
            )
            .all()
        )
        if user.date_of_joining:
            raw_records = [
                record for record in raw_records
                if record.attendance_date >= user.date_of_joining
            ]
        # Legacy duplicate rows must not inflate monthly totals. Count exactly
        # one record per date; a manual override is always the final status.
        records_by_date = {}
        for record in raw_records:
            existing = records_by_date.get(record.attendance_date)
            if existing is None or (
                (bool(record.manual_override), record.check_in is not None, record.check_out is not None, record.id)
                > (bool(existing.manual_override), existing.check_in is not None, existing.check_out is not None, existing.id)
            ):
                records_by_date[record.attendance_date] = record
        records = records_by_date.values()
        summary = {"Present": 0, "Late": 0, "Half Day": 0, "Absent": 0, "WFH": 0, "Leave": 0, "Extra Working Day": 0}
        for r in records:
            status = determine_attendance_status_for_date(
                db, user.id, r.attendance_date, grace_history=grace_history
            )
            if status == "Holiday":
                continue
            update_summary_counts(summary, status)

        leave_requests_this_month = (
            db.query(LeaveRequest)
            .filter(
                LeaveRequest.user_id == user.id,
                LeaveRequest.status == "Approved",
                LeaveRequest.from_date < end_date,
                LeaveRequest.to_date >= start_date,
            )
            .all()
        )
        category_counts = _count_final_leave_category_days(
            db,
            user.id,
            leave_requests_this_month,
            start_date,
            end_date,
            grace_history=grace_history,
        )
        paid_leave_days = category_counts["Paid"]
        carried_leave_used_days = category_counts["Carried"]
        lwp_days = category_counts["Unpaid"]
        privilege_leave_days = category_counts["Privilege"]
        emergency_leave_days = category_counts["Emergency"]
        sick_leave_days = category_counts["Sick"]

        used_paid_this_month = paid_leave_days > 0
        has_encashment_on_record = (
            db.query(LeaveEncashmentRequest)
            .filter(
                LeaveEncashmentRequest.user_id == user.id,
                LeaveEncashmentRequest.status.in_(["Pending", "Approved"]),
            )
            .first()
            is not None
        )

        results.append(
            {
                "user_id": user.id,
                "name": user.name,
                "department": user.department,
                **summary,
                "Paid Leave": paid_leave_days,
                "Carried Leave Used": carried_leave_used_days,
                "LWP": lwp_days,
                "Carry Forward Balance": user.carried_leave or 0,
                "Used Paid Leave This Month": used_paid_this_month,
                "Privilege Leave": privilege_leave_days,
                "Emergency Leave": emergency_leave_days,
                "Sick Leave": sick_leave_days,
                "Encashed": 1 if has_encashment_on_record else 0,
            }
        )

    return results


# ============================================================
# LEAVE SUMMARY
# ============================================================

@router.get("/leave-summary")
def leave_summary(
    year: Optional[int] = Query(None, ge=2020, le=2100),
    month: Optional[int] = Query(None, ge=1, le=12),
    db: Session = Depends(get_db), current_user: User = Depends(require_admin_permission("monthly_summary.view"))
):
    users = [
        user
        for user in db.query(User).filter(User.status == "active").all()
        if effective_role_key(user) != "superadmin"
    ]
    grace_history = (
        load_grace_change_history(db)
        if year is not None and month is not None and users
        else None
    )
    results = []
    for user in users:
        accrue_monthly_leave(db, user)
        used = get_used_paid_leave_days(db, user.id)
        remaining = get_remaining_leave(db, user)
        leave_query = db.query(LeaveRequest).filter(
            LeaveRequest.user_id == user.id,
            LeaveRequest.status == "Approved",
        )
        if year and month:
            start_date = date(year, month, 1)
            end_date = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
            leave_query = leave_query.filter(
                LeaveRequest.from_date < end_date,
                LeaveRequest.to_date >= start_date,
            )
        approved_leaves = leave_query.all()
        if year and month:
            category_counts = _count_final_leave_category_days(
                db,
                user.id,
                approved_leaves,
                start_date,
                end_date,
                grace_history=grace_history,
            )
        else:
            category_counts = count_leave_category_days(approved_leaves)
        paid_leave = category_counts["Paid"]
        unpaid_leave = category_counts["Unpaid"]
        privilege_leave = category_counts["Privilege"]
        emergency_leave = category_counts["Emergency"]
        sick_leave = category_counts["Sick"]
        results.append(
            {
                "user_id": user.id,
                "name": user.name,
                "department": user.department,
                "carried_leave": user.carried_leave or 0,
                "used_leave": used,
                "paid_leave": paid_leave,
                "unpaid_leave": unpaid_leave,
                "privilege_leave": privilege_leave,
                "emergency_leave": emergency_leave,
                "sick_leave": sick_leave,
                "leave_encashed": user.leave_encashed or 0,
                "remaining_leave": remaining,
            }
        )
    return results


# ============================================================
# DAILY REPORTS - GET REPORTS FOR A USER
# ============================================================
@router.get("/all")
def get_all_reports(
    year: Optional[int] = Query(None, ge=2020, le=2100),
    month: Optional[int] = Query(None, ge=1, le=12),
    user_id: Optional[int] = Query(None),
    employee_ids: Optional[List[int]] = Query(None),
    team_ids: Optional[List[int]] = Query(None),
    department_id: Optional[int] = Query(None),
    date_value: Optional[date] = Query(None),
    from_date: Optional[date] = Query(None),
    to_date: Optional[date] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Admin gets all reports from daily_report_data table."""
    team_member_ids = require_team_permission(db, current_user, "reports.team_view")
    if effective_role_key(current_user) == "team_leader":
        team_member_ids = list(dict.fromkeys([current_user.id, *team_member_ids]))
        if user_id is not None and user_id not in set(team_member_ids):
            raise HTTPException(status_code=403, detail="Employee is outside your active team")
        if employee_ids and not set(employee_ids).issubset(set(team_member_ids)):
            raise HTTPException(status_code=403, detail="Employee is outside your active team")
        employee_ids = employee_ids or (None if team_ids else team_member_ids)
        if team_ids:
            requested_team_employee_ids = {
                employee_id for (employee_id,) in db.query(TeamMember.employee_id)
                .filter(TeamMember.team_id.in_(team_ids))
                .all()
            }
            if not requested_team_employee_ids.issubset(set(team_member_ids)):
                raise HTTPException(status_code=403, detail="Team is outside your active team")
    
    # Join once up front so every selected filter is applied to the same result
    # set.  In particular, do not silently ignore an unknown department ID.
    query = db.query(DailyReportData).join(User, DailyReportData.user_id == User.id)
    
    if from_date and to_date:
        if from_date > to_date:
            raise HTTPException(status_code=400, detail="from_date cannot be after to_date")
        query = query.filter(
            DailyReportData.attendance_date >= from_date,
            DailyReportData.attendance_date <= to_date,
        )
    elif year and month:
        start_date = date(year, month, 1)
        if month == 12:
            end_date = date(year + 1, 1, 1)
        else:
            end_date = date(year, month + 1, 1)
        query = query.filter(
            DailyReportData.attendance_date >= start_date,
            DailyReportData.attendance_date < end_date
        )
    
    selected_employee_ids = set(employee_ids or [])
    if team_ids:
        selected_employee_ids.update(employee_id for (employee_id,) in db.query(TeamMember.employee_id).filter(TeamMember.team_id.in_(team_ids)).all())
    if selected_employee_ids:
        query = query.filter(DailyReportData.user_id.in_(selected_employee_ids))
    elif user_id is not None:
        query = query.filter(DailyReportData.user_id == user_id)

    if department_id is not None:
        department = db.query(Department).filter(Department.id == department_id, Department.is_active == 1).first()
        if not department:
            raise HTTPException(status_code=404, detail="Department not found")
        query = query.join(UserDepartment, User.id == UserDepartment.user_id).filter(
            UserDepartment.department_id == department_id
        )

    if date_value is not None:
        query = query.filter(DailyReportData.attendance_date == date_value)
    
    reports = query.order_by(DailyReportData.attendance_date.desc()).all()
    
    result = []
    for report in reports:
        user = db.query(User).filter(User.id == report.user_id).first()
        subtype = db.query(DynamicReportSubtype).filter(DynamicReportSubtype.id == report.subtype_id).first()
        report_type = db.query(DynamicReportType).filter(DynamicReportType.id == subtype.type_id).first() if subtype else None
        
        # Build report_display for the frontend
        report_display = ""
        
        dept = db.query(Department).filter(Department.id == report.department_id).first()
        if dept and dept.name in ["HR", "IT"]:
            # HR/IT - show description
            report_display = report.description if report.description else "—"
        else:
            # B2B/B2C - show type, subtype, quantity, duration
            parts = []
            if report_type and subtype:
                parts.append(f"{report_type.name} → {subtype.name}")
            elif subtype:
                parts.append(subtype.name)
            
            details = []
            if report.quantity is not None:
                details.append(f"Qty: {report.quantity}")
            if report.duration:
                details.append(f"Duration: {report.duration}")
            if details:
                parts.append(f"({', '.join(details)})")
            
            report_display = " | ".join(parts) if parts else "—"
        
        result.append({
            "id": report.id,
            "user_id": report.user_id,
            "user_name": user.name if user else "Unknown",
            "department_id": report.department_id,
            # This is the department at submission time, never the user's
            # current assignment.
            "department_name": report.department_name or (dept.name if dept else ""),
            "attendance_date": report.attendance_date.isoformat(),
            "type_name": report_type.name if report_type else None,
            "subtype_name": subtype.name if subtype else None,
            "quantity": report.quantity,
            "duration": report.duration,
            "description": report.description,
            "report_display": report_display,
            "status": "submitted",
            "submitted_at": iso_with_offset(report.submitted_at) if report.submitted_at else None,
        })

    # Add visible markers for non-working dates between submitted reports.
    # This preserves report rows while making weekend/holiday gaps auditable.
    report_dates_by_user: dict[int, set[date]] = {}
    report_bounds_by_user: dict[int, tuple[date, date]] = {}
    for row in result:
        report_date = date.fromisoformat(row["attendance_date"])
        report_dates_by_user.setdefault(row["user_id"], set()).add(report_date)
        current_bounds = report_bounds_by_user.get(row["user_id"])
        if current_bounds is None:
            report_bounds_by_user[row["user_id"]] = (report_date, report_date)
        else:
            report_bounds_by_user[row["user_id"]] = (
                min(current_bounds[0], report_date),
                max(current_bounds[1], report_date),
            )

    holiday_rows = db.query(Holiday).all()
    existing_marker_dates = {
        (row["user_id"], date.fromisoformat(row["attendance_date"]))
        for row in result
        if row.get("status") == "non_working_day"
    }
    common_marker_dates: set[date] = set()
    common_marker_candidates: dict[date, str] = {}
    for user_id, (first_date, last_date) in report_bounds_by_user.items():
        employee = db.query(User).filter(User.id == user_id).first()
        if not employee:
            continue
        current_date = first_date
        while current_date <= last_date:
            if current_date not in report_dates_by_user[user_id] and (user_id, current_date) not in existing_marker_dates:
                holiday = next(
                    (item for item in holiday_rows
                     if item.holiday_date == current_date and holiday_applies_to_user(db, item, user_id)),
                    None,
                )
                is_common_holiday = holiday is not None and holiday.applies_to == "all_users"
                label = holiday.holiday_name if holiday else ("Weekoff" if is_weekly_off(current_date, db) else None)
                if label:
                    if is_weekly_off(current_date, db) or is_common_holiday:
                        common_marker_dates.add(current_date)
                        common_marker_candidates[current_date] = label
                        current_date += timedelta(days=1)
                        continue
                    result.append({
                        "id": -((user_id * 1000000) + current_date.toordinal()),
                        "user_id": user_id,
                        "user_name": employee.name,
                        "department_id": 0,
                        "department_name": employee.department or "",
                        "attendance_date": current_date.isoformat(),
                        "type_name": None,
                        "subtype_name": None,
                        "quantity": None,
                        "duration": None,
                        "description": label,
                        "report_display": label,
                        "status": label,
                        "day_label": label,
                        "submitted_at": None,
                    })
            current_date += timedelta(days=1)

    for marker_date in common_marker_dates:
        label = common_marker_candidates[marker_date]
        result.append({
            "id": -(marker_date.toordinal()),
            "user_id": 0,
            "user_name": "All employees",
            "department_id": 0,
            "department_name": "",
            "attendance_date": marker_date.isoformat(),
            "type_name": None,
            "subtype_name": None,
            "quantity": None,
            "duration": None,
            "description": label,
            "report_display": label,
            "status": label,
            "day_label": label,
            "submitted_at": None,
        })
    
    return result

# ============================================================
# DAILY REPORTS - GET REPORT HIERARCHY
# ============================================================

@router.get("/hierarchy")
def get_report_hierarchy(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get the complete report hierarchy (departments → types → subtypes) for the frontend form."""
    departments = db.query(ReportDepartment).order_by(ReportDepartment.name).all()
    
    result = []
    for dept in departments:
        dept_data = {
            "id": dept.id,
            "name": dept.name,
            "is_plain": dept.name in ["HR", "IT"],
            "types": []
        }
        
        if dept.name not in ["HR", "IT"]:
            types = db.query(ReportType).filter(
                ReportType.department_id == dept.id
            ).order_by(ReportType.sort_order).all()
            
            for t in types:
                subtypes = db.query(ReportSubtype).filter(
                    ReportSubtype.type_id == t.id
                ).order_by(ReportSubtype.sort_order).all()
                
                dept_data["types"].append({
                    "id": t.id,
                    "name": t.name,
                    "subtypes": [
                        {
                            "id": s.id,
                            "name": s.name,
                            "has_quantity": s.has_quantity,
                            "has_duration": s.has_duration,
                        }
                        for s in subtypes
                    ]
                })
        
        result.append(dept_data)
    
    return result


# ============================================================
# DAILY REPORTS - SUBMIT REPORT
# ============================================================

@router.post("/submit", status_code=201)
def submit_report(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Submit a daily report."""
    user_id = payload.get("user_id") if has_permission(current_user, "reports.all_view", db) else current_user.id
    
    if not has_permission(current_user, "reports.all_view", db):
        user_id = current_user.id
    
    attendance_date = payload.get("attendance_date")
    department_id = payload.get("department_id")
    type_id = payload.get("type_id")
    subtype_id = payload.get("subtype_id")
    quantity = payload.get("quantity")
    duration = payload.get("duration")
    description = payload.get("description")
    
    if not attendance_date or not department_id:
        raise HTTPException(status_code=400, detail="Missing required fields")
    
    # Create new report
    report = DailyReport(
        user_id=user_id,
        attendance_date=attendance_date,
        department_id=department_id,
        type_id=type_id if type_id else None,
        subtype_id=subtype_id if subtype_id else None,
        quantity=quantity if quantity is not None else None,
        duration=duration if duration else None,
        description=description if description else None,
        status="submitted"
    )
    db.add(report)
    db.add(ActivityLog(
        user_id=current_user.id,
        activity=f"Submitted daily report for user #{user_id} on {attendance_date}",
    ))
    db.commit()
    db.refresh(report)
    
    return {"message": "Report submitted successfully", "report_id": report.id}


# ============================================================
# DYNAMIC REPORT SYSTEM - NEW ENDPOINTS
# ============================================================

# ---------- Report Structure ----------
@router.get("/structure")
def get_report_structure(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get complete report structure: departments, types, subtypes, fields, default rows."""
    departments = db.query(Department).filter(Department.is_active == 1).order_by(Department.name).all()
    
    types = db.query(DynamicReportType).filter(DynamicReportType.is_active == 1).all()
    subtypes = db.query(DynamicReportSubtype).filter(DynamicReportSubtype.is_active == 1).all()
    fields = db.query(DynamicReportField).filter(DynamicReportField.is_active == 1).order_by(DynamicReportField.sort_order).all()
    default_rows = db.query(ReportDefaultRow).filter(ReportDefaultRow.is_default == 1).all()
    
    return {
        "departments": departments,
        "types": types,
        "subtypes": subtypes,
        "fields": fields,
        "default_rows": default_rows
    }


# ---------- User Daily Report ----------
@router.get("/user-report")
def get_user_daily_report(
    date: date = Query(...),
    department_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get user's daily report with default and custom rows."""
    user_id = current_user.id
    
    # Determine selected department for this user, honoring assignments when provided.
    if department_id is not None:
        dept_id = _get_user_department_id(db, user_id, department_id)
    else:
        dept_id = _get_user_department_id(db, user_id)

    dept = db.query(Department).filter(Department.id == dept_id, Department.is_active == 1).first()
    department_name = dept.name if dept else "Unknown"

    assignments = _get_user_department_assignments(db, user_id)
    assigned_departments = []
    for assignment in assignments:
        assigned_dept = db.query(Department).filter(Department.id == assignment.department_id).first()
        assigned_departments.append({
            "id": assignment.department_id,
            "name": assigned_dept.name if assigned_dept else "Unknown",
            "is_primary": bool(assignment.is_primary)
        })

    # Get default rows for department
    default_subtype_ids = _get_default_rows(db, dept_id)
    
    # Get user's custom rows for this date
    user_rows = db.query(UserDailyRow).filter(
        UserDailyRow.user_id == user_id,
        UserDailyRow.attendance_date == date
    ).all()
    
    custom_rows = []
    for row in user_rows:
        custom_rows.append({
            "id": row.id,
            "user_id": row.user_id,
            "attendance_date": row.attendance_date.isoformat(),
            "subtype_id": row.subtype_id,
            "is_custom": row.is_custom
        })
    
    # Get all report data for this date and selected department
    report_data = _get_report_data_for_date(db, user_id, date, dept_id)
    
    # Get all subtypes for this department
    all_subtypes = db.query(DynamicReportSubtype).filter(
        DynamicReportSubtype.is_active == 1
    ).all()
    
    return {
        "date": date.isoformat(),
        "department_id": dept_id,
        "department_name": department_name,
        "assigned_departments": assigned_departments,
        "default_subtype_ids": default_subtype_ids,
        "custom_subtype_ids": [row.subtype_id for row in user_rows],
        "custom_rows": custom_rows,
        "report_data": report_data,
        "all_subtypes": all_subtypes
    }


# ---------- User Add Custom Row ----------
@router.post("/user-row")
def add_user_row(
    payload: UserDailyRowCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Add a custom row for a specific date."""
    # Check if row already exists
    existing = db.query(UserDailyRow).filter(
        UserDailyRow.user_id == current_user.id,
        UserDailyRow.attendance_date == payload.attendance_date,
        UserDailyRow.subtype_id == payload.subtype_id
    ).first()
    
    if existing:
        raise HTTPException(status_code=400, detail="Row already exists for this date")
    
    new_row = UserDailyRow(
        user_id=current_user.id,
        attendance_date=payload.attendance_date,
        subtype_id=payload.subtype_id,
        is_custom=True
    )
    db.add(new_row)
    db.commit()
    db.refresh(new_row)
    
    log_activity(db, current_user.id, f"Added custom row for {payload.attendance_date}")
    db.commit()
    
    return {"message": "Row added successfully", "row_id": new_row.id}


# ---------- User Remove Custom Row ----------
@router.delete("/user-row/{row_id}")
def remove_user_row(
    row_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Remove a custom row for a specific date."""
    row = db.query(UserDailyRow).filter(
        UserDailyRow.id == row_id,
        UserDailyRow.user_id == current_user.id
    ).first()
    
    if not row:
        raise HTTPException(status_code=404, detail="Row not found")
    
    db.delete(row)
    db.commit()
    
    log_activity(db, current_user.id, f"Removed custom row {row_id}")
    
    return {"message": "Row removed successfully"}


# ---------- Save Report Data ----------
@router.post("/report-data")
def save_report_data(
    payload: DailyReportDataCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Save or update report data for a specific date and subtype."""
    
    if payload.attendance_date < date.today():
        approval = db.query(PastReportSubmissionRequest).filter(
            PastReportSubmissionRequest.user_id == current_user.id,
            PastReportSubmissionRequest.attendance_date == payload.attendance_date,
            PastReportSubmissionRequest.status == "Approved",
        ).first()
        if not approval:
            raise HTTPException(status_code=403, detail="Approval is required before submitting a past-day report")

    department_id = _get_user_department_id(db, current_user.id, payload.department_id)
    department = db.query(Department).filter(Department.id == department_id).first()

    # Build query based on whether subtype_id is provided
    query = db.query(DailyReportData).filter(
        DailyReportData.user_id == current_user.id,
        DailyReportData.attendance_date == payload.attendance_date,
        DailyReportData.department_id == department_id
    )
    
    # Only filter by subtype_id if it's not None
    if payload.subtype_id is not None:
        query = query.filter(DailyReportData.subtype_id == payload.subtype_id)
    else:
        query = query.filter(DailyReportData.subtype_id.is_(None))
    
    existing = query.first()
    
    if existing:
        # Update existing
        old_values = {
            "quantity": existing.quantity,
            "duration": existing.duration,
            "description": existing.description,
            "custom_fields": existing.custom_fields,
        }
        existing.quantity = payload.quantity
        existing.duration = payload.duration
        existing.description = payload.description
        existing.custom_fields = payload.custom_fields
        if not existing.department_name and department:
            existing.department_name = department.name
        existing.updated_at = datetime.now(IST)
        for field, old_value, new_value in (
            ("Quantity", old_values["quantity"], existing.quantity),
            ("Duration", old_values["duration"], existing.duration),
            ("Description", old_values["description"], existing.description),
            ("Custom fields", old_values["custom_fields"], existing.custom_fields),
        ):
            if str(old_value) != str(new_value):
                record_changed_log(db, current_user.id, current_user.id, "reports",
                                   f"{payload.attendance_date} - {field}", old_value, new_value)
        log_activity(db, current_user.id, f"Updated report data for {payload.attendance_date}")
        db.commit()
        db.refresh(existing)
        return {"message": "Report data updated successfully", "data_id": existing.id}
    else:
        # Create new
        new_data = DailyReportData(
            user_id=current_user.id,
            attendance_date=payload.attendance_date,
            department_id=department_id,
            department_name=department.name if department else None,
            subtype_id=payload.subtype_id,
            quantity=payload.quantity,
            duration=payload.duration,
            description=payload.description,
            custom_fields=payload.custom_fields,
            submitted_at=datetime.now(IST)
        )
        db.add(new_data)
        log_activity(db, current_user.id, f"Added report data for {payload.attendance_date}")
        db.commit()
        db.refresh(new_data)
        return {"message": "Report data saved successfully", "data_id": new_data.id}

# ---------- User Report History ----------
@router.get("/history")
def get_report_history(
    days: Optional[int] = Query(None, ge=1, le=3650),
    month: Optional[int] = Query(None, ge=1, le=12),
    date_value: Optional[date] = Query(None),
    department_id: Optional[int] = Query(None),
    user_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get user's report history with optional month/date filters."""
    target_user_id = current_user.id
    if user_id is not None and user_id != current_user.id:
        if has_permission(current_user, "reports.all_view", db):
            target_user_id = user_id
        else:
            require_team_member_access(db, current_user, user_id, "reports.team_view")
            target_user_id = user_id
    query = db.query(DailyReportData).filter(DailyReportData.user_id == target_user_id)

    if date_value is not None:
        query = query.filter(DailyReportData.attendance_date == date_value)
    elif month is not None:
        query = query.filter(func.extract("month", DailyReportData.attendance_date) == month)
    elif days is not None:
        end_date = date.today()
        start_date = end_date - timedelta(days=days)
        query = query.filter(
            DailyReportData.attendance_date >= start_date,
            DailyReportData.attendance_date <= end_date
        )

    if department_id is not None:
        department = db.query(Department).filter(Department.id == department_id, Department.is_active == 1).first()
        if not department:
            raise HTTPException(status_code=404, detail="Department not found")
        query = query.filter(DailyReportData.department_id == department_id)

    reports = query.order_by(DailyReportData.attendance_date.desc()).all()
    
    result = []
    for report in reports:
        department = db.query(Department).filter(Department.id == report.department_id).first() if report.department_id else None
        subtype = db.query(DynamicReportSubtype).filter(DynamicReportSubtype.id == report.subtype_id).first()
        report_type = db.query(DynamicReportType).filter(DynamicReportType.id == subtype.type_id).first() if subtype else None
        result.append({
            "id": report.id,
            "user_id": report.user_id,
            "department_id": report.department_id,
            # department_name is an immutable snapshot from submission time.
            # The live lookup only supports legacy rows that predate the snapshot.
            "department_name": report.department_name or (department.name if department else ""),
            "attendance_date": report.attendance_date.isoformat(),
            "subtype_id": report.subtype_id,
            "type_name": report_type.name if report_type else None,
            "subtype_name": subtype.name if subtype else None,
            "quantity": report.quantity,
            "duration": report.duration,
            "description": report.description,
            "submitted_at": report.submitted_at.isoformat() if report.submitted_at else None,
        })

    # Include non-working dates between this employee's submitted reports so
    # the individual user view does not hide calendar gaps.
    if result:
        report_dates = {date.fromisoformat(row["attendance_date"]) for row in result}
        first_date = min(report_dates)
        last_date = max(report_dates)
        holiday_rows = db.query(Holiday).filter(
            Holiday.holiday_date >= first_date,
            Holiday.holiday_date <= last_date,
        ).all()
        current_date = first_date
        while current_date <= last_date:
            if current_date not in report_dates:
                holiday = next(
                    (item for item in holiday_rows
                     if item.holiday_date == current_date and holiday_applies_to_user(db, item, target_user_id)),
                    None,
                )
                label = holiday.holiday_name if holiday else (
                    "Weekoff" if is_weekly_off(current_date, db) else None
                )
                if label:
                    result.append({
                        "id": -((target_user_id * 1000000) + current_date.toordinal()),
                        "user_id": target_user_id,
                        "department_id": None,
                        "department_name": "",
                        "attendance_date": current_date.isoformat(),
                        "subtype_id": None,
                        "type_name": None,
                        "subtype_name": None,
                        "quantity": None,
                        "duration": None,
                        "description": label,
                        "day_label": label,
                        "submitted_at": None,
                    })
            current_date += timedelta(days=1)

    result.sort(key=lambda row: row["attendance_date"], reverse=True)
    return result


@router.post("/past-submission-requests", status_code=201)
def request_past_report_submission(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        attendance_date = date.fromisoformat(payload.get("attendance_date", ""))
    except ValueError:
        raise HTTPException(status_code=400, detail="attendance_date must be YYYY-MM-DD")
    if attendance_date >= date.today():
        raise HTTPException(status_code=400, detail="A past date is required")
    reason = (payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(status_code=422, detail="A reason is required")

    request = db.query(PastReportSubmissionRequest).filter(
        PastReportSubmissionRequest.user_id == current_user.id,
        PastReportSubmissionRequest.attendance_date == attendance_date,
    ).first()
    if request and request.status == "Approved":
        return {"id": request.id, "status": request.status, "message": "This date is already approved"}
    if request and request.status == "Submitted":
        raise HTTPException(status_code=409, detail="A report has already been submitted for this approved date")
    if request is None:
        request = PastReportSubmissionRequest(user_id=current_user.id, attendance_date=attendance_date)
        db.add(request)
    request.reason = reason
    request.status = "Pending"
    request.reviewed_by = None
    request.reviewed_at = None
    db.add(ActivityLog(
        user_id=current_user.id,
        activity=f"Requested {request.attendance_date} past report submission approval for {current_user.name}",
    ))
    approver_ids = set(get_admin_user_ids(
        db,
        actor_user_id=current_user.id,
        permission_key="requests.manage",
    ))
    approver_ids.update(get_approver_user_ids(
        db,
        employee_id=current_user.id,
        actor_user_id=current_user.id,
        permission_key="report_approvals.approve",
    ))
    for admin_id in approver_ids:
        create_notification(
            db,
            recipient_user_id=admin_id,
            actor_user_id=current_user.id,
            notification_type="report.submitted",
            title="New report approval request",
            message=f"{current_user.name} requested permission to submit a report for {attendance_date}.",
            route="/requests",
            entity_type="past_report_submission",
            entity_id=request.id,
        )
    db.commit()
    db.refresh(request)
    return {"id": request.id, "status": request.status, "message": "Past report submission request sent"}


@router.get("/past-submission-requests")
def list_past_report_submission_requests(
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    query = db.query(PastReportSubmissionRequest)
    if effective_role_key(current_user) == "team_leader":
        if not has_permission(current_user, "report_approvals.team_view", db) and not has_permission(current_user, "report_approvals.all_view", db):
            raise HTTPException(status_code=403, detail="You do not have permission to view report approvals")
        if not has_permission(current_user, "report_approvals.all_view", db):
            require_team_permission(db, current_user, "report_approvals.team_view")
            team_ids = [current_user.id, *get_team_member_ids(db, current_user)]
            query = query.filter(PastReportSubmissionRequest.user_id.in_(team_ids))
    elif not has_permission(current_user, "requests.view", db) and not has_permission(current_user, "report_approvals.all_view", db):
        raise HTTPException(status_code=403, detail="You do not have permission to view these requests")
    rows = query.order_by(PastReportSubmissionRequest.requested_at.desc()).all()
    return [{"id": row.id, "user_id": row.user_id, "user_name": row.user.name if row.user else "Unknown", "attendance_date": row.attendance_date.isoformat(), "reason": row.reason, "status": row.status} for row in rows]


@router.get("/past-submission-requests/mine/approved")
def list_my_approved_past_report_dates(
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    rows = db.query(PastReportSubmissionRequest).filter(
        PastReportSubmissionRequest.user_id == current_user.id,
        PastReportSubmissionRequest.status == "Approved",
    ).order_by(PastReportSubmissionRequest.attendance_date.asc()).all()
    return [{"id": row.id, "attendance_date": row.attendance_date.isoformat()} for row in rows]


@router.post("/past-submission-requests/{request_id}/complete")
def complete_past_report_submission(
    request_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    request = db.query(PastReportSubmissionRequest).filter(
        PastReportSubmissionRequest.id == request_id,
        PastReportSubmissionRequest.user_id == current_user.id,
        PastReportSubmissionRequest.status == "Approved",
    ).first()
    if not request:
        raise HTTPException(status_code=404, detail="Approved past report request not found")
    submitted = db.query(DailyReportData).filter(
        DailyReportData.user_id == current_user.id,
        DailyReportData.attendance_date == request.attendance_date,
    ).first()
    if not submitted:
        raise HTTPException(status_code=409, detail="Submit the report before completing this approval")
    request.status = "Submitted"
    log_activity(
        db,
        current_user.id,
        f"Completed past report submission for {request.attendance_date} after approval #{request.id}",
    )
    db.commit()
    return {"message": "Past report submission completed"}


@router.put("/past-submission-requests/{request_id}")
def review_past_report_submission_request(
    request_id: int, payload: dict, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    request = db.query(PastReportSubmissionRequest).filter(PastReportSubmissionRequest.id == request_id).first()
    status = payload.get("status")
    if not request:
        raise HTTPException(status_code=404, detail="Request not found")
    if effective_role_key(current_user) == "team_leader":
        if not has_permission(current_user, "report_approvals.approve", db):
            raise HTTPException(status_code=403, detail="You do not have permission to approve report requests")
        if not is_team_member(db, current_user, request.user_id):
            raise HTTPException(status_code=403, detail="Employee is outside your active team")
    elif not has_permission(current_user, "requests.manage", db) and not has_permission(current_user, "report_approvals.approve", db):
        raise HTTPException(status_code=403, detail="You do not have permission to manage these requests")
    if status not in {"Approved", "Rejected"}:
        raise HTTPException(status_code=400, detail="status must be Approved or Rejected")
    request.status, request.reviewed_by, request.reviewed_at = status, current_user.id, datetime.now(IST)
    db.add(ActivityLog(
        user_id=current_user.id,
        activity=f"{status} past report submission request #{request.id} for {request.user.name if request.user else f'user #{request.user_id}'} ({request.attendance_date})",
    ))
    if request.user_id != current_user.id:
        create_notification(
            db,
            recipient_user_id=request.user_id,
            actor_user_id=current_user.id,
            notification_type=f"report.{status.lower()}",
            title=f"Report request {status.lower()}",
            message=f"Your past report submission request for {request.attendance_date} was {status.lower()}.",
            route="/admin-reports",
            entity_type="past_report_submission",
            entity_id=request.id,
        )
    db.commit()
    return {"message": f"Request {status.lower()}"}

# ---------- Admin: Add Department ----------
@router.post("/admin/departments", response_model=DepartmentOut)
def add_department(
    payload: DepartmentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("departments.manage"))
):
    """Admin adds a new department."""
    existing = db.query(Department).filter(Department.name == payload.name).first()
    if existing:
        raise HTTPException(status_code=400, detail="Department already exists")
    
    new_dept = Department(
        name=payload.name,
        is_active=1,
        created_by=current_user.id
    )
    db.add(new_dept)
    db.commit()
    db.refresh(new_dept)
    
    log_activity(db, current_user.id, f"Added department: {payload.name}")
    
    return new_dept


# ---------- Admin: Delete Department ----------
@router.get("/admin/departments/{department_id}/assignments")
def get_department_assignments(
    department_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("departments.view"))
):
    department = db.query(Department).filter(Department.id == department_id).first()
    if not department:
        raise HTTPException(status_code=404, detail="Department not found")

    assignments = db.query(UserDepartment).filter(UserDepartment.department_id == department_id).all()
    report_types = db.query(DynamicReportType).filter(DynamicReportType.department_id == department_id).all()
    subtype_count = db.query(DynamicReportSubtype).join(DynamicReportType).filter(DynamicReportType.department_id == department_id).count()
    default_row_count = db.query(ReportDefaultRow).filter(ReportDefaultRow.department_id == department_id).count()
    report_data_count = db.query(DailyReportData).filter(DailyReportData.department_id == department_id).count()

    result = []
    for assignment in assignments:
        user = db.query(User).filter(User.id == assignment.user_id).first()
        result.append({
            "id": assignment.id,
            "user_id": assignment.user_id,
            "user_name": user.name if user else "Unknown",
            "department_id": assignment.department_id,
            "is_primary": bool(assignment.is_primary),
            "created_at": assignment.created_at.isoformat() if assignment.created_at else None,
        })

    return {
        "count": len(assignments),
        "assignments": result,
        "report_type_count": len(report_types),
        "report_subtype_count": subtype_count,
        "default_row_count": default_row_count,
        "report_data_count": report_data_count,
    }


@router.post("/admin/departments/{department_id}/reassign-users")
def reassign_department_users(
    department_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("departments.manage")),
):
    """Move users and future report configuration before a department is deleted.

    Submitted report rows are intentionally never touched: their department ID and
    department-name snapshot remain historical records.
    """
    target_id = payload.get("target_department_id")
    if not isinstance(target_id, int) or target_id == department_id:
        raise HTTPException(status_code=400, detail="Select a different active department")

    source = db.query(Department).filter(Department.id == department_id, Department.is_active == 1).first()
    target = db.query(Department).filter(Department.id == target_id, Department.is_active == 1).first()
    if not source:
        raise HTTPException(status_code=404, detail="Department not found")
    if not target:
        raise HTTPException(status_code=404, detail="Reassignment department not found")

    assignments = db.query(UserDepartment).filter(UserDepartment.department_id == department_id).all()
    report_types = db.query(DynamicReportType).filter(DynamicReportType.department_id == department_id).all()
    default_rows = db.query(ReportDefaultRow).filter(ReportDefaultRow.department_id == department_id).all()
    affected_user_ids = {assignment.user_id for assignment in assignments}

    try:
        for assignment in assignments:
            duplicate = db.query(UserDepartment).filter(
                UserDepartment.user_id == assignment.user_id,
                UserDepartment.department_id == target.id,
            ).first()
            if duplicate:
                duplicate.is_primary = max(duplicate.is_primary, assignment.is_primary)
                db.delete(assignment)
            else:
                assignment.department_id = target.id

        for report_type in report_types:
            report_type.department_id = target.id
        for row in default_rows:
            row.department_id = target.id

        db.flush()
        for user_id in affected_user_ids:
            user = db.query(User).filter(User.id == user_id).first()
            assignments_for_user = db.query(UserDepartment).filter(UserDepartment.user_id == user_id).all()
            if user and assignments_for_user:
                primary = next((item for item in assignments_for_user if item.is_primary), assignments_for_user[0])
                if not primary.is_primary:
                    primary.is_primary = 1
                user.department = target.name if primary.department_id == target.id else user.department

        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Unable to reassign department users and configuration")

    log_activity(db, current_user.id, f"Reassigned department {source.name} to {target.name}")
    return {
        "message": "Users and future report configuration reassigned successfully",
        "reassigned_users": len(assignments),
        "reassigned_report_types": len(report_types),
        "reassigned_default_rows": len(default_rows),
        "preserved_historical_report_data_rows": db.query(DailyReportData).filter(DailyReportData.department_id == department_id).count(),
    }


@router.delete("/admin/departments/{department_id}")
def delete_department(
    department_id: int,
    reassign_department_id: Optional[int] = Query(None),
    remove_assignments: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("departments.manage"))
):
    """Delete a department safely by moving references or deactivating if unused."""
    department = db.query(Department).filter(Department.id == department_id, Department.is_active == 1).first()
    if not department:
        raise HTTPException(status_code=404, detail="Department not found")

    active_depts = db.query(Department).filter(Department.is_active == 1).count()
    if active_depts <= 1:
        raise HTTPException(status_code=400, detail="Cannot delete the last active department")

    if reassign_department_id == department_id:
        raise HTTPException(status_code=400, detail="Cannot reassign to the same department")

    target = None
    if reassign_department_id is not None:
        target = db.query(Department).filter(Department.id == reassign_department_id, Department.is_active == 1).first()
        if not target:
            raise HTTPException(status_code=404, detail="Reassignment department not found")

    assignments = db.query(UserDepartment).filter(UserDepartment.department_id == department_id).all()
    report_types = db.query(DynamicReportType).filter(DynamicReportType.department_id == department_id).all()
    default_rows = db.query(ReportDefaultRow).filter(ReportDefaultRow.department_id == department_id).all()
    report_data_rows = db.query(DailyReportData).filter(DailyReportData.department_id == department_id).all()

    non_user_usage = bool(report_types or default_rows or report_data_rows)
    has_user_assignments = bool(assignments)

    # Historical report rows deliberately remain attached to this now-inactive
    # department. Reassignment changes future assignments/defaults only.
    if has_user_assignments and target is None and not remove_assignments:
        raise HTTPException(
            status_code=400,
            detail="Department has assigned users. Reassign users before deleting it."
        )

    affected_user_ids = {assignment.user_id for assignment in assignments}

    # Earlier reads have started SQLAlchemy's implicit transaction. Close it
    # before opening the atomic write transaction (the production API error was
    # "A transaction is already begun on this Session").
    db.commit()
    with db.begin():
        if assignments:
            if remove_assignments:
                for assignment in assignments:
                    db.delete(assignment)
            else:
                # Reassign users safely, merging duplicate target assignments and preserving primary status.
                for assignment in assignments:
                    existing_target_assignment = db.query(UserDepartment).filter(
                        UserDepartment.user_id == assignment.user_id,
                        UserDepartment.department_id == target.id
                    ).first()

                    if existing_target_assignment:
                        if assignment.is_primary:
                            existing_target_assignment.is_primary = 1
                        db.delete(assignment)
                    else:
                        assignment.department_id = target.id

                    if assignment.is_primary and not remove_assignments:
                        user = db.query(User).filter(User.id == assignment.user_id).first()
                        if user:
                            user.department = target.name

        if target is not None:
            # Reassign report types and keep subtypes intact.
            for report_type in report_types:
                report_type.department_id = target.id

            # Reassign default rows.
            for row in default_rows:
                row.department_id = target.id


        if target is not None and not remove_assignments:
            # When a user's primary assignment was moved into a department they already had,
            # ensure one primary remains and remove duplicates if necessary.
            for assignment in db.query(UserDepartment).filter(UserDepartment.department_id == target.id).all():
                user_assignments = db.query(UserDepartment).filter(UserDepartment.user_id == assignment.user_id).all()
                if len(user_assignments) > 1:
                    primary_assignments = [a for a in user_assignments if a.is_primary == 1]
                    if len(primary_assignments) > 1:
                        for duplicate in primary_assignments[1:]:
                            duplicate.is_primary = 0
                    elif len(primary_assignments) == 0:
                        user_assignments[0].is_primary = 1
                        user = db.query(User).filter(User.id == user_assignments[0].user_id).first()
                        if user:
                            dept = db.query(Department).filter(Department.id == user_assignments[0].department_id).first()
                            if dept:
                                user.department = dept.name

        # Ensure user.department reflects an active primary assignment or fallback.
        for user_id in affected_user_ids:
            user = db.query(User).filter(User.id == user_id).first()
            if not user:
                continue
            primary_assignment = db.query(UserDepartment).filter(
                UserDepartment.user_id == user_id,
                UserDepartment.is_primary == 1
            ).first()
            if primary_assignment:
                dept = db.query(Department).filter(Department.id == primary_assignment.department_id).first()
                if dept:
                    user.department = dept.name
            else:
                remaining_assignments = db.query(UserDepartment).filter(UserDepartment.user_id == user_id).all()
                if remaining_assignments:
                    remaining_assignments[0].is_primary = 1
                    dept = db.query(Department).filter(Department.id == remaining_assignments[0].department_id).first()
                    if dept:
                        user.department = dept.name
                else:
                    user.department = "Unassigned"

        if target is None:
            # Delete the department's default rows.
            for row in default_rows:
                db.delete(row)

            # Delete report subtypes and report types.
            for report_type in report_types:
                subtypes = db.query(DynamicReportSubtype).filter(
                    DynamicReportSubtype.type_id == report_type.id
                ).all()

                for subtype in subtypes:
                    db.delete(subtype)

                db.delete(report_type)

        db.delete(department)

    log_activity(
        db,
        current_user.id,
        f"Deleted department {department.name}" +
        (f" and reassigned references to {target.name}" if target else "")
    )

    return {
        "message": f"Department '{department.name}' deleted successfully.",
        "reassigned_users": len(assignments) if target else 0,
        "reassigned_report_types": len(report_types) if target else 0,
        "reassigned_default_rows": len(default_rows) if target else 0,
        "preserved_historical_report_data_rows": len(report_data_rows),
    }

# ---------- Admin: Add Type ----------
@router.get("/admin/types", response_model=List[DynamicReportTypeOut])
def get_admin_report_types(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Admin gets all report types, including soft-disabled entries."""
    return db.query(DynamicReportType).order_by(
        DynamicReportType.sort_order,
        DynamicReportType.id,
    ).all()


@router.get("/admin/subtypes", response_model=List[DynamicReportSubtypeOut])
def get_admin_report_subtypes(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Admin gets all report subtypes, including soft-disabled entries."""
    return db.query(DynamicReportSubtype).order_by(
        DynamicReportSubtype.sort_order,
        DynamicReportSubtype.id,
    ).all()


@router.post("/admin/types", response_model=DynamicReportTypeOut)
def add_report_type(
    payload: DynamicReportTypeCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Admin adds a new report type."""
    new_type = DynamicReportType(
        department_id=payload.department_id,
        name=payload.name,
        sort_order=payload.sort_order,
        is_active=1,
        created_by=current_user.id
    )
    db.add(new_type)
    db.commit()
    db.refresh(new_type)
    
    log_activity(db, current_user.id, f"Added report type: {payload.name}")
    
    return new_type


@router.put("/admin/types/{type_id}", response_model=DynamicReportTypeOut)
def update_report_type(
    type_id: int,
    payload: DynamicReportTypeUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Update a type's name without changing its department or defaults."""
    report_type = db.query(DynamicReportType).filter(
        DynamicReportType.id == type_id
    ).first()
    if not report_type:
        raise HTTPException(status_code=404, detail="Report type not found")

    report_type.name = payload.name
    db.commit()
    db.refresh(report_type)
    log_activity(db, current_user.id, f"Updated report type: {payload.name}")
    return report_type


# ---------- Admin: Add Subtype ----------
@router.post("/admin/subtypes", response_model=DynamicReportSubtypeOut)
def add_report_subtype(
    payload: DynamicReportSubtypeCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Admin adds a new report subtype."""
    new_subtype = DynamicReportSubtype(
        type_id=payload.type_id,
        name=payload.name,
        has_quantity=payload.has_quantity,
        has_duration=payload.has_duration,
        has_description=payload.has_description,
        sort_order=payload.sort_order,
        is_active=1,
        created_by=current_user.id
    )
    db.add(new_subtype)
    db.commit()
    db.refresh(new_subtype)
    
    log_activity(db, current_user.id, f"Added report subtype: {payload.name}")
    
    return new_subtype


@router.put("/admin/subtypes/{subtype_id}", response_model=DynamicReportSubtypeOut)
def update_report_subtype(
    subtype_id: int,
    payload: DynamicReportSubtypeUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Update subtype labels and employee-facing field flags in place."""
    subtype = db.query(DynamicReportSubtype).filter(
        DynamicReportSubtype.id == subtype_id
    ).first()
    if not subtype:
        raise HTTPException(status_code=404, detail="Report subtype not found")

    subtype.name = payload.name
    subtype.has_quantity = payload.has_quantity
    subtype.has_duration = payload.has_duration
    subtype.has_description = payload.has_description
    db.commit()
    db.refresh(subtype)
    log_activity(db, current_user.id, f"Updated report subtype: {payload.name}")
    return subtype


@router.put("/admin/types/{type_id}/enable")
def enable_report_type(
    type_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Re-enable a soft-disabled type; its subtypes remain independently disabled."""
    report_type = db.query(DynamicReportType).filter(
        DynamicReportType.id == type_id
    ).first()
    if not report_type:
        raise HTTPException(status_code=404, detail="Report type not found")

    report_type.is_active = 1
    db.commit()
    log_activity(db, current_user.id, f"Enabled report type: {report_type.name}")
    return {"message": "Report type enabled successfully"}


@router.put("/admin/subtypes/{subtype_id}/enable")
def enable_report_subtype(
    subtype_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Re-enable a soft-disabled subtype under an active type."""
    subtype = db.query(DynamicReportSubtype).filter(
        DynamicReportSubtype.id == subtype_id
    ).first()
    if not subtype:
        raise HTTPException(status_code=404, detail="Report subtype not found")

    report_type = db.query(DynamicReportType).filter(
        DynamicReportType.id == subtype.type_id
    ).first()
    if not report_type or not report_type.is_active:
        raise HTTPException(
            status_code=409,
            detail="Enable the report type before enabling this subtype",
        )

    subtype.is_active = 1
    db.commit()
    log_activity(db, current_user.id, f"Enabled report subtype: {subtype.name}")
    return {"message": "Report subtype enabled successfully"}


# ---------- Admin: Delete Type ----------
@router.delete("/admin/types/{type_id}")
def delete_report_type(
    type_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Soft-delete a report type so it is no longer used for future reporting."""
    report_type = db.query(DynamicReportType).filter(DynamicReportType.id == type_id).first()
    if not report_type:
        raise HTTPException(status_code=404, detail="Report type not found")

    report_type.is_active = 0
    db.query(DynamicReportSubtype).filter(
        DynamicReportSubtype.type_id == type_id,
        DynamicReportSubtype.is_active == 1
    ).update({DynamicReportSubtype.is_active: 0}, synchronize_session=False)

    db.query(ReportDefaultRow).filter(
        ReportDefaultRow.subtype_id.in_(
            db.query(DynamicReportSubtype.id).filter(DynamicReportSubtype.type_id == type_id)
        )
    ).delete(synchronize_session=False)

    db.commit()
    log_activity(db, current_user.id, f"Deleted report type: {report_type.name}")
    return {"message": "Report type deleted successfully"}


# ---------- Admin: Delete Subtype ----------
@router.delete("/admin/subtypes/{subtype_id}")
def delete_report_subtype(
    subtype_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Soft-delete a report subtype so it is no longer used for future reporting."""
    subtype = db.query(DynamicReportSubtype).filter(DynamicReportSubtype.id == subtype_id).first()
    if not subtype:
        raise HTTPException(status_code=404, detail="Report subtype not found")

    subtype.is_active = 0
    db.query(ReportDefaultRow).filter(ReportDefaultRow.subtype_id == subtype_id).delete(synchronize_session=False)

    db.commit()
    log_activity(db, current_user.id, f"Deleted report subtype: {subtype.name}")
    return {"message": "Report subtype deleted successfully"}


# ---------- Admin: Add Field ----------
@router.post("/admin/fields", response_model=DynamicReportFieldOut)
def add_report_field(
    payload: DynamicReportFieldCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Admin adds a new report field."""
    new_field = DynamicReportField(
        name=payload.name,
        field_type=payload.field_type,
        is_default=1 if payload.is_default else 0,
        show_in_report=1 if payload.show_in_report else 0,
        is_required=1 if payload.is_required else 0,
        sort_order=payload.sort_order,
        is_active=1,
        created_by=current_user.id
    )
    db.add(new_field)
    db.commit()
    db.refresh(new_field)
    
    log_activity(db, current_user.id, f"Added report field: {payload.name}")
    
    return new_field


# ---------- Admin: Set Default Rows ----------
@router.post("/admin/default-rows")
def set_default_rows(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_permission("report_structure.manage"))
):
    """Admin sets default rows for a department."""
    department_id = payload.get("department_id")
    subtype_ids = payload.get("subtype_ids", [])
    
    if not department_id:
        raise HTTPException(status_code=400, detail="department_id required")
    
    # Remove existing default rows for this department
    db.query(ReportDefaultRow).filter(
        ReportDefaultRow.department_id == department_id
    ).delete()
    
    # Add new default rows
    for subtype_id in subtype_ids:
        new_row = ReportDefaultRow(
            department_id=department_id,
            subtype_id=subtype_id,
            is_default=1,
            created_by=current_user.id
        )
        db.add(new_row)
    
    db.commit()
    
    log_activity(db, current_user.id, f"Updated default rows for department {department_id}")
    
    return {"message": "Default rows updated successfully"}


# ---------- Get All Departments ----------
@router.get("/departments", response_model=List[DepartmentOut])
def get_departments(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get all active departments."""
    return db.query(Department).filter(Department.is_active == 1).order_by(Department.name).all()


# ---------- Get Types for Department ----------
@router.get("/types")
def get_types(
    department_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get types for a department."""
    query = db.query(DynamicReportType).filter(DynamicReportType.is_active == 1)
    if department_id:
        query = query.filter(DynamicReportType.department_id == department_id)
    return query.order_by(DynamicReportType.sort_order).all()


# ---------- Get Subtypes for Type ----------
@router.get("/subtypes")
def get_subtypes(
    type_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get subtypes for a type."""
    query = db.query(DynamicReportSubtype).filter(DynamicReportSubtype.is_active == 1)
    if type_id:
        query = query.filter(DynamicReportSubtype.type_id == type_id)
    return query.order_by(DynamicReportSubtype.sort_order).all()


# ---------- Get All Fields ----------
@router.get("/fields", response_model=List[DynamicReportFieldOut])
def get_fields(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get all active report fields."""
    return db.query(DynamicReportField).filter(
        DynamicReportField.is_active == 1
    ).order_by(DynamicReportField.sort_order).all()


# ---------- Get Default Rows for Department ----------
@router.get("/default-rows")
def get_default_rows(
    department_id: int = Query(...),
    db: Session = Depends(get_db), 
    current_user: User = Depends(get_current_user)
):
    """Get default rows for a department."""
    default_rows = db.query(ReportDefaultRow).filter(
        ReportDefaultRow.department_id == department_id,
        ReportDefaultRow.is_default == 1
    ).all()
    return default_rows
