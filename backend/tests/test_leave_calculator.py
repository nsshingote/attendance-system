import os
import json
import uuid
from datetime import date, datetime, time, timedelta
from unittest.mock import patch

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session

from database import Base, engine, SessionLocal
from models import (
    Attendance,
    ActivityLog,
    ChangedLog,
    CompanySettings,
    DailyReportData,
    Holiday,
    LeaveHolidayAllocationHistory,
    LeaveRequest,
    LeaveRequestAllocation,
    User,
    WFHRequest,
    WorkingSunday,
)
from routers.holidays import add_holiday, add_holiday_range, delete_holiday
from routers.company_settings import _read_company_settings_row, _upsert_company_settings_row
from routers.attendance import (
    attendance_calendar,
    get_all_attendance,
    manual_update,
    manual_update_by_user_date,
    mark_working_sunday,
    monthly_summary,
    my_attendance,
    user_attendance,
)
import routers.attendance as attendance_router
import routers.reports as reports_router
from routers.leave import (
    _apply_sandwich_rule_on_request,
    _reconcile_sandwich_allocations_for_user,
    apply_leave,
    cancel_leave,
    cancel_leave_allocation,
    decide_leave,
    override_leave_allocations,
)
from routers.users import (
    create_user as create_employee_endpoint,
    update_user as update_employee_endpoint,
)
from schemas import (
    AttendanceOut,
    AttendanceManualUpdate,
    HolidayCreate,
    HolidayRangeCreate,
    LeaveAllocationOverride,
    LeaveDecision,
    LeaveRequestAllocationIn,
    LeaveRequestCreate,
    UserCreate,
    UserUpdate,
    WorkingSundayCreate,
)
from utils.attendance_status import determine_attendance_status_for_date, holiday_applies_to_user
import routers.dashboard as dashboard_router
from utils.leave_calculator import (
    _get_chargeable_leave_dates,
    accrue_monthly_leave,
    allocate_leave_days,
    get_leave_year_quota,
    get_remaining_leave,
    paid_leave_available_this_month,
)
from services.salary_attendance import derive_salary_attendance_counts
import services.salary_attendance as salary_attendance


@pytest.fixture
def db_session():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)


def create_user(db: Session, *, role: str = "user") -> User:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        name=f"Leave Calculator Tester {suffix}",
        mobile=f"999999{suffix[:4]}",
        email=f"leave_calculator_{suffix}@example.com",
        password_hash="testhash",
        role=role,
        department="Test",
        designation="Tester",
        status="active",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_user_create_requires_date_of_joining():
    payload = {
        "name": "New Employee",
        "mobile": "9999990000",
        "department": "Test",
        "designation": "Tester",
        "password": "test-password",
    }

    with pytest.raises(ValidationError):
        UserCreate.model_validate(payload)
    with pytest.raises(ValidationError):
        UserCreate.model_validate({**payload, "date_of_joining": None})

    valid_user = UserCreate.model_validate(
        {**payload, "date_of_joining": date(2026, 10, 10)}
    )
    assert valid_user.date_of_joining == date(2026, 10, 10)


def test_create_user_stores_supplied_date_of_joining(db_session: Session):
    admin = create_user(db_session, role="superadmin")
    payload = UserCreate(
        name="New October Employee",
        mobile="9999991111",
        department="Test",
        designation="Tester",
        date_of_joining=date(2026, 10, 10),
        password="test-password",
    )

    with patch("routers.users.hash_password", return_value="test-hash"):
        created_user = create_employee_endpoint(
            payload,
            db=db_session,
            current_user=admin,
        )

    assert created_user.date_of_joining == date(2026, 10, 10)
    assert created_user.last_leave_accrual_date is None
    assert created_user.carried_leave == 0


def test_october_created_user_accrues_only_from_creation_month(db_session: Session):
    user = create_user(db_session)
    user.created_at = datetime(2026, 10, 10, 9, 0)
    user.date_of_joining = date(2026, 8, 10)
    db_session.commit()
    assert user.last_leave_accrual_date is None
    assert user.carried_leave == 0

    with patch("utils.leave_calculator.date") as mocked_date:
        mocked_date.today.side_effect = [
            date(2026, 8, 1),
            date(2026, 9, 1),
            date(2026, 10, 1),
            date(2026, 11, 1),
            date(2026, 12, 1),
        ]

        accrue_monthly_leave(db_session, user)
        assert user.last_leave_accrual_date is None
        assert user.carried_leave == 0

        accrue_monthly_leave(db_session, user)
        assert user.last_leave_accrual_date is None
        assert user.carried_leave == 0

        accrue_monthly_leave(db_session, user)
        assert user.last_leave_accrual_date == date(2026, 10, 1)
        assert user.carried_leave + user.paid_leave_available == 1

        accrue_monthly_leave(db_session, user)
        assert user.last_leave_accrual_date == date(2026, 11, 1)
        assert user.carried_leave + user.paid_leave_available == 2

        accrue_monthly_leave(db_session, user)
        assert user.last_leave_accrual_date == date(2026, 12, 1)
        assert user.carried_leave + user.paid_leave_available == 3


@pytest.mark.parametrize(
    ("created_at", "expected_quota"),
    [
        (datetime(2026, 9, 29, 9, 0), 3),
        (datetime(2026, 9, 20, 9, 0), 4),
    ],
)
def test_2026_leave_quota_skips_creation_month_after_twentieth(
    db_session: Session,
    created_at: datetime,
    expected_quota: int,
):
    user = create_user(db_session)
    user.created_at = created_at
    db_session.commit()

    assert get_leave_year_quota(2026, user) == expected_quota


def test_future_joiner_has_no_paid_slot_before_eligible_month(db_session: Session):
    user = create_user(db_session)
    user.created_at = datetime(2026, 10, 10, 9, 0)
    user.date_of_joining = date(2026, 8, 10)
    db_session.commit()

    assert paid_leave_available_this_month(db_session, user, date(2026, 8, 1)) is False
    assert paid_leave_available_this_month(db_session, user, date(2026, 9, 1)) is False
    assert user.last_leave_accrual_date is None
    assert user.carried_leave == 0

    with patch("utils.leave_calculator.date") as mocked_date:
        mocked_date.today.return_value = date(2026, 10, 1)
        assert paid_leave_available_this_month(
            db_session, user, date(2026, 10, 1)
        ) is True

    assert user.last_leave_accrual_date == date(2026, 10, 1)
    assert user.carried_leave == 0


@pytest.mark.parametrize(
    ("carried_leave", "paid_available", "expected_total"),
    [
        (5, True, 6),
        (5, False, 5),
        (0, True, 1),
        (0, False, 0),
    ],
)
def test_remaining_leave_is_carried_balance_plus_current_paid_slot(
    db_session: Session,
    carried_leave: int,
    paid_available: bool,
    expected_total: int,
):
    user = create_user(db_session)
    user.carried_leave = carried_leave
    db_session.commit()

    with (
        patch("utils.leave_calculator.accrue_monthly_leave") as accrue,
        patch(
            "utils.leave_calculator.paid_leave_available_this_month",
            return_value=paid_available,
        ),
    ):
        assert get_remaining_leave(db_session, user) == expected_total

    accrue.assert_called_once_with(db_session, user)


def test_joining_date_change_is_rejected_after_accrual_started(
    db_session: Session,
):
    admin = create_user(db_session, role="superadmin")
    user = create_user(db_session)
    user.date_of_joining = date(2026, 8, 10)
    user.last_leave_accrual_date = date(2026, 9, 1)
    user.paid_leave_available = 0
    user.carried_leave = 1
    db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        update_employee_endpoint(
            user.id,
            UserUpdate(date_of_joining=date(2026, 10, 10)),
            db=db_session,
            current_user=admin,
        )

    assert exc_info.value.status_code == 409
    db_session.refresh(user)
    assert user.date_of_joining == date(2026, 8, 10)
    assert user.last_leave_accrual_date == date(2026, 9, 1)
    assert user.paid_leave_available == 0
    assert user.carried_leave == 1


def test_joining_date_change_is_allowed_before_accrual_starts(
    db_session: Session,
):
    admin = create_user(db_session, role="superadmin")
    user = create_user(db_session)
    user.date_of_joining = date(2026, 8, 10)
    db_session.commit()

    updated_user = update_employee_endpoint(
        user.id,
        UserUpdate(date_of_joining=date(2026, 10, 10)),
        db=db_session,
        current_user=admin,
    )

    assert updated_user.date_of_joining == date(2026, 10, 10)
    assert updated_user.last_leave_accrual_date is None


def test_attendance_calendar_marks_prejoining_dates_not_started(
    db_session: Session,
):
    user = create_user(db_session)
    user.date_of_joining = date(2026, 9, 26)
    db_session.commit()

    calendar = attendance_calendar(
        year=2026,
        month=9,
        user_id=None,
        employee_ids=None,
        department_id=None,
        db=db_session,
        current_user=user,
    )
    days_by_date = {day["date"]: day for day in calendar}

    assert days_by_date["2026-09-25"]["status"] == "Not Started"
    assert days_by_date["2026-09-25"]["working_day_label"] is None
    assert days_by_date["2026-09-26"]["status"] == "Absent"


def test_attendance_calendar_resolves_weekly_off_case_insensitively_and_respects_overrides(
    db_session: Session,
):
    create_company_settings(db_session, weekly_off_day="sUnDaY")
    regular_user = create_user(db_session)
    assigned_user = create_user(db_session)
    target_sunday = date(2026, 10, 11)
    holiday_sunday = date(2026, 10, 18)
    db_session.add(
        WorkingSunday(user_id=assigned_user.id, work_date=target_sunday)
    )
    create_holiday(db_session, regular_user.id, holiday_sunday)
    db_session.commit()

    def calendar_for(user: User) -> dict[str, dict]:
        days = attendance_calendar(
            year=2026,
            month=10,
            user_id=user.id,
            employee_ids=None,
            department_id=None,
            db=db_session,
            current_user=user,
        )
        return {day["date"]: day for day in days}

    regular_days = calendar_for(regular_user)
    assigned_days = calendar_for(assigned_user)

    assert regular_days[target_sunday.isoformat()]["day_type"] == "weekly_off"
    assert regular_days[target_sunday.isoformat()]["status"] == "Weekly Off"
    assert regular_days[holiday_sunday.isoformat()]["day_type"] == "holiday"
    assert regular_days[holiday_sunday.isoformat()]["status"] == "Holiday"
    assert assigned_days[target_sunday.isoformat()]["day_type"] == "working_day"
    assert assigned_days[target_sunday.isoformat()]["status"] != "Weekly Off"
    assert db_session.query(Attendance).filter(
        Attendance.user_id == regular_user.id,
        Attendance.attendance_date == target_sunday,
    ).count() == 0


def test_attendance_history_includes_display_only_weekly_off_rows_without_changing_counts(
    db_session: Session,
    monkeypatch,
):
    create_company_settings(db_session, weekly_off_day="sunday")
    user = create_user(db_session)
    admin = create_user(db_session, role="admin")
    target_sunday = date(2026, 10, 11)
    future_sunday = date(2026, 10, 25)
    assigned_sunday = date(2026, 10, 4)
    holiday_sunday = date(2026, 10, 18)
    db_session.add(WorkingSunday(user_id=user.id, work_date=assigned_sunday))
    create_holiday(db_session, admin.id, holiday_sunday)
    db_session.commit()
    monkeypatch.setattr(
        attendance_router, "india_today", lambda: date(2026, 10, 12)
    )
    monkeypatch.setattr(
        attendance_router, "require_team_permission", lambda *_args: []
    )

    summary_before = monthly_summary(
        user_id=user.id,
        year=2026,
        month=10,
        from_date=None,
        to_date=None,
        db=db_session,
        current_user=user,
    )
    employee_rows = my_attendance(
        month=10,
        year=2026,
        date_value=None,
        db=db_session,
        current_user=user,
    )
    selected_user_rows = user_attendance(
        user_id=user.id,
        month=10,
        year=2026,
        date_value=None,
        db=db_session,
        current_user=user,
    )
    admin_rows = get_all_attendance(
        year=2026,
        month=10,
        date_value=None,
        from_date=None,
        to_date=None,
        employee_ids=[user.id],
        department_id=None,
        db=db_session,
        current_user=admin,
    )
    summary_after = monthly_summary(
        user_id=user.id,
        year=2026,
        month=10,
        from_date=None,
        to_date=None,
        db=db_session,
        current_user=user,
    )

    for rows in (employee_rows, selected_user_rows, admin_rows):
        weekly_off_rows = [
            row for row in rows
            if row["attendance_date"] in {
                target_sunday.isoformat(),
                future_sunday.isoformat(),
            }
        ]
        assert {row["attendance_date"] for row in weekly_off_rows} == {
            target_sunday.isoformat(),
            future_sunday.isoformat(),
        }
        assert all(row["status"] == "Weekly Off" for row in weekly_off_rows)
        assert all(row["is_display_only"] is True for row in weekly_off_rows)
        assert all(row["id"] < 0 for row in weekly_off_rows)
        assert AttendanceOut.model_validate(weekly_off_rows[0]).is_display_only
        assert not any(
            row["is_display_only"]
            and row["attendance_date"] in {
                assigned_sunday.isoformat(),
                holiday_sunday.isoformat(),
            }
            for row in rows
        )

    assert summary_after["Absent"] == summary_before["Absent"]
    assert db_session.query(Attendance).filter(
        Attendance.user_id == user.id,
        Attendance.attendance_date == target_sunday,
    ).count() == 0


def create_holiday(
    db: Session,
    created_by: int,
    target_date: date,
    *,
    applies_to: str = "all_users",
    target_user_ids: list[int] | None = None,
) -> Holiday:
    holiday = Holiday(
        holiday_date=target_date,
        holiday_name="Test Holiday",
        applies_to=applies_to,
        target_user_ids_json=(
            json.dumps(target_user_ids) if target_user_ids is not None else None
        ),
        created_by=created_by,
    )
    db.add(holiday)
    db.commit()
    return holiday


def create_company_settings(
    db: Session,
    *,
    weekly_off_day: str = "Sunday",
    sandwich_method_enabled: bool = False,
) -> CompanySettings:
    settings = CompanySettings(
        office_start_time=time(9, 30),
        office_end_time=time(18, 30),
        late_grace_minutes=15,
        weekly_off_day=weekly_off_day,
        sandwich_method_enabled=sandwich_method_enabled,
    )
    db.add(settings)
    db.commit()
    return settings


def create_leave_request(
    db: Session,
    user: User,
    from_date: date,
    to_date: date,
    allocations: list[tuple[date, str]],
    *,
    status: str = "Approved",
) -> LeaveRequest:
    leave_request = LeaveRequest(
        user_id=user.id,
        from_date=from_date,
        to_date=to_date,
        total_days=len(allocations),
        reason="Test leave",
        status=status,
        leave_category=(
            allocations[0][1] if allocations and len({c for _, c in allocations}) == 1 else "Unpaid"
        ),
    )
    leave_request.allocations = [
        LeaveRequestAllocation(allocation_date=allocation_date, leave_category=category)
        for allocation_date, category in allocations
    ]
    db.add(leave_request)
    db.commit()
    db.refresh(leave_request)
    return leave_request


def chargeable_dates(
    db: Session,
    user: User,
    from_date: date,
    to_date: date,
    *,
    weekly_off_day: str,
    sandwich_method_enabled: bool,
) -> list[date]:
    """Exercise the intended calculator contract for weekly-off policy."""
    return _get_chargeable_leave_dates(
        db,
        user.id,
        from_date,
        to_date,
        weekly_off_day=weekly_off_day,
        sandwich_method_enabled=sandwich_method_enabled,
    )


def dates_between(from_date: date, to_date: date) -> list[date]:
    dates = []
    current_date = from_date
    while current_date <= to_date:
        dates.append(current_date)
        current_date += timedelta(days=1)
    return dates


def test_sunday_is_excluded_when_sandwich_method_is_off(db_session: Session):
    user = create_user(db_session)

    result = chargeable_dates(
        db_session,
        user,
        date(2026, 9, 20),
        date(2026, 9, 22),
        weekly_off_day="Sunday",
        sandwich_method_enabled=False,
    )

    assert result == [date(2026, 9, 21), date(2026, 9, 22)]


def test_sandwich_method_setting_persists_and_defaults_off(db_session: Session):
    defaults = _read_company_settings_row(db_session)
    assert defaults["sandwich_method_enabled"] is False

    updated = _upsert_company_settings_row(
        db_session,
        {
            "weekly_off_day": "Monday",
            "sandwich_method_enabled": True,
        },
    )

    assert updated["weekly_off_day"] == "Monday"
    assert updated["sandwich_method_enabled"] is True


def test_sandwich_setting_change_preserves_existing_approved_allocations(
    db_session: Session,
):
    settings = create_company_settings(db_session, sandwich_method_enabled=True)
    user = create_user(db_session)
    dates = [date(2026, 10, 10), date(2026, 10, 11), date(2026, 10, 12)]
    request = create_leave_request(
        db_session,
        user,
        dates[0],
        dates[-1],
        [(dates[0], "Unpaid"), (dates[1], "Unpaid"), (dates[2], "Unpaid")],
    )
    request.allocations[1].is_sandwich = True
    db_session.commit()

    _upsert_company_settings_row(
        db_session,
        {"weekly_off_day": "Sunday", "sandwich_method_enabled": False},
    )
    db_session.refresh(request)
    db_session.refresh(settings)

    assert settings.sandwich_method_enabled is False
    assert [row.allocation_date for row in request.allocations] == dates
    assert request.total_days == len(request.allocations) == 3


def test_sandwich_on_excludes_boundary_sunday(db_session: Session):
    user = create_user(db_session)

    result = chargeable_dates(
        db_session,
        user,
        date(2026, 9, 20),
        date(2026, 9, 22),
        weekly_off_day="Sunday",
        sandwich_method_enabled=True,
    )

    assert result == [date(2026, 9, 21), date(2026, 9, 22)]


def test_sandwich_on_includes_sunday_between_leave_dates(db_session: Session):
    user = create_user(db_session)

    result = chargeable_dates(
        db_session,
        user,
        date(2026, 9, 21),
        date(2026, 9, 28),
        weekly_off_day="Sunday",
        sandwich_method_enabled=True,
    )

    assert result == dates_between(date(2026, 9, 21), date(2026, 9, 28))


def test_configured_monday_off_is_excluded_when_sandwich_is_off(db_session: Session):
    user = create_user(db_session)

    result = chargeable_dates(
        db_session,
        user,
        date(2026, 9, 20),
        date(2026, 9, 22),
        weekly_off_day="Monday",
        sandwich_method_enabled=False,
    )

    assert result == [date(2026, 9, 20), date(2026, 9, 22)]


def test_configured_monday_off_can_be_sandwiched(db_session: Session):
    user = create_user(db_session)

    result = chargeable_dates(
        db_session,
        user,
        date(2026, 9, 20),
        date(2026, 9, 22),
        weekly_off_day="Monday",
        sandwich_method_enabled=True,
    )

    assert result == dates_between(date(2026, 9, 20), date(2026, 9, 22))


def test_applicable_weekday_holiday_is_excluded(db_session: Session):
    user = create_user(db_session)
    holiday_date = date(2026, 9, 22)
    create_holiday(db_session, user.id, holiday_date)

    result = _get_chargeable_leave_dates(
        db_session, user.id, date(2026, 9, 21), date(2026, 9, 23)
    )

    assert result == [date(2026, 9, 21), date(2026, 9, 23)]


@pytest.mark.parametrize("sandwich_method_enabled", [False, True])
def test_holiday_on_weekly_off_is_excluded_in_either_mode(
    db_session: Session,
    sandwich_method_enabled: bool,
):
    user = create_user(db_session)
    holiday_date = date(2026, 9, 27)
    create_holiday(db_session, user.id, holiday_date)

    result = chargeable_dates(
        db_session,
        user,
        date(2026, 9, 26),
        date(2026, 9, 28),
        weekly_off_day="Sunday",
        sandwich_method_enabled=sandwich_method_enabled,
    )

    assert result == [date(2026, 9, 26), date(2026, 9, 28)]


def test_sandwich_on_includes_weekly_off_between_leave_dates(db_session: Session):
    user = create_user(db_session)

    result = chargeable_dates(
        db_session,
        user,
        date(2026, 9, 26),
        date(2026, 9, 28),
        weekly_off_day="Sunday",
        sandwich_method_enabled=True,
    )

    assert result == dates_between(date(2026, 9, 26), date(2026, 9, 28))


def test_sandwich_off_excludes_weekly_off_between_leave_dates(db_session: Session):
    user = create_user(db_session)

    result = chargeable_dates(
        db_session,
        user,
        date(2026, 9, 26),
        date(2026, 9, 28),
        weekly_off_day="Sunday",
        sandwich_method_enabled=False,
    )

    assert result == [date(2026, 9, 26), date(2026, 9, 28)]


def test_sandwich_on_does_not_reinclude_holiday_between_leave_dates(
    db_session: Session,
):
    user = create_user(db_session)
    holiday_date = date(2026, 9, 22)
    create_holiday(db_session, user.id, holiday_date)

    result = chargeable_dates(
        db_session,
        user,
        date(2026, 9, 21),
        date(2026, 9, 24),
        weekly_off_day="Sunday",
        sandwich_method_enabled=True,
    )

    assert result == [
        date(2026, 9, 21),
        date(2026, 9, 23),
        date(2026, 9, 24),
    ]


def test_each_configured_weekly_off_occurrence_is_sandwiched_independently(
    db_session: Session,
):
    """One weekly_off_day represents recurring weekdays, not adjacent off-days."""
    user = create_user(db_session)

    result = chargeable_dates(
        db_session,
        user,
        date(2026, 9, 21),
        date(2026, 10, 5),
        weekly_off_day="Sunday",
        sandwich_method_enabled=True,
    )

    assert result == dates_between(date(2026, 9, 21), date(2026, 10, 5))


def test_mixed_allocation_assigns_one_category_to_every_chargeable_date(
    db_session: Session,
):
    user = create_user(db_session)
    chargeable = [
        date(2026, 10, 12),
        date(2026, 10, 13),
        date(2026, 10, 14),
    ]

    with (
        patch(
            "utils.leave_calculator._get_chargeable_leave_dates",
            return_value=chargeable,
        ),
        patch("utils.leave_calculator.get_carried_leave_balance", return_value=1),
        patch(
            "utils.leave_calculator.has_other_approved_or_pending_paid_leave_this_month",
            return_value=False,
        ),
    ):
        allocations = allocate_leave_days(
            db_session,
            user,
            chargeable[0],
            chargeable[-1],
            submission_date=date(2026, 10, 1),
        )

    assert [allocation_date for allocation_date, _ in allocations] == chargeable
    assert [category for _, category in allocations] == ["Paid", "Carried", "Unpaid"]
    assert all(category in {"Paid", "Carried", "Unpaid"} for _, category in allocations)


def test_allocation_does_not_drop_dates_when_paid_and_carried_balances_are_exhausted(
    db_session: Session,
):
    user = create_user(db_session)
    chargeable = [
        date(2026, 10, 12),
        date(2026, 10, 13),
        date(2026, 10, 14),
    ]

    with (
        patch(
            "utils.leave_calculator._get_chargeable_leave_dates",
            return_value=chargeable,
        ),
        patch("utils.leave_calculator.get_carried_leave_balance", return_value=0),
        patch(
            "utils.leave_calculator.has_other_approved_or_pending_paid_leave_this_month",
            return_value=True,
        ),
    ):
        allocations = allocate_leave_days(
            db_session,
            user,
            chargeable[0],
            chargeable[-1],
            submission_date=date(2026, 10, 1),
        )

    assert [allocation_date for allocation_date, _ in allocations] == chargeable
    assert [category for _, category in allocations] == ["Unpaid", "Unpaid", "Unpaid"]


def test_holiday_audience_excludes_only_users_it_applies_to(db_session: Session):
    user = create_user(db_session)
    other_user = create_user(db_session)
    holiday_date = date(2026, 9, 22)
    holiday = create_holiday(
        db_session,
        user.id,
        holiday_date,
        applies_to="specific_users",
        target_user_ids=[user.id],
    )

    assert holiday_applies_to_user(db_session, holiday, user.id) is True
    assert holiday_applies_to_user(db_session, holiday, other_user.id) is False
    assert _get_chargeable_leave_dates(
        db_session, user.id, holiday_date, holiday_date
    ) == []
    assert _get_chargeable_leave_dates(
        db_session, other_user.id, holiday_date, holiday_date
    ) == [holiday_date]


def test_approval_rebuilds_allocations_and_total_days_from_final_chargeable_dates(
    db_session: Session,
):
    create_company_settings(db_session)
    approver = create_user(db_session, role="superadmin")
    user = create_user(db_session)
    user.last_leave_accrual_date = date(2026, 9, 1)
    user.paid_leave_available = 1
    pending = create_leave_request(
        db_session,
        user,
        date(2026, 10, 10),
        date(2026, 10, 12),
        [
            (date(2026, 10, 10), "Paid"),
            (date(2026, 10, 11), "Unpaid"),
            (date(2026, 10, 12), "Unpaid"),
        ],
        status="Pending",
    )

    with patch("routers.leave.refresh_leave_accrual"):
        approved = decide_leave(
            pending.id,
            LeaveDecision(status="Approved"),
            db=db_session,
            current_user=approver,
        )

    assert approved.status == "Approved"
    assert [row.allocation_date for row in approved.allocations] == [
        date(2026, 10, 10),
        date(2026, 10, 12),
    ]
    assert approved.total_days == len(approved.allocations) == 2


def test_auto_approval_uses_final_allocations_for_total_and_attendance(
    db_session: Session,
):
    create_company_settings(db_session)
    approver = create_user(db_session, role="superadmin")
    employee = create_user(db_session)
    employee.last_leave_accrual_date = date(2026, 9, 1)
    employee.paid_leave_available = 1
    db_session.commit()

    with (
        patch("routers.leave.has_permission", return_value=True),
        patch("routers.leave.create_notification"),
    ):
        leave_request = apply_leave(
            LeaveRequestCreate(
                user_id=employee.id,
                from_date=date(2026, 10, 10),
                to_date=date(2026, 10, 12),
                reason="Auto-approval test",
            ),
            db=db_session,
            current_user=approver,
        )

    assert leave_request.status == "Approved"
    assert [row.allocation_date for row in leave_request.allocations] == [
        date(2026, 10, 10),
        date(2026, 10, 12),
    ]
    assert leave_request.total_days == len(leave_request.allocations) == 2
    assert db_session.query(Attendance).filter(
        Attendance.user_id == employee.id,
        Attendance.attendance_date == date(2026, 10, 11),
    ).first() is None
    assert db_session.query(Attendance).filter(
        Attendance.user_id == employee.id,
        Attendance.attendance_date.in_([date(2026, 10, 10), date(2026, 10, 12)]),
        Attendance.status == "On Leave",
    ).count() == 2


def test_sandwich_helper_adds_only_a_configured_weekly_off_between_adjacent_requests(
    db_session: Session,
):
    create_company_settings(db_session, sandwich_method_enabled=True)
    user = create_user(db_session)
    create_leave_request(
        db_session,
        user,
        date(2026, 10, 10),
        date(2026, 10, 10),
        [(date(2026, 10, 10), "Unpaid")],
    )
    current_request = create_leave_request(
        db_session,
        user,
        date(2026, 10, 12),
        date(2026, 10, 12),
        [(date(2026, 10, 12), "Unpaid")],
        status="Pending",
    )

    with patch("routers.leave.get_carried_leave_balance", return_value=0):
        _apply_sandwich_rule_on_request(db_session, current_request, user)

    assert [row.allocation_date for row in current_request.allocations] == [
        date(2026, 10, 11),
        date(2026, 10, 12),
    ]
    assert current_request.total_days == len(current_request.allocations) == 2


def test_holiday_added_after_approval_preserves_other_mixed_categories_and_attendance(
    db_session: Session,
):
    user = create_user(db_session)
    dates = dates_between(date(2026, 10, 12), date(2026, 10, 16))
    categories = ["Paid", "Paid", "Unpaid", "Unpaid", "Unpaid"]
    leave_request = create_leave_request(
        db_session,
        user,
        dates[0],
        dates[-1],
        list(zip(dates, categories)),
    )
    holiday_date = dates[2]
    attendance = Attendance(
        user_id=user.id,
        attendance_date=holiday_date,
        status="On Leave",
        check_in=datetime(2026, 10, 14, 9, 30),
        check_out=datetime(2026, 10, 14, 18, 30),
    )
    db_session.add(attendance)
    db_session.commit()

    add_holiday(
        HolidayCreate(holiday_date=holiday_date, holiday_name="New Holiday"),
        db=db_session,
        current_user=user,
    )

    saved = db_session.query(LeaveRequest).filter_by(id=leave_request.id).one()
    actual = {
        row.allocation_date: row.leave_category for row in saved.allocations
    }
    assert actual == dict(zip(dates[:2] + dates[3:], categories[:2] + categories[3:]))
    assert saved.total_days == len(saved.allocations) == 4
    assert attendance.status == "Holiday"
    assert attendance.check_in == datetime(2026, 10, 14, 9, 30)
    assert attendance.check_out == datetime(2026, 10, 14, 18, 30)


def test_adding_holiday_removes_affected_sandwich_allocation(db_session: Session):
    create_company_settings(db_session, sandwich_method_enabled=True)
    user = create_user(db_session)
    saturday, sunday, monday = (
        date(2026, 10, 3),
        date(2026, 10, 4),
        date(2026, 10, 5),
    )
    request = create_leave_request(
        db_session,
        user,
        saturday,
        monday,
        [
            (saturday, "Unpaid"),
            (sunday, "Unpaid"),
            (monday, "Unpaid"),
        ],
    )
    sunday_allocation = next(
        row for row in request.allocations if row.allocation_date == sunday
    )
    sunday_allocation.is_sandwich = True
    db_session.commit()

    add_holiday(
        HolidayCreate(holiday_date=saturday, holiday_name="Saturday Holiday"),
        db=db_session,
        current_user=user,
    )

    db_session.refresh(request)
    assert [(row.allocation_date, row.is_sandwich) for row in request.allocations] == [
        (monday, False)
    ]
    assert request.total_days == len(request.allocations) == 1


def test_holiday_added_restores_carried_leave_once(db_session: Session):
    user = create_user(db_session)
    user.carried_leave = 0
    target_date = date(2026, 10, 13)
    leave_request = create_leave_request(
        db_session,
        user,
        target_date,
        target_date,
        [(target_date, "Carried")],
    )
    db_session.refresh(user)
    user.carried_leave = 3
    db_session.commit()

    payload = HolidayCreate(holiday_date=target_date, holiday_name="Carry Holiday")
    add_holiday(payload, db=db_session, current_user=user)
    assert user.carried_leave == 4
    add_holiday(payload, db=db_session, current_user=user)
    assert user.carried_leave == 4


def test_adding_holiday_range_creates_each_inclusive_date(db_session: Session):
    admin = create_user(db_session, role="superadmin")
    from_date = date(2026, 12, 24)
    to_date = date(2026, 12, 26)

    holidays = add_holiday_range(
        HolidayRangeCreate(
            from_date=from_date,
            to_date=to_date,
            holiday_name="Winter Break",
        ),
        db=db_session,
        current_user=admin,
    )

    assert [holiday["holiday_date"] for holiday in holidays] == [
        date(2026, 12, 24),
        date(2026, 12, 25),
        date(2026, 12, 26),
    ]
    assert all(holiday["holiday_name"] == "Winter Break" for holiday in holidays)
    assert db_session.query(Holiday).count() == 3


def test_adding_holiday_range_rejects_end_before_start(db_session: Session):
    admin = create_user(db_session, role="superadmin")

    with pytest.raises(HTTPException, match="End date must be on or after start date"):
        add_holiday_range(
            HolidayRangeCreate(
                from_date=date(2026, 12, 26),
                to_date=date(2026, 12, 24),
                holiday_name="Invalid Range",
            ),
            db=db_session,
            current_user=admin,
        )

    assert db_session.query(Holiday).count() == 0


@pytest.mark.parametrize("category", ["Paid", "Carried", "Unpaid"])
def test_deleted_holiday_restores_the_original_allocation_category(
    db_session: Session,
    category: str,
):
    user = create_user(db_session)
    target_date = date(2026, 10, 13)
    user.carried_leave = 1
    request = create_leave_request(
        db_session,
        user,
        target_date,
        target_date,
        [(target_date, category)],
    )
    holiday = add_holiday(
        HolidayCreate(holiday_date=target_date, holiday_name="Category Holiday"),
        db=db_session,
        current_user=user,
    )

    history = db_session.query(LeaveHolidayAllocationHistory).filter_by(
        leave_request_id=request.id,
        allocation_date=target_date,
    ).one()
    assert history.leave_category == category
    assert history.is_restored is False

    delete_holiday(holiday["id"], db=db_session, current_user=user)

    db_session.refresh(request)
    db_session.refresh(user)
    db_session.refresh(history)
    assert [(row.allocation_date, row.leave_category) for row in request.allocations] == [
        (target_date, category)
    ]
    assert history.is_restored is True
    assert request.total_days == len(request.allocations) == 1
    assert user.carried_leave == (1 if category == "Carried" else 1)


def test_deleted_holiday_fallback_uses_request_start_for_paid_eligibility(
    db_session: Session,
):
    user = create_user(db_session)
    user.carried_leave = 0
    from_date = date(2026, 10, 12)
    holiday_date = date(2026, 10, 15)
    to_date = date(2026, 10, 16)
    holiday = create_holiday(db_session, user.id, holiday_date)
    request = create_leave_request(
        db_session,
        user,
        from_date,
        to_date,
        [
            (date(2026, 10, 12), "Unpaid"),
            (date(2026, 10, 13), "Unpaid"),
            (date(2026, 10, 14), "Unpaid"),
            (to_date, "Unpaid"),
        ],
    )
    submission_date = date(2026, 10, 10)
    request.created_at = datetime.combine(submission_date, time(9, 0))
    db_session.commit()

    delete_holiday(holiday.id, db=db_session, current_user=user)

    db_session.refresh(request)
    expected_category = dict(
        allocate_leave_days(
            db_session,
            user,
            from_date,
            to_date,
            submission_date=submission_date,
            exclude_leave_id=request.id,
        )
    )[holiday_date]
    restored_category = next(
        row.leave_category
        for row in request.allocations
        if row.allocation_date == holiday_date
    )
    assert expected_category == "Unpaid"
    assert restored_category == expected_category
    assert restored_category != "Paid"
    assert request.total_days == len(request.allocations) == 5


def test_deleting_sandwiched_weekly_off_holiday_restores_same_request_allocation(
    db_session: Session,
):
    create_company_settings(db_session, sandwich_method_enabled=True)
    user = create_user(db_session)
    saturday, sunday, monday = (
        date(2026, 10, 10),
        date(2026, 10, 11),
        date(2026, 10, 12),
    )
    request = create_leave_request(
        db_session,
        user,
        saturday,
        monday,
        [(saturday, "Unpaid"), (sunday, "Unpaid"), (monday, "Unpaid")],
    )
    request.allocations[1].is_sandwich = True
    db_session.commit()
    # Run normal holiday application so category history is present.
    holiday = add_holiday(
        HolidayCreate(holiday_date=sunday, holiday_name="Weekly Off Holiday"),
        db=db_session,
        current_user=user,
    )
    db_session.refresh(request)
    assert [row.allocation_date for row in request.allocations] == [saturday, monday]

    delete_holiday(holiday["id"], db=db_session, current_user=user)

    db_session.refresh(request)
    assert [row.allocation_date for row in request.allocations] == [
        saturday,
        sunday,
        monday,
    ]
    assert request.allocations[1].leave_category == "Unpaid"
    assert request.allocations[1].is_sandwich is True
    assert request.total_days == len(request.allocations) == 3


def test_pending_holiday_allocation_is_not_a_sandwich_boundary(db_session: Session):
    create_company_settings(db_session, sandwich_method_enabled=True)
    user = create_user(db_session)
    saturday = date(2026, 10, 10)
    sunday = date(2026, 10, 11)
    monday = date(2026, 10, 12)
    create_holiday(db_session, user.id, saturday)
    create_leave_request(
        db_session,
        user,
        saturday,
        saturday,
        [(saturday, "Unpaid")],
        status="Pending",
    )
    monday_request = create_leave_request(
        db_session,
        user,
        monday,
        monday,
        [(monday, "Unpaid")],
        status="Pending",
    )

    _apply_sandwich_rule_on_request(db_session, monday_request, user)

    assert all(row.allocation_date != sunday for row in monday_request.allocations)
    assert monday_request.total_days == len(monday_request.allocations) == 1


def test_cancelled_leave_side_removes_only_its_stale_sandwich_allocation(
    db_session: Session,
):
    create_company_settings(db_session, sandwich_method_enabled=True)
    user = create_user(db_session)
    saturday, sunday, monday = (
        date(2026, 10, 10),
        date(2026, 10, 11),
        date(2026, 10, 12),
    )
    saturday_request = create_leave_request(
        db_session, user, saturday, saturday, [(saturday, "Unpaid")]
    )
    monday_request = create_leave_request(
        db_session, user, monday, monday, [(monday, "Unpaid")]
    )
    _apply_sandwich_rule_on_request(db_session, monday_request, user)
    assert any(row.allocation_date == sunday for row in monday_request.allocations)

    with (
        patch("routers.leave.has_permission", return_value=True),
        patch("routers.leave.require_team_member_access"),
        patch("routers.leave.refresh_leave_accrual"),
        patch("routers.leave.create_notification"),
        patch("routers.leave.log_activity"),
    ):
        cancel_leave(
            saturday_request.id,
            db=db_session,
            current_user=user,
        )

    db_session.refresh(monday_request)
    assert all(row.allocation_date != sunday for row in monday_request.allocations)
    assert monday_request.total_days == len(monday_request.allocations) == 1


def test_cancel_leave_allocation_restores_only_the_selected_date(db_session: Session):
    user = create_user(db_session)
    cancelled_date = date(2026, 10, 28)
    retained_date = date(2026, 10, 27)
    user.carried_leave = 0
    request = create_leave_request(
        db_session,
        user,
        retained_date,
        cancelled_date,
        [(retained_date, "Unpaid"), (cancelled_date, "Carried")],
    )
    attendance_rows = [
        Attendance(
            user_id=user.id,
            attendance_date=target_date,
            status="On Leave",
            reason="Leave",
        )
        for target_date in (retained_date, cancelled_date)
    ]
    db_session.add_all(attendance_rows)
    db_session.commit()

    with (
        patch("routers.leave.has_permission", return_value=True),
        patch("routers.leave.require_team_member_access"),
        patch("routers.leave.refresh_leave_accrual"),
        patch("routers.leave.log_activity"),
    ):
        result = cancel_leave_allocation(
            request.id,
            cancelled_date,
            db=db_session,
            current_user=user,
        )

    db_session.refresh(user)
    db_session.refresh(request)
    db_session.refresh(attendance_rows[0])
    db_session.refresh(attendance_rows[1])
    allocations = {row.allocation_date: row for row in request.allocations}

    assert result.status == "Approved"
    assert request.total_days == 1
    assert allocations[retained_date].is_cancelled is False
    assert allocations[cancelled_date].is_cancelled is True
    assert user.carried_leave == 1
    assert attendance_rows[0].status == "On Leave"
    assert attendance_rows[1].status == "Absent"


@pytest.mark.parametrize(
    ("sandwich_method_enabled", "weekly_off_day", "retain_sandwich"),
    [
        (False, "Sunday", False),
        (True, "Monday", False),
        (True, "Sunday", True),
    ],
)
def test_reconcile_sandwich_allocation_uses_current_company_settings(
    db_session: Session,
    sandwich_method_enabled: bool,
    weekly_off_day: str,
    retain_sandwich: bool,
):
    settings = create_company_settings(
        db_session,
        weekly_off_day="Sunday",
        sandwich_method_enabled=True,
    )
    user = create_user(db_session)
    saturday, sunday, monday = (
        date(2026, 10, 10),
        date(2026, 10, 11),
        date(2026, 10, 12),
    )
    create_leave_request(
        db_session,
        user,
        saturday,
        saturday,
        [(saturday, "Unpaid")],
    )
    monday_request = create_leave_request(
        db_session,
        user,
        monday,
        monday,
        [(monday, "Unpaid")],
    )
    _apply_sandwich_rule_on_request(db_session, monday_request, user)
    assert any(
        row.allocation_date == sunday and row.is_sandwich
        for row in monday_request.allocations
    )

    settings.sandwich_method_enabled = sandwich_method_enabled
    settings.weekly_off_day = weekly_off_day
    db_session.commit()
    _reconcile_sandwich_allocations_for_user(db_session, user.id)

    db_session.refresh(monday_request)
    sandwich_rows = [
        row for row in monday_request.allocations if row.allocation_date == sunday
    ]
    assert bool(sandwich_rows) is retain_sandwich
    if retain_sandwich:
        assert sandwich_rows[0].is_sandwich is True
    assert monday_request.total_days == len(monday_request.allocations)


def test_manual_override_accepts_saved_sandwich_allocation(db_session: Session):
    create_company_settings(db_session, sandwich_method_enabled=True)
    admin = create_user(db_session, role="superadmin")
    user = create_user(db_session)
    saturday, sunday, monday = (
        date(2026, 10, 10),
        date(2026, 10, 11),
        date(2026, 10, 12),
    )
    create_leave_request(
        db_session,
        user,
        saturday,
        saturday,
        [(saturday, "Unpaid")],
    )
    request = create_leave_request(
        db_session,
        user,
        monday,
        monday,
        [(monday, "Unpaid")],
    )
    _apply_sandwich_rule_on_request(db_session, request, user)
    db_session.commit()
    payload = LeaveAllocationOverride(
        allocations=[
            LeaveRequestAllocationIn(allocation_date=sunday, leave_category="Unpaid"),
            LeaveRequestAllocationIn(allocation_date=monday, leave_category="Unpaid"),
        ]
    )

    with patch("routers.leave.refresh_leave_accrual"):
        updated = override_leave_allocations(
            request.id,
            payload,
            db=db_session,
            current_user=admin,
        )

    assert updated.total_days == len(updated.allocations) == 2
    assert next(row for row in updated.allocations if row.allocation_date == sunday).is_sandwich


def test_removed_allocation_does_not_leave_attendance_as_on_leave(db_session: Session):
    user = create_user(db_session)
    target_date = date(2026, 10, 13)
    request = create_leave_request(
        db_session,
        user,
        target_date,
        target_date,
        [(target_date, "Unpaid")],
    )
    attendance = Attendance(
        user_id=user.id,
        attendance_date=target_date,
        status="On Leave",
    )
    db_session.add(attendance)
    db_session.commit()

    request.allocations.clear()
    request.total_days = 0
    db_session.flush()

    assert determine_attendance_status_for_date(db_session, user.id, target_date) == "Absent"
    assert request.total_days == len(request.allocations) == 0


@pytest.mark.parametrize(
    ("attendance_mode", "approved_wfh"),
    [("onsite", False), ("office", True)],
)
def test_worked_assigned_holiday_counts_as_extra_working_day(
    db_session: Session,
    attendance_mode: str,
    approved_wfh: bool,
):
    user = create_user(db_session)
    user.attendance_mode = attendance_mode
    target_date = date(2026, 10, 2)
    create_holiday(db_session, user.id, target_date)
    db_session.add(
        WorkingSunday(
            user_id=user.id,
            work_date=target_date,
        )
    )
    db_session.add(
        Attendance(
            user_id=user.id,
            attendance_date=target_date,
            check_in=datetime(2026, 10, 2, 9, 0),
            check_out=datetime(2026, 10, 2, 17, 0),
            status="Present",
        )
    )
    if approved_wfh:
        db_session.add(
            WFHRequest(
                user_id=user.id,
                attendance_date=target_date,
                status="Approved",
            )
        )
    db_session.commit()

    summary = monthly_summary(
        user_id=user.id,
        year=2026,
        month=10,
        from_date=None,
        to_date=None,
        db=db_session,
        current_user=user,
    )

    assert summary["Extra Working Day"] == 1
    assert summary["Present"] == 1


def test_worked_assigned_holiday_status_matches_all_attendance_views(
    db_session: Session,
    monkeypatch,
):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    target_date = date(2026, 10, 2)
    create_holiday(db_session, admin.id, target_date)
    db_session.add(WorkingSunday(user_id=user.id, work_date=target_date, marked_by=admin.id))
    db_session.add(
        Attendance(
            user_id=user.id,
            attendance_date=target_date,
            check_in=datetime(2026, 10, 2, 9, 0),
            check_out=datetime(2026, 10, 2, 17, 0),
            status="Present",
        )
    )
    db_session.commit()
    monkeypatch.setattr(attendance_router, "require_team_permission", lambda *_args: [])

    employee_rows = my_attendance(
        month=None,
        year=None,
        date_value=target_date.isoformat(),
        db=db_session,
        current_user=user,
    )
    selected_user_rows = user_attendance(
        user_id=user.id,
        month=None,
        year=None,
        date_value=target_date.isoformat(),
        db=db_session,
        current_user=user,
    )
    admin_rows = get_all_attendance(
        year=target_date.year,
        month=target_date.month,
        date_value=target_date,
        from_date=None,
        to_date=None,
        employee_ids=[user.id],
        department_id=None,
        db=db_session,
        current_user=admin,
    )
    summary = monthly_summary(
        user_id=user.id,
        year=target_date.year,
        month=target_date.month,
        from_date=None,
        to_date=None,
        db=db_session,
        current_user=user,
    )

    assert [row["status"] for row in employee_rows] == ["Extra Working Day"]
    assert [row["status"] for row in selected_user_rows] == ["Extra Working Day"]
    assert [row["status"] for row in admin_rows] == ["Extra Working Day"]
    assert summary["Extra Working Day"] == 1
    assert summary["Present"] == 1
    assert summary["Total Hours"] == 8.0
    assert employee_rows[0]["check_in"].startswith("2026-10-02T09:00:00")
    assert employee_rows[0]["check_out"].startswith("2026-10-02T17:00:00")
    assert selected_user_rows[0]["check_in"].startswith("2026-10-02T09:00:00")
    assert admin_rows[0]["check_out"].startswith("2026-10-02T17:00:00")


def test_extra_working_day_mark_and_override_preserve_explicit_status(
    db_session: Session,
):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    target_date = date(2026, 10, 2)
    create_holiday(db_session, admin.id, target_date)

    marked = mark_working_sunday(
        WorkingSundayCreate(user_id=user.id, work_date=target_date),
        db=db_session,
        current_user=admin,
    )
    overridden = manual_update_by_user_date(
        user_id=user.id,
        date_value=target_date.isoformat(),
        payload=AttendanceManualUpdate(status="Present"),
        db=db_session,
        current_user=admin,
    )

    assert marked["message"] == "Marked as working day"
    assert overridden["status"] == "Extra Working Day"
    assert overridden["is_working_sunday"] is True
    manual_extra_date = date(2026, 10, 16)
    manual_extra = manual_update_by_user_date(
        user_id=user.id,
        date_value=manual_extra_date.isoformat(),
        payload=AttendanceManualUpdate(status="Extra Working Day"),
        db=db_session,
        current_user=admin,
    )
    summary = monthly_summary(
        user_id=user.id,
        year=target_date.year,
        month=target_date.month,
        from_date=None,
        to_date=None,
        db=db_session,
        current_user=user,
    )

    assert manual_extra["status"] == "Extra Working Day"
    assert summary["Extra Working Day"] == 2
    assert summary["Present"] == 2
    assert db_session.query(WorkingSunday).filter_by(
        user_id=user.id,
        work_date=target_date,
    ).count() == 1


def test_manual_statuses_and_unassigned_nonworking_days_keep_their_meaning(
    db_session: Session,
):
    user = create_user(db_session)
    create_company_settings(db_session, weekly_off_day="Sunday")
    statuses_by_date = {
        date(2026, 10, 5): "Present",
        date(2026, 10, 6): "Late",
        date(2026, 10, 7): "Half Day",
        date(2026, 10, 8): "WFH",
        date(2026, 10, 9): "On Leave",
        date(2026, 10, 10): "Absent",
    }
    db_session.add_all(
        Attendance(
            user_id=user.id,
            attendance_date=attendance_date,
            status=status,
            manual_override=True,
        )
        for attendance_date, status in statuses_by_date.items()
    )
    create_holiday(db_session, user.id, date(2026, 10, 2))
    db_session.commit()

    assert {
        attendance_date: determine_attendance_status_for_date(
            db_session, user.id, attendance_date
        )
        for attendance_date in statuses_by_date
    } == statuses_by_date
    assert determine_attendance_status_for_date(
        db_session, user.id, date(2026, 10, 2)
    ) == "Holiday"
    assert determine_attendance_status_for_date(
        db_session, user.id, date(2026, 10, 11)
    ) == "Weekly Off"


def test_weekly_off_override_clears_times_and_does_not_affect_attendance_or_salary_counts(
    db_session: Session,
    monkeypatch,
):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    create_company_settings(db_session, weekly_off_day="Sunday")
    target_date = date(2026, 10, 11)
    attendance = Attendance(
        user_id=user.id,
        attendance_date=target_date,
        check_in=datetime(2026, 10, 11, 9, 0),
        check_out=datetime(2026, 10, 11, 17, 0),
        status="Present",
    )
    db_session.add(attendance)
    db_session.commit()
    monkeypatch.setattr(
        salary_attendance, "india_today", lambda: date(2026, 10, 12)
    )

    summary_before = monthly_summary(
        user_id=user.id,
        year=2026,
        month=10,
        from_date=None,
        to_date=None,
        db=db_session,
        current_user=user,
    )
    salary_before = derive_salary_attendance_counts(db_session, user, 2026, 10)
    result = manual_update(
        attendance_id=attendance.id,
        payload=AttendanceManualUpdate(
            status="Weekly Off",
            check_in=datetime(2026, 10, 11, 10, 0),
            check_out=datetime(2026, 10, 11, 18, 0),
        ),
        db=db_session,
        current_user=admin,
    )
    db_session.refresh(attendance)
    summary_after = monthly_summary(
        user_id=user.id,
        year=2026,
        month=10,
        from_date=None,
        to_date=None,
        db=db_session,
        current_user=user,
    )
    history_rows = my_attendance(
        month=10,
        year=2026,
        date_value=None,
        db=db_session,
        current_user=user,
    )
    salary_after = derive_salary_attendance_counts(db_session, user, 2026, 10)
    history_row = next(
        row for row in history_rows
        if row["attendance_date"] == target_date.isoformat()
    )

    assert result["status"] == "Weekly Off"
    assert attendance.status == "Weekly Off"
    assert attendance.manual_override is True
    assert attendance.check_in is None
    assert attendance.check_out is None
    assert history_row["status"] == "Weekly Off"
    assert history_row["is_display_only"] is False
    assert determine_attendance_status_for_date(
        db_session, user.id, target_date
    ) == "Weekly Off"
    assert summary_before["Present"] == 1
    assert summary_after["Present"] == 0
    assert summary_after["Absent"] == summary_before["Absent"]
    assert summary_after["Late"] == summary_before["Late"]
    assert summary_after["Half Day"] == summary_before["Half Day"]
    assert summary_after["Extra Working Day"] == summary_before["Extra Working Day"]
    assert summary_after["Holiday"] == summary_before["Holiday"]
    assert salary_after == salary_before
    assert db_session.query(Attendance).filter_by(
        user_id=user.id, attendance_date=target_date
    ).count() == 1
    assert db_session.query(ActivityLog).filter(
        ActivityLog.activity == f"Manually updated attendance #{attendance.id}"
    ).count() == 1
    changed_status = db_session.query(ChangedLog).filter(
        ChangedLog.employee_id == user.id,
        ChangedLog.item_name == f"{target_date} Status",
        ChangedLog.new_value == "Weekly Off",
    ).first()
    assert changed_status is not None
    changed_check_in = db_session.query(ChangedLog).filter(
        ChangedLog.employee_id == user.id,
        ChangedLog.item_name == f"{target_date} Check In",
        ChangedLog.new_value.is_(None),
    ).first()
    assert changed_check_in is not None


def test_weekly_off_override_rejects_working_sunday_without_writes(db_session: Session):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    create_company_settings(db_session, weekly_off_day="Sunday")
    target_date = date(2026, 10, 11)
    db_session.add(WorkingSunday(user_id=user.id, work_date=target_date))
    attendance = Attendance(
        user_id=user.id,
        attendance_date=target_date,
        check_in=datetime(2026, 10, 11, 9, 0),
        check_out=datetime(2026, 10, 11, 17, 0),
        status="Present",
    )
    db_session.add(attendance)
    db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        manual_update_by_user_date(
            user_id=user.id,
            date_value=target_date.isoformat(),
            payload=AttendanceManualUpdate(status="Weekly Off"),
            db=db_session,
            current_user=admin,
        )

    assert exc_info.value.status_code == 400
    db_session.refresh(attendance)
    assert attendance.status == "Present"
    assert attendance.check_in == datetime(2026, 10, 11, 9, 0)
    assert attendance.check_out == datetime(2026, 10, 11, 17, 0)
    assert db_session.query(ActivityLog).filter(
        ActivityLog.activity.contains("Manually updated attendance")
    ).count() == 0
    with pytest.raises(HTTPException) as existing_record_error:
        manual_update(
            attendance_id=attendance.id,
            payload=AttendanceManualUpdate(status="Weekly Off"),
            db=db_session,
            current_user=admin,
        )
    assert existing_record_error.value.status_code == 400
    db_session.refresh(attendance)
    assert attendance.status == "Present"
    assert attendance.check_in == datetime(2026, 10, 11, 9, 0)
    assert attendance.check_out == datetime(2026, 10, 11, 17, 0)


def test_weekly_off_override_rolls_back_attendance_and_audit_on_commit_failure(
    db_session: Session,
    monkeypatch,
):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    target_date = date(2026, 10, 12)
    attendance = Attendance(
        user_id=user.id,
        attendance_date=target_date,
        check_in=datetime(2026, 10, 12, 9, 0),
        check_out=datetime(2026, 10, 12, 17, 0),
        status="Present",
    )
    db_session.add(attendance)
    db_session.commit()

    def fail_commit():
        raise RuntimeError("simulated attendance override commit failure")

    monkeypatch.setattr(db_session, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="simulated attendance override commit failure"):
        manual_update_by_user_date(
            user_id=user.id,
            date_value=target_date.isoformat(),
            payload=AttendanceManualUpdate(status="Weekly Off"),
            db=db_session,
            current_user=admin,
        )

    db_session.rollback()
    persisted = db_session.query(Attendance).filter_by(id=attendance.id).one()
    assert persisted.status == "Present"
    assert persisted.check_in == datetime(2026, 10, 12, 9, 0)
    assert persisted.check_out == datetime(2026, 10, 12, 17, 0)
    assert persisted.manual_override is False
    assert db_session.query(ActivityLog).filter(
        ActivityLog.activity.contains("Manually updated attendance")
    ).count() == 0
    assert db_session.query(ChangedLog).filter(
        ChangedLog.employee_id == user.id,
        ChangedLog.item_name == f"{target_date} Status",
    ).count() == 0


@pytest.mark.parametrize(
    ("conflict", "endpoint"),
    [
        ("holiday", "by_date"),
        ("holiday", "by_id"),
        ("wfh", "by_date"),
        ("wfh", "by_id"),
        ("leave", "by_date"),
        ("leave", "by_id"),
    ],
)
def test_weekly_off_override_rejects_holiday_and_approved_attendance_exceptions(
    db_session: Session,
    conflict: str,
    endpoint: str,
):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    target_date = date(2026, 10, 11)
    if conflict == "holiday":
        create_holiday(db_session, admin.id, target_date)
        expected_detail = "Cannot mark Weekly Off on a public holiday."
    elif conflict == "wfh":
        db_session.add(
            WFHRequest(
                user_id=user.id,
                attendance_date=target_date,
                status="Approved",
            )
        )
        db_session.commit()
        expected_detail = "Cannot mark Weekly Off on a date with an approved WFH request."
    else:
        create_leave_request(
            db_session,
            user,
            target_date,
            target_date,
            [(target_date, "Paid")],
        )
        expected_detail = "Cannot mark Weekly Off on a date covered by approved leave."

    attendance = None
    if endpoint == "by_id":
        attendance = Attendance(
            user_id=user.id,
            attendance_date=target_date,
            check_in=datetime(2026, 10, 11, 9, 0),
            check_out=datetime(2026, 10, 11, 17, 0),
            status="Present",
        )
        db_session.add(attendance)
        db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        if endpoint == "by_date":
            manual_update_by_user_date(
                user_id=user.id,
                date_value=target_date.isoformat(),
                payload=AttendanceManualUpdate(status="Weekly Off"),
                db=db_session,
                current_user=admin,
            )
        else:
            assert attendance is not None
            manual_update(
                attendance_id=attendance.id,
                payload=AttendanceManualUpdate(status="Weekly Off"),
                db=db_session,
                current_user=admin,
            )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == expected_detail
    assert db_session.query(WorkingSunday).filter_by(
        user_id=user.id, work_date=target_date
    ).count() == 0
    assert db_session.query(Attendance).filter(
        Attendance.user_id == user.id,
        Attendance.attendance_date == target_date,
    ).count() == (1 if attendance else 0)
    if attendance:
        db_session.refresh(attendance)
        assert attendance.status == "Present"
        assert attendance.check_in == datetime(2026, 10, 11, 9, 0)
        assert attendance.check_out == datetime(2026, 10, 11, 17, 0)
        assert attendance.manual_override is False
    assert db_session.query(ActivityLog).filter(
        ActivityLog.activity.contains("Manually updated attendance")
    ).count() == 0
    assert db_session.query(ChangedLog).filter(
        ChangedLog.employee_id == user.id,
        ChangedLog.item_name.contains(str(target_date)),
    ).count() == 0


def test_working_sunday_rejects_persisted_weekly_off_override(db_session: Session):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    create_company_settings(db_session, weekly_off_day="Sunday")
    target_date = date(2026, 10, 11)
    manual_update_by_user_date(
        user_id=user.id,
        date_value=target_date.isoformat(),
        payload=AttendanceManualUpdate(status="Weekly Off"),
        db=db_session,
        current_user=admin,
    )
    attendance = db_session.query(Attendance).filter_by(
        user_id=user.id,
        attendance_date=target_date,
    ).one()
    existing_activity_count = db_session.query(ActivityLog).count()

    with pytest.raises(HTTPException) as exc_info:
        mark_working_sunday(
            WorkingSundayCreate(user_id=user.id, work_date=target_date),
            db=db_session,
            current_user=admin,
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == (
        "Cannot assign a working day while this date has a Weekly Off attendance override."
    )
    assert db_session.query(WorkingSunday).filter_by(
        user_id=user.id, work_date=target_date
    ).count() == 0
    assert db_session.query(ActivityLog).count() == existing_activity_count
    db_session.refresh(attendance)
    assert attendance.status == "Weekly Off"
    assert attendance.check_in is None
    assert attendance.check_out is None


def test_unauthorized_team_leader_cannot_apply_weekly_off_override(
    db_session: Session,
    monkeypatch,
):
    team_leader = create_user(db_session, role="team_leader")
    employee = create_user(db_session)
    monkeypatch.setattr(
        attendance_router, "has_permission", lambda *_args: False
    )

    with pytest.raises(HTTPException) as exc_info:
        manual_update_by_user_date(
            user_id=employee.id,
            date_value="2026-10-11",
            payload=AttendanceManualUpdate(status="Weekly Off"),
            db=db_session,
            current_user=team_leader,
        )

    assert exc_info.value.status_code == 403
    assert db_session.query(Attendance).filter_by(user_id=employee.id).count() == 0


def test_marking_unworked_weekly_off_does_not_count_as_present_or_extra_day(
    db_session: Session,
):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    create_company_settings(db_session, weekly_off_day="Sunday")
    target_date = date(2026, 10, 11)

    mark_working_sunday(
        WorkingSundayCreate(user_id=user.id, work_date=target_date),
        db=db_session,
        current_user=admin,
    )
    summary = monthly_summary(
        user_id=user.id,
        year=target_date.year,
        month=target_date.month,
        from_date=None,
        to_date=None,
        db=db_session,
        current_user=user,
    )

    assert summary["Present"] == 0
    assert summary["Extra Working Day"] == 0


def test_status_overrides_preserve_recorded_times_and_summary_hours(
    db_session: Session,
    monkeypatch,
):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    extra_date = date(2026, 10, 5)
    late_date = date(2026, 10, 6)
    leave_date = date(2026, 10, 7)
    no_time_date = date(2026, 10, 8)
    extra_record = Attendance(
        user_id=user.id,
        attendance_date=extra_date,
        check_in=datetime(2026, 10, 5, 9, 0),
        check_out=datetime(2026, 10, 5, 17, 0),
        status="Present",
    )
    db_session.add_all(
        [
            extra_record,
            Attendance(
                user_id=user.id,
                attendance_date=late_date,
                check_in=datetime(2026, 10, 6, 10, 0),
                check_out=datetime(2026, 10, 6, 17, 0),
                status="Present",
            ),
            Attendance(
                user_id=user.id,
                attendance_date=leave_date,
                check_in=datetime(2026, 10, 7, 9, 0),
                check_out=datetime(2026, 10, 7, 17, 0),
                status="Present",
            ),
        ]
    )
    db_session.commit()

    extra_result = manual_update(
        attendance_id=extra_record.id,
        payload=AttendanceManualUpdate(status="Extra Working Day"),
        db=db_session,
        current_user=admin,
    )
    late_result = manual_update_by_user_date(
        user_id=user.id,
        date_value=late_date.isoformat(),
        payload=AttendanceManualUpdate(status="Late"),
        db=db_session,
        current_user=admin,
    )
    leave_result = manual_update_by_user_date(
        user_id=user.id,
        date_value=leave_date.isoformat(),
        payload=AttendanceManualUpdate(status="On Leave"),
        db=db_session,
        current_user=admin,
    )
    no_time_result = manual_update_by_user_date(
        user_id=user.id,
        date_value=no_time_date.isoformat(),
        payload=AttendanceManualUpdate(status="Extra Working Day"),
        db=db_session,
        current_user=admin,
    )

    assert extra_result["status"] == "Extra Working Day"
    assert extra_result["check_in"].startswith("2026-10-05T09:00:00")
    assert extra_result["check_out"].startswith("2026-10-05T17:00:00")
    assert late_result["status"] == "Late"
    assert late_result["check_in"].startswith("2026-10-06T10:00:00")
    assert late_result["check_out"].startswith("2026-10-06T17:00:00")
    assert leave_result["status"] == "On Leave"
    assert leave_result["check_in"].startswith("2026-10-07T09:00:00")
    assert leave_result["check_out"].startswith("2026-10-07T17:00:00")
    assert no_time_result["status"] == "Extra Working Day"
    assert no_time_result["check_in"] is None
    assert no_time_result["check_out"] is None

    monkeypatch.setattr(attendance_router, "require_team_permission", lambda *_args: [])
    employee_rows = my_attendance(
        month=10,
        year=2026,
        date_value=None,
        db=db_session,
        current_user=user,
    )
    selected_user_rows = user_attendance(
        user_id=user.id,
        month=10,
        year=2026,
        date_value=None,
        db=db_session,
        current_user=user,
    )
    admin_rows = get_all_attendance(
        year=2026,
        month=10,
        date_value=None,
        from_date=None,
        to_date=None,
        employee_ids=[user.id],
        department_id=None,
        db=db_session,
        current_user=admin,
    )
    summary = monthly_summary(
        user_id=user.id,
        year=2026,
        month=10,
        from_date=None,
        to_date=None,
        db=db_session,
        current_user=user,
    )
    for rows in (employee_rows, selected_user_rows, admin_rows):
        rows_by_date = {row["attendance_date"]: row for row in rows}
        assert rows_by_date[extra_date.isoformat()]["status"] == "Extra Working Day"
        assert rows_by_date[extra_date.isoformat()]["check_in"].startswith("2026-10-05T09:00:00")
        assert rows_by_date[late_date.isoformat()]["status"] == "Late"
        assert rows_by_date[late_date.isoformat()]["check_out"].startswith("2026-10-06T17:00:00")
        assert rows_by_date[leave_date.isoformat()]["status"] == "On Leave"
        assert rows_by_date[leave_date.isoformat()]["check_in"].startswith("2026-10-07T09:00:00")
        assert rows_by_date[no_time_date.isoformat()]["check_in"] is None
        assert rows_by_date[no_time_date.isoformat()]["check_out"] is None

    assert summary["Present"] == 3
    assert summary["Extra Working Day"] == 2
    assert summary["Late"] == 1
    assert summary["Leave"] == 1
    assert summary["Total Hours"] == 23.0


def test_admin_dashboard_counts_extra_working_day_as_present(
    db_session: Session,
    monkeypatch,
):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    today = date(2026, 10, 12)
    db_session.add(
        Attendance(
            user_id=user.id,
            attendance_date=today,
            status="Extra Working Day",
            manual_override=True,
        )
    )
    db_session.commit()
    monkeypatch.setattr(dashboard_router, "india_today", lambda: today)

    summary = dashboard_router.get_admin_dashboard(db=db_session, current_user=admin)

    assert summary.present_today == 1
    assert summary.extra_working_day_today == 1


def test_approved_wfh_without_attendance_is_not_counted_as_present(
    db_session: Session,
    monkeypatch,
):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    target_date = date(2026, 10, 7)
    db_session.add(WFHRequest(user_id=user.id, attendance_date=target_date, status="Approved"))
    db_session.commit()
    monkeypatch.setattr(reports_router, "has_permission", lambda *_args: True)
    monkeypatch.setattr(reports_router, "require_team_permission", lambda *_args: [])

    summary = monthly_summary(
        user_id=user.id,
        year=target_date.year,
        month=target_date.month,
        from_date=None,
        to_date=None,
        db=db_session,
        current_user=user,
    )
    employee_summaries = reports_router.employee_wise_summary(
        year=target_date.year,
        month=target_date.month,
        db=db_session,
        current_user=admin,
    )
    employee_summary = next(row for row in employee_summaries if row["user_id"] == user.id)

    assert summary["WFH"] == 0
    assert summary["Present"] == 0
    assert employee_summary["WFH"] == 0
    assert employee_summary["Present"] == 0


def test_monthly_employee_summary_lists_worked_assigned_holiday_as_extra_day(
    db_session: Session,
    monkeypatch,
):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    target_date = date(2026, 10, 2)
    create_holiday(db_session, admin.id, target_date)
    db_session.add(
        WorkingSunday(
            user_id=user.id,
            work_date=target_date,
            marked_by=admin.id,
        )
    )
    db_session.add(
        Attendance(
            user_id=user.id,
            attendance_date=target_date,
            check_in=datetime(2026, 10, 2, 9, 0),
            check_out=datetime(2026, 10, 2, 17, 0),
            status="Present",
        )
    )
    db_session.commit()
    monkeypatch.setattr(reports_router, "has_permission", lambda *_args: True)
    monkeypatch.setattr(reports_router, "require_team_permission", lambda *_args: [])

    summary = reports_router.employee_wise_summary(
        year=2026,
        month=10,
        db=db_session,
        current_user=admin,
    )

    employee = next(row for row in summary if row["user_id"] == user.id)
    assert employee["Extra Working Day"] == 1
    assert employee["Present"] == 1


def test_report_history_orders_holiday_between_report_dates(
    db_session: Session,
    monkeypatch,
):
    admin = create_user(db_session, role="admin")
    user = create_user(db_session)
    first_date = date(2026, 10, 1)
    holiday_date = date(2026, 10, 2)
    last_date = date(2026, 10, 3)
    create_holiday(db_session, admin.id, holiday_date)
    db_session.add_all(
        [
            DailyReportData(user_id=user.id, attendance_date=first_date),
            DailyReportData(user_id=user.id, attendance_date=last_date),
        ]
    )
    db_session.commit()
    monkeypatch.setattr(reports_router, "has_permission", lambda *_args: True)

    history = reports_router.get_report_history(
        days=None,
        month=None,
        date_value=None,
        department_id=None,
        user_id=user.id,
        db=db_session,
        current_user=admin,
    )

    assert [row["attendance_date"] for row in history] == [
        last_date.isoformat(),
        holiday_date.isoformat(),
        first_date.isoformat(),
    ]
    assert history[1]["day_label"] == "Test Holiday"


def test_deleting_holiday_reallocates_new_chargeable_date_without_negative_balance(
    db_session: Session,
):
    user = create_user(db_session)
    user.carried_leave = 0
    target_date = date(2026, 10, 13)
    holiday = create_holiday(db_session, user.id, target_date)
    leave_request = create_leave_request(
        db_session,
        user,
        target_date,
        target_date,
        [],
    )

    delete_holiday(holiday.id, db=db_session, current_user=user)

    db_session.refresh(leave_request)
    assert len(leave_request.allocations) == 1
    assert leave_request.allocations[0].allocation_date == target_date
    assert leave_request.allocations[0].leave_category == "Paid"
    assert leave_request.total_days == 1
    assert user.carried_leave == 0


def test_deleting_holiday_on_weekly_off_does_not_add_leave_when_sandwich_is_off(
    db_session: Session,
):
    create_company_settings(db_session, sandwich_method_enabled=False)
    user = create_user(db_session)
    sunday = date(2026, 10, 11)
    holiday = create_holiday(db_session, user.id, sunday)
    leave_request = create_leave_request(
        db_session,
        user,
        date(2026, 10, 10),
        date(2026, 10, 12),
        [
            (date(2026, 10, 10), "Unpaid"),
            (date(2026, 10, 12), "Unpaid"),
        ],
    )
    attendance = Attendance(
        user_id=user.id,
        attendance_date=sunday,
        status="Holiday",
    )
    db_session.add(attendance)
    db_session.commit()

    delete_holiday(holiday.id, db=db_session, current_user=user)

    db_session.refresh(leave_request)
    assert [row.allocation_date for row in leave_request.allocations] == [
        date(2026, 10, 10),
        date(2026, 10, 12),
    ]
    assert leave_request.total_days == 2
    assert attendance.status == "Absent"


def test_manual_allocation_override_rejects_excluded_weekly_off_and_syncs_total(
    db_session: Session,
):
    create_company_settings(db_session, sandwich_method_enabled=False)
    admin = create_user(db_session, role="superadmin")
    user = create_user(db_session)
    user.carried_leave = 0
    leave_request = create_leave_request(
        db_session,
        user,
        date(2026, 10, 10),
        date(2026, 10, 12),
        [
            (date(2026, 10, 10), "Carried"),
            (date(2026, 10, 11), "Carried"),
            (date(2026, 10, 12), "Unpaid"),
        ],
    )
    user.carried_leave = 0
    db_session.commit()
    payload = LeaveAllocationOverride(
        allocations=[
            LeaveRequestAllocationIn(
                allocation_date=date(2026, 10, 10),
                leave_category="Unpaid",
            ),
            LeaveRequestAllocationIn(
                allocation_date=date(2026, 10, 12),
                leave_category="Unpaid",
            ),
        ]
    )

    with (
        patch("routers.leave.get_carried_leave_balance", return_value=0),
        patch("routers.leave.refresh_leave_accrual"),
    ):
        updated = override_leave_allocations(
            leave_request.id,
            payload,
            db=db_session,
            current_user=admin,
        )

    assert [row.allocation_date for row in updated.allocations] == [
        date(2026, 10, 10),
        date(2026, 10, 12),
    ]
    assert updated.total_days == len(updated.allocations) == 2
    assert user.carried_leave == 2


def test_manual_allocation_override_rejects_holiday_date(db_session: Session):
    create_company_settings(db_session)
    admin = create_user(db_session, role="superadmin")
    user = create_user(db_session)
    target_date = date(2026, 10, 13)
    create_holiday(db_session, user.id, target_date)
    leave_request = create_leave_request(
        db_session,
        user,
        date(2026, 10, 12),
        date(2026, 10, 14),
        [
            (date(2026, 10, 12), "Unpaid"),
            (date(2026, 10, 14), "Unpaid"),
        ],
        status="Pending",
    )

    payload = LeaveAllocationOverride(
        allocations=[
            LeaveRequestAllocationIn(allocation_date=date(2026, 10, 12), leave_category="Unpaid"),
            LeaveRequestAllocationIn(allocation_date=target_date, leave_category="Unpaid"),
            LeaveRequestAllocationIn(allocation_date=date(2026, 10, 14), leave_category="Unpaid"),
        ]
    )
    with pytest.raises(HTTPException) as error:
        override_leave_allocations(
            leave_request.id,
            payload,
            db=db_session,
            current_user=admin,
        )
    assert error.value.detail == "Allocations must contain exactly the chargeable dates in the leave range."
