"""
schemas.py
Pydantic models used for request validation and response serialization.
"""

from datetime import date, datetime, time
import re
from zoneinfo import ZoneInfo
from typing import Optional, List, Literal

from pydantic import BaseModel, EmailStr, ConfigDict, Field, field_validator


# =========================================================
# Shared config
# =========================================================
class ORMBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class NotificationOut(ORMBase):
    id: int
    recipient_user_id: int
    actor_user_id: Optional[int] = None
    notification_type: str
    title: str
    message: str
    route: Optional[str] = None
    entity_type: Optional[str] = None
    entity_id: Optional[int] = None
    metadata: Optional[dict] = None
    is_read: bool
    read_at: Optional[datetime] = None
    created_at: datetime


class NotificationListOut(BaseModel):
    items: List[NotificationOut]
    total: int
    unread_count: int


class FeedbackCreate(BaseModel):
    feedback_type: str
    description: str
    is_anonymous: bool = False

    @field_validator("feedback_type")
    @classmethod
    def validate_feedback_type(cls, value: str) -> str:
        if value not in {"positive", "negative"}:
            raise ValueError("Feedback type must be positive or negative")
        return value

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Description is required")
        return value.strip()


# =========================================================
# Auth
# =========================================================
class LoginRequest(BaseModel):
    mobile: str
    password: str
    device_token: Optional[str] = None
    device_name: Optional[str] = None
    browser_name: Optional[str] = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    user_id: int
    name: str


class PasswordResetRequest(BaseModel):
    email: EmailStr


class PasswordResetConfirm(BaseModel):
    token: str
    new_password: str


# =========================================================
# Users
# =========================================================
def normalize_mobile(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    normalized = re.sub(r"\s+", "", value)
    if not normalized:
        raise ValueError("Mobile number is required")
    return normalized


class UserBase(BaseModel):
    name: str
    mobile: str
    email: Optional[EmailStr] = None
    department: str
    designation: str
    place_of_posting: Optional[str] = None
    date_of_joining: Optional[date] = None
    location: Optional[str] = None
    pan_number: Optional[str] = None
    account_number: Optional[str] = None
    payment_mode: Optional[str] = None
    address_line_1: Optional[str] = None
    address_line_2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    pincode: Optional[str] = None
    country: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    role: str = "user"
    role_id: Optional[int] = None
    status: str = "active"
    attendance_mode: Literal["office", "onsite"] = "office"
    annual_leave: int = 6

    @field_validator("mobile", mode="before")
    @classmethod
    def remove_mobile_whitespace(cls, value: str) -> str:
        normalized = normalize_mobile(value)
        if normalized is None:
            raise ValueError("Mobile number is required")
        return normalized


class UserCreate(UserBase):
    date_of_joining: date
    password: str


class UserUpdate(BaseModel):
    name: Optional[str] = None
    mobile: Optional[str] = None
    email: Optional[EmailStr] = None
    department: Optional[str] = None
    designation: Optional[str] = None
    place_of_posting: Optional[str] = None
    date_of_joining: Optional[date] = None
    location: Optional[str] = None
    pan_number: Optional[str] = None
    account_number: Optional[str] = None
    payment_mode: Optional[str] = None
    address_line_1: Optional[str] = None
    address_line_2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    pincode: Optional[str] = None
    country: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    role: Optional[str] = None
    role_id: Optional[int] = None
    status: Optional[str] = None
    attendance_mode: Optional[Literal["office", "onsite"]] = None
    annual_leave: Optional[int] = None

    @field_validator("mobile", mode="before")
    @classmethod
    def remove_mobile_whitespace(cls, value: Optional[str]) -> Optional[str]:
        return normalize_mobile(value)

    @field_validator("attendance_mode", mode="before")
    @classmethod
    def reject_null_attendance_mode(cls, value):
        if value is None:
            raise ValueError("attendance_mode cannot be null")
        return value


class UserOut(ORMBase):
    id: int
    name: str
    mobile: str
    email: Optional[EmailStr] = None
    role: str
    role_id: Optional[int] = None
    role_key: Optional[str] = None
    attendance_mode: Literal["office", "onsite"]
    department: str
    designation: str
    place_of_posting: Optional[str] = None
    date_of_joining: Optional[date] = None
    location: Optional[str] = None
    pan_number: Optional[str] = None
    account_number: Optional[str] = None
    payment_mode: Optional[str] = None
    address_line_1: Optional[str] = None
    address_line_2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    pincode: Optional[str] = None
    country: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    status: str
    created_at: datetime
    annual_leave: int
    leave_encashed: int
    device_name: Optional[str] = None
    last_login: Optional[datetime] = None


class EmployeeSelectorOut(ORMBase):
    id: int
    name: str
    role: str
    role_key: Optional[str] = None
    designation: str = ""
    department: str = ""
    email: Optional[str] = None
    mobile: Optional[str] = None
    place_of_posting: Optional[str] = None
    date_of_joining: Optional[date] = None
    location: Optional[str] = None
    pan_number: Optional[str] = None
    account_number: Optional[str] = None
    payment_mode: Optional[str] = None
    address_line_1: Optional[str] = None
    address_line_2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    pincode: Optional[str] = None
    country: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None
    emergency_contact_phone: Optional[str] = None


class PersonalProfileUpdate(BaseModel):
    email: Optional[str] = None
    mobile: Optional[str] = None
    location: Optional[str] = None
    pan_number: Optional[str] = None
    account_number: Optional[str] = None
    payment_mode: Optional[str] = None
    address_line_1: Optional[str] = None
    address_line_2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    pincode: Optional[str] = None
    country: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None
    emergency_contact_phone: Optional[str] = None

    @field_validator("mobile", mode="before")
    @classmethod
    def remove_mobile_whitespace(cls, value: Optional[str]) -> Optional[str]:
        return normalize_mobile(value)


class ProfileEditRequestCreate(BaseModel):
    section: str
    requested_data: dict[str, Optional[str]]

    @field_validator("section")
    @classmethod
    def validate_section(cls, value: str) -> str:
        if value not in {"address", "emergency_contact"}:
            raise ValueError("section must be address or emergency_contact")
        return value


class ProfileEditRequestDecision(BaseModel):
    status: str

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str) -> str:
        if value not in {"Approved", "Rejected"}:
            raise ValueError("status must be Approved or Rejected")
        return value


class EmployeePersonalDocumentOut(ORMBase):
    id: int
    employee_id: int
    document_type: str
    title: str
    original_filename: str
    file_name: str
    file_path: str
    mime_type: Optional[str] = None
    file_size: int
    uploaded_at: datetime


class PersonalDocumentRequestDecision(BaseModel):
    status: str

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str) -> str:
        if value not in {"Approved", "Rejected"}:
            raise ValueError("status must be Approved or Rejected")
        return value


class SalarySlipParticular(BaseModel):
    name: str
    amount: float = 0


class SalarySlipEmployeeDetails(BaseModel):
    name: str = ""
    designation: str = ""
    department: str = ""
    phone_number: str = ""
    email: str = ""
    joining_date: str = ""
    pan_number: str = ""
    account_number: str = ""
    location: str = ""
    payment_mode: str = ""
    days_in_month: float
    days_worked: float = 0
    days_paid: float = 0


class SalarySlipRow(BaseModel):
    name: str
    amount: float = 0


class SalarySlipCreate(BaseModel):
    employee_id: int
    month: int
    year: int
    employee_details: Optional[SalarySlipEmployeeDetails] = None
    earnings: Optional[List[SalarySlipRow]] = None
    deductions: Optional[List[SalarySlipRow]] = None
    lwp_days: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    half_day_days: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    lop_deduction_override: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    half_day_deduction_override: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    particulars: Optional[List[SalarySlipParticular]] = None
    send: bool = False


class SalarySlipRequestCreate(BaseModel):
    month: int
    year: int
    employee_details: Optional[SalarySlipEmployeeDetails] = None
    earnings: Optional[List[SalarySlipRow]] = None
    deductions: Optional[List[SalarySlipRow]] = None
    lwp_days: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    half_day_days: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    particulars: Optional[List[SalarySlipParticular]] = None


class SalarySlipReviewUpdate(BaseModel):
    employee_details: Optional[SalarySlipEmployeeDetails] = None
    earnings: Optional[List[SalarySlipRow]] = None
    deductions: Optional[List[SalarySlipRow]] = None
    lwp_days: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    half_day_days: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    lop_deduction_override: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    half_day_deduction_override: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    particulars: Optional[List[SalarySlipParticular]] = None


class SalarySlipOut(ORMBase):
    id: int
    employee_id: int
    employee_name: Optional[str] = None
    month: int
    year: int
    particulars: str
    total_amount: float
    employee_details: Optional[dict] = None
    earnings: Optional[List[SalarySlipRow]] = None
    deductions: Optional[List[SalarySlipRow]] = None
    lwp_days: Optional[float] = None
    half_day_days: Optional[float] = None
    total_earnings: Optional[float] = None
    lop_deduction: Optional[float] = None
    lop_deduction_override: Optional[float] = None
    half_day_deduction: Optional[float] = None
    half_day_deduction_override: Optional[float] = None
    salary_breakdown_total: Optional[float] = None
    total_deductions: Optional[float] = None
    net_pay: Optional[float] = None
    status: str
    created_at: datetime


class KundliNoteCreate(BaseModel):
    employee_id: int
    positive_note: Optional[str] = None
    negative_note: Optional[str] = None


class OfferLetterCreate(BaseModel):
    employee_id: int
    employee_name: str
    designation: str
    department: str
    place_of_posting: str
    date_of_joining: str
    letter_date: str
    company_address: str
    acceptance_date: Optional[str] = None
    send: bool = False


class AppointmentLetterCreate(BaseModel):
    employee_id: int
    employee_name: str
    designation: str
    department: str
    office_location: str
    start_date: str
    letter_date: str
    company_address: str
    salary: str
    working_hours: str
    working_days: str
    authorized_signatory: str
    send: bool = False


class LetterTemplateCreate(BaseModel):
    name: str
    document_type: str
    content: str


class LetterTemplateUpdate(BaseModel):
    name: str
    document_type: str
    content: str


class DynamicLetterCreate(BaseModel):
    template_id: int
    employee_id: int
    send: bool = False
    placeholder_values: Optional[dict[str, str]] = None
    # Calculated from the admin's fixed-A4 template and stored with each
    # generated letter so recipient devices cannot choose new page boundaries.
    template_layout: Optional[List[dict]] = None
    layout_validated: bool = False


# =========================================================
# Attendance
# =========================================================
class CheckInRequest(BaseModel):
    ip_address: Optional[str] = None
    reason: Optional[str] = None  # required by the API if check-in is after the late cutoff
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    accuracy: Optional[float] = None


class CheckOutRequest(BaseModel):
    ip_address: Optional[str] = None
    reason: Optional[str] = None  # required by the API if check-out is before the early cutoff
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    accuracy: Optional[float] = None


class AttendanceOut(ORMBase):
    id: int
    is_display_only: bool = False
    user_id: int
    user_name: Optional[str] = None
    department: Optional[str] = None
    attendance_mode: Optional[str] = None
    attendance_date: date
    check_in: Optional[datetime] = None
    check_out: Optional[datetime] = None
    status: str
    leave_category: Optional[str] = None
    ip_address: Optional[str] = None
    reason: Optional[str] = None
    created_at: Optional[datetime] = None
    has_report: Optional[bool] = None
    is_working_sunday: Optional[bool] = None
    check_in_latitude: Optional[float] = None
    check_in_longitude: Optional[float] = None
    check_in_accuracy: Optional[float] = None
    check_out_latitude: Optional[float] = None
    check_out_longitude: Optional[float] = None
    check_out_accuracy: Optional[float] = None
    check_in_distance_meters: Optional[float] = None
    check_out_distance_meters: Optional[float] = None
    check_in_validation_method: Optional[Literal["ip", "location"]] = None
    check_out_validation_method: Optional[Literal["ip", "location"]] = None


class AttendanceManualUpdate(BaseModel):
    check_in: Optional[datetime] = None
    check_out: Optional[datetime] = None
    status: Optional[str] = None
    leave_category: Optional[str] = None


class WorkingSundayCreate(BaseModel):
    user_id: int
    work_date: date


class WorkingSundayOut(ORMBase):
    id: int
    user_id: int
    work_date: date
    marked_by: Optional[int] = None
    created_at: datetime
    source: str = "legacy_unknown"
    removed_at: Optional[datetime] = None
    removed_by: Optional[int] = None
    removal_reason: Optional[str] = None


class WorkingSundayRemovalOut(ORMBase):
    id: int
    working_sunday_id: int
    user_id: int
    employee_name: Optional[str] = None
    work_date: date
    removed_by: Optional[int] = None
    remover_name: Optional[str] = None
    removed_at: datetime
    reason: str


# =========================================================
# Attendance Corrections
# =========================================================

class CorrectionCreate(BaseModel):
    attendance_id: int
    reason: str
    new_check_in: Optional[str] = None  # Time string like "18:30"
    new_check_out: Optional[str] = None  # Time string like "18:30"
    user_id: Optional[int] = None


class CorrectionDecision(BaseModel):
    status: Literal["Approved", "Rejected"]


class CorrectionCancellation(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=255)


class LegacyCorrection149Cancellation(BaseModel):
    correction_id: Literal[149]
    attendance_id: Literal[1424]
    user_id: Literal[23]
    attendance_date: date
    expected_check_in: datetime
    expected_check_out: datetime
    expected_status: Literal[
        "Present", "Late", "Half Day", "Absent", "Holiday", "WFH", "On Leave", "Extra Working Day"
    ]
    restore_outcome: Literal["weekly_off_no_attendance"]
    confirmation: Literal["I_CONFIRM_CLEAR_ATTENDANCE_FOR_WEEKLY_OFF_149"]
    reason: str = Field(min_length=1, max_length=255)


class CorrectionOut(ORMBase):
    id: int
    attendance_id: int
    requested_by: int
    requester_name: Optional[str] = None
    reason: Optional[str] = None
    old_check_in: Optional[datetime] = None
    new_check_in: Optional[datetime] = None
    old_check_out: Optional[datetime] = None
    new_check_out: Optional[datetime] = None
    status: str
    created_at: datetime
    approved_by: Optional[int] = None
    approved_at: Optional[datetime] = None
    cancelled_by: Optional[int] = None
    cancelled_at: Optional[datetime] = None
    cancellation_reason: Optional[str] = None

# =========================================================
# Leave
# =========================================================
class LeaveTypeOut(ORMBase):
    id: int
    name: str
    total_days: int


class LeaveRequestAllocationOut(ORMBase):
    id: int
    allocation_date: date
    leave_category: str
    is_cancelled: bool = False


class LeaveRequestAllocationIn(BaseModel):
    allocation_date: date
    leave_category: str
    is_cancelled: bool = False


class LeaveRequestCreate(BaseModel):
    leave_type_id: Optional[int] = None
    from_date: date
    to_date: date
    reason: str = Field(..., min_length=1)
    leave_category: Optional[str] = None
    notify_email_ids: Optional[List[int]] = None
    user_id: Optional[int] = None  # Admin/SuperAdmin only: submit on behalf of this employee instead of self

    @field_validator("reason", mode="before")
    @classmethod
    def validate_reason(cls, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Reason is required")
        return value.strip()


class LeaveDecision(BaseModel):
    status: str  # "Approved" or "Rejected"


class LeaveCategoryOverride(BaseModel):
    leave_category: str  # admin can set this to "Privilege" (or any valid category)


class LeaveAllocationOverride(BaseModel):
    allocations: List[LeaveRequestAllocationIn]


class LeaveRequestOut(ORMBase):
    id: int
    user_id: int
    user_name: Optional[str] = None
    leave_type_id: Optional[int] = None
    from_date: date
    to_date: date
    total_days: Optional[int] = None
    reason: Optional[str] = None
    status: str
    leave_category: str
    allocation_summary: Optional[str] = None
    allocations: Optional[List[LeaveRequestAllocationOut]] = None
    approved_by: Optional[int] = None
    approved_at: Optional[datetime] = None 
    created_at: datetime


class LeaveEncashmentCreate(BaseModel):
    days: int
    user_id: Optional[int] = None  # Admin only: encash for this user


class LeaveEncashmentDecision(BaseModel):
    status: str  # "Approved" or "Rejected"


class LeaveEncashmentOut(ORMBase):
    id: int
    user_id: int
    user_name: Optional[str] = None
    days: int
    status: str
    approved_by: Optional[int] = None
    requested_at: datetime
    approved_at: Optional[datetime] = None


# =========================================================
# Leave Balance Response (ADD THIS - was missing)
# =========================================================
class LeaveBalanceResponse(BaseModel):
    user_id: int
    user_name: str
    paid_leave_available_this_month: int
    carried_leave: int
    leave_encashed: int
    total_leave_balance: int


# =========================================================
# Half Day
# =========================================================
class HalfDaySlot(str):
    MORNING = "morning"     # 10:00 AM - 2:30 PM
    AFTERNOON = "afternoon"  # 2:30 PM - 6:30 PM


class HalfDayCreate(BaseModel):
    attendance_date: date
    slot: str  # "morning" or "afternoon"
    reason: Optional[str] = None


class HalfDayDecision(BaseModel):
    status: str  # "Approved" or "Rejected"


class HalfDayOut(ORMBase):
    id: int
    user_id: int
    user_name: Optional[str] = None
    attendance_date: date
    slot: str
    reason: Optional[str] = None
    status: str
    approved_by: Optional[int] = None
    requested_at: datetime
    approved_at: Optional[datetime] = None


# =========================================================
# Work From Home
# =========================================================
class WFHCreate(BaseModel):
    attendance_date: date
    reason: Optional[str] = None

    @field_validator("attendance_date")
    def validate_attendance_date(cls, value: date) -> date:
        ist_today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        if value < ist_today:
            raise ValueError("attendance_date cannot be in the past")
        return value


class WFHDecision(BaseModel):
    status: str  # "Approved" or "Rejected"


class WFHOut(ORMBase):
    id: int
    user_id: int
    user_name: Optional[str] = None
    attendance_date: date
    reason: Optional[str] = None
    status: str
    approved_by: Optional[int] = None
    requested_at: datetime
    approved_at: Optional[datetime] = None

# =========================================================
# Holidays
# =========================================================
class HolidayCreate(BaseModel):
    holiday_date: date
    holiday_name: str
    applies_to: str = "all_users"
    user_ids: list[int] = Field(default_factory=list)
    team_ids: list[int] = Field(default_factory=list)


class HolidayRangeCreate(BaseModel):
    from_date: date
    to_date: date
    holiday_name: str
    applies_to: str = "all_users"
    user_ids: list[int] = Field(default_factory=list)
    team_ids: list[int] = Field(default_factory=list)


class HolidayOut(ORMBase):
    id: int
    holiday_date: date
    holiday_name: str
    applies_to: str
    user_ids: list[int] = Field(default_factory=list)
    team_ids: list[int] = Field(default_factory=list)
    user_names: list[str] = Field(default_factory=list)
    team_names: list[str] = Field(default_factory=list)
    created_by: int
    created_at: datetime


# =========================================================
# Company Settings
# =========================================================
class CompanySettingsUpdate(BaseModel):
    office_start_time: Optional[time] = None
    office_end_time: Optional[time] = None
    late_grace_minutes: Optional[int] = None
    weekly_off_day: Optional[str] = None
    sandwich_method_enabled: Optional[bool] = None
    salary_slip_notifications_enabled: Optional[bool] = None
    salary_payment_mode: Optional[str] = Field(default=None, max_length=50)
    company_name: Optional[str] = None
    company_address: Optional[str] = None
    attendance_location_enabled: Optional[bool] = None
    office_latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    office_longitude: Optional[float] = Field(default=None, ge=-180, le=180)
    attendance_radius_meters: Optional[int] = Field(default=None, ge=1, le=10000)
    attendance_validation_mode: Optional[Literal["ip_only", "location_only", "ip_or_location"]] = None


class CompanySettingsOut(ORMBase):
    id: int
    office_start_time: time
    office_end_time: time
    late_grace_minutes: int
    weekly_off_day: str
    sandwich_method_enabled: bool = False
    salary_slip_notifications_enabled: bool = True
    salary_payment_mode: str = ""
    company_name: str
    company_address: str
    attendance_location_enabled: bool = False
    office_latitude: Optional[float] = None
    office_longitude: Optional[float] = None
    attendance_radius_meters: int = 200
    attendance_validation_mode: Literal["ip_only", "location_only", "ip_or_location"] = "ip_only"


# =========================================================
# Device Requests
# =========================================================
class DeviceRequestCreate(BaseModel):
    device_token: str
    device_name: str
    browser_name: str


class DeviceRequestDecision(BaseModel):
    status: str  # "Approved" or "Rejected"


class DeviceRequestOut(ORMBase):
    id: int
    user_id: int
    user_name: Optional[str] = None
    device_token: Optional[str] = None
    device_name: Optional[str] = None
    browser_name: Optional[str] = None
    status: str
    requested_at: datetime
    approved_by: Optional[int] = None


# =========================================================
# Notification Emails
# =========================================================
class NotificationEmailCreate(BaseModel):
    name: str
    email: EmailStr
    is_active: bool = True


class NotificationEmailOut(ORMBase):
    id: int
    name: Optional[str] = None
    email: Optional[EmailStr] = None
    is_active: bool


# =========================================================
# Office IPs
# =========================================================
class OfficeIPCreate(BaseModel):
    ip_address: str
    network_name: Optional[str] = None
    status: str = "active"


class OfficeIPOut(ORMBase):
    id: int
    ip_address: str
    network_name: Optional[str] = None
    status: str
    created_at: datetime


# =========================================================
# Activity Logs
# =========================================================
class ActivityLogOut(ORMBase):
    id: int
    user_id: int
    user_name: Optional[str] = None
    activity: str
    created_at: datetime


# =========================================================
# Dashboard / Reports
# =========================================================
class DashboardSummary(BaseModel):
    total_employees: int
    present_today: int
    late_today: int
    half_day_today: int
    absent_today: int
    on_leave_today: int
    pending_corrections: int
    pending_leaves: int
    pending_device_requests: int


# =========================================================
# Admin Dashboard Stats
# =========================================================
class TodayAttendanceOut(BaseModel):
    user_id: int
    user_name: str
    department: str
    check_in: Optional[datetime] = None
    check_out: Optional[datetime] = None
    status: str
    reason: Optional[str] = None
    report: Optional[str] = None
    has_report: Optional[bool] = None
    attendance_mode: str = "office"
    check_in_latitude: Optional[float] = None
    check_in_longitude: Optional[float] = None
    check_in_accuracy: Optional[float] = None
    check_out_latitude: Optional[float] = None
    check_out_longitude: Optional[float] = None
    check_out_accuracy: Optional[float] = None


class AdminDashboardStats(BaseModel):
    total_employees: int
    present_today: int
    absent_today: int
    half_day_today: int
    late_today: int
    wfh_today: int
    extra_working_day_today: int = 0
    holiday_today: int
    pending_leave_requests: int
    pending_half_day_requests: int
    pending_wfh_requests: int
    feedback_count: int
    new_feedback_count: int
    pending_corrections: int
    pending_device_requests: int
    monthly_leave_used: int
    today_attendance: List[TodayAttendanceOut]

    class Config:
     from_attributes = True
# =========================================================
# Employee Dashboard Stats
# =========================================================
class EmployeeDashboardStats(BaseModel):
    user_id: int
    user_name: str
    today_status: str
    late_grace_minutes: int
    check_in: Optional[datetime] = None
    check_out: Optional[datetime] = None
    pending_leave_requests: int
    pending_corrections: int


# =========================================================
# Attendance History / Calendar
# =========================================================
class AttendanceHistoryResponse(BaseModel):
    records: List[AttendanceOut]
    summary: dict


class AttendanceCalendarDay(BaseModel):
    date: date
    status: Optional[str] = None
    check_in: Optional[datetime] = None
    check_out: Optional[datetime] = None
    hours_worked: Optional[float] = None


class AttendanceCalendarResponse(BaseModel):
    user_id: int
    user_name: str
    month: int
    year: int
    days: List[AttendanceCalendarDay]


class MonthlySummaryResponse(BaseModel):
    user_id: int
    user_name: str
    month: int
    year: int
    total_days: int
    working_days: int
    present: int
    absent: int
    half_day: int
    late: int
    holiday: int
    wfh: int

# =========================================================
# REPORT SYSTEM SCHEMAS
# =========================================================

# Report Department
class ReportDepartmentOut(ORMBase):
    id: int
    name: str
    created_at: datetime


# Report Type
class ReportTypeOut(ORMBase):
    id: int
    department_id: int
    name: str
    sort_order: int
    created_at: datetime


# Report Subtype
class ReportSubtypeOut(ORMBase):
    id: int
    type_id: int
    name: str
    has_quantity: bool
    has_duration: bool
    has_description: bool
    sort_order: int
    created_at: datetime


# Report Type with Subtypes (for frontend hierarchy)
class ReportTypeWithSubtypes(ReportTypeOut):
    subtypes: List[ReportSubtypeOut]


# Report Department with Types (for frontend hierarchy)
class ReportDepartmentWithTypes(ReportDepartmentOut):
    types: List[ReportTypeWithSubtypes]


# Create Report Request
class ReportCreate(BaseModel):
    attendance_date: date
    department_id: int
    type_id: Optional[int] = None
    subtype_id: Optional[int] = None
    quantity: Optional[int] = None
    duration: Optional[str] = None
    description: Optional[str] = None

# Report Out
class ReportOut(ORMBase):
    id: int
    user_id: int
    attendance_date: date
    department_id: int
    type_id: Optional[int] = None
    subtype_id: Optional[int] = None
    quantity: Optional[int] = None
    duration: Optional[float] = None
    description: Optional[str] = None
    status: str
    created_at: datetime
    updated_at: Optional[datetime] = None


# Report with User Info
class ReportWithUserOut(ReportOut):
    user_name: str
    user_department: str
    department_name: str
    type_name: Optional[str] = None
    subtype_name: Optional[str] = None


# Check if Report Exists for a Date
class ReportStatusResponse(BaseModel):
    has_report: bool
    report_id: Optional[int] = None
    status: Optional[str] = None


# ============================================================
# DYNAMIC REPORT SYSTEM SCHEMAS
# ============================================================

# Department Schemas
class DepartmentBase(BaseModel):
    name: str
    is_active: bool = True


class DepartmentCreate(DepartmentBase):
    pass


class DepartmentOut(ORMBase):
    id: int
    name: str
    is_active: bool
    created_by: int
    created_at: datetime


class UserDepartmentBase(BaseModel):
    department_id: int
    is_primary: bool = False


class UserDepartmentCreate(UserDepartmentBase):
    pass


class UserDepartmentOut(ORMBase):
    id: int
    user_id: int
    department_id: int
    is_primary: bool
    created_at: datetime


# Dynamic Report Type Schemas
class DynamicReportTypeBase(BaseModel):
    department_id: int
    name: str
    sort_order: int = 0
    is_active: bool = True


class DynamicReportTypeCreate(DynamicReportTypeBase):
    pass


class _DynamicReportNameUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("Name is required")
        return name


class DynamicReportTypeUpdate(_DynamicReportNameUpdate):
    pass


class DynamicReportTypeOut(ORMBase):
    id: int
    department_id: int
    name: str
    sort_order: int
    is_active: bool
    created_by: int
    created_at: datetime
    subtypes: List["DynamicReportSubtypeOut"] = []


# Dynamic Report Subtype Schemas
class DynamicReportSubtypeBase(BaseModel):
    type_id: int
    name: str
    has_quantity: bool = True
    has_duration: bool = True
    has_description: bool = False
    sort_order: int = 0
    is_active: bool = True


class DynamicReportSubtypeCreate(DynamicReportSubtypeBase):
    pass


class DynamicReportSubtypeUpdate(_DynamicReportNameUpdate):
    has_quantity: bool
    has_duration: bool
    has_description: bool


class DynamicReportSubtypeOut(ORMBase):
    id: int
    type_id: int
    name: str
    has_quantity: bool
    has_duration: bool
    has_description: bool
    sort_order: int
    is_active: bool
    created_by: int
    created_at: datetime


# Dynamic Report Field Schemas
class DynamicReportFieldBase(BaseModel):
    name: str
    field_type: str
    is_default: bool = False
    show_in_report: bool = True
    is_required: bool = False
    sort_order: int = 0
    is_active: bool = True


class DynamicReportFieldCreate(DynamicReportFieldBase):
    pass


class DynamicReportFieldOut(ORMBase):
    id: int
    name: str
    field_type: str
    is_default: bool
    show_in_report: bool
    is_required: bool
    sort_order: int
    is_active: bool
    created_by: int
    created_at: datetime


# Report Default Row Schemas
class ReportDefaultRowBase(BaseModel):
    department_id: int
    subtype_id: int
    is_default: bool = True


class ReportDefaultRowCreate(ReportDefaultRowBase):
    pass


class ReportDefaultRowOut(ORMBase):
    id: int
    department_id: int
    subtype_id: int
    is_default: bool
    created_by: int
    created_at: datetime


# User Daily Row Schemas
class UserDailyRowBase(BaseModel):
    attendance_date: date
    subtype_id: int
    is_custom: bool = True


class UserDailyRowCreate(UserDailyRowBase):
    pass


class UserDailyRowOut(ORMBase):
    id: int
    user_id: int
    attendance_date: date
    subtype_id: int
    is_custom: bool
    created_at: datetime

# Daily Report Data Schemas
class DailyReportDataBase(BaseModel):
    attendance_date: date
    subtype_id: Optional[int] = None
    department_id: Optional[int] = None
    quantity: Optional[int] = None
    duration: Optional[str] = None
    description: Optional[str] = None
    custom_fields: Optional[str] = None
    
    @field_validator('attendance_date', mode='before')
    @classmethod
    def validate_attendance_date(cls, v):
        """Convert string date to date object"""
        if isinstance(v, str):
            try:
                return datetime.strptime(v, '%Y-%m-%d').date()
            except ValueError:
                raise ValueError(f'Invalid date format: {v}. Expected YYYY-MM-DD')
        return v
    
    @field_validator('subtype_id', mode='before')
    @classmethod
    def validate_subtype_id(cls, v):
        if v is None or v == "" or v == "null":
            return None
        try:
            return int(v)
        except (ValueError, TypeError):
            return None
    
    @field_validator('quantity', mode='before')
    @classmethod
    def validate_quantity(cls, v):
        if v is None or v == "" or v == "null":
            return None
        try:
            return int(v)
        except (ValueError, TypeError):
            return None

    @field_validator('department_id', mode='before')
    @classmethod
    def validate_department_id(cls, v):
        if v is None or v == "" or v == "null":
            return None
        try:
            return int(v)
        except (ValueError, TypeError):
            raise ValueError("Department ID must be a valid integer.")

    @field_validator('duration', mode='before')
    @classmethod
    def validate_duration(cls, v):
        if v is None or v == "" or v == "null":
            return None
        if isinstance(v, str):
            v = v.strip()
            if not v:
                raise ValueError("Duration must be a valid number.")
        try:
            # Accept numeric values and numeric strings only
            float(v)
        except (ValueError, TypeError):
            raise ValueError("Duration must be a valid number.")
        return str(v)

class DailyReportDataCreate(DailyReportDataBase):
    pass


class DailyReportDataOut(ORMBase):
    id: int
    user_id: int
    attendance_date: date
    department_id: int
    subtype_id: Optional[int] = None
    quantity: Optional[int] = None
    duration: Optional[str] = None
    description: Optional[str] = None
    custom_fields: Optional[str] = None
    submitted_at: datetime
    updated_at: Optional[datetime] = None


# Complete Report Structure for Frontend
class ReportStructureResponse(BaseModel):
    departments: List[DepartmentOut]
    types: List[DynamicReportTypeOut]
    subtypes: List[DynamicReportSubtypeOut]
    fields: List[DynamicReportFieldOut]
    default_rows: List[ReportDefaultRowOut]


# User's Daily Report Response
class UserDailyReportResponse(BaseModel):
    date: date
    department_id: int
    department_name: str
    assigned_departments: List[dict] = []
    default_subtype_ids: List[int] = []
    custom_subtype_ids: List[int] = []
    custom_rows: List[UserDailyRowOut] = []
    report_data: List[DailyReportDataOut] = []
    all_subtypes: List[DynamicReportSubtypeOut] = []
    all_subtypes: List[DynamicReportSubtypeOut]


# =========================================================
# RESOURCES
# =========================================================

class ResourceCreate(BaseModel):
    """Request body for creating/updating a resource"""
    name: str
    description: Optional[str] = None
    visibility_type: str  # "all_employees", "departments", "specific_employees"
    department_ids: Optional[List[int]] = None  # For visibility_type="departments"
    employee_ids: Optional[List[int]] = None  # For visibility_type="specific_employees"

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Resource name is required")
        return value.strip()

    @field_validator("visibility_type")
    @classmethod
    def validate_visibility(cls, value: str) -> str:
        if value not in {"all_employees", "departments", "specific_employees"}:
            raise ValueError("Invalid visibility type")
        return value


class ResourceOut(ORMBase):
    """Response model for a resource"""
    id: int
    name: str
    description: Optional[str] = None
    file_name: str
    visibility_type: str
    created_by: int
    created_at: datetime
    updated_at: Optional[datetime] = None


class ResourceDetailOut(ORMBase):
    """Detailed response model including access information"""
    id: int
    name: str
    description: Optional[str] = None
    file_name: str
    visibility_type: str
    created_by: int
    created_at: datetime
    updated_at: Optional[datetime] = None
    department_ids: List[int] = []
    employee_ids: List[int] = []


class TeamMemberOut(ORMBase):
    id: int
    name: str
    role: str
    department: str
    designation: str
    status: str


class TeamOut(ORMBase):
    id: int
    name: str
    department_id: Optional[int] = None
    team_leader_id: Optional[int] = None
    status: str
    created_at: datetime
    updated_at: Optional[datetime] = None
    team_leader: Optional[UserOut] = None
    members: List[TeamMemberOut] = []


class TeamCreate(BaseModel):
    name: str
    department_id: Optional[int] = None
    team_leader_id: Optional[int] = None
    member_ids: List[int] = []
    status: Literal["active", "inactive"] = "active"


class TeamUpdate(BaseModel):
    name: Optional[str] = None
    department_id: Optional[int] = None
    team_leader_id: Optional[int] = None
    member_ids: Optional[List[int]] = None
    status: Optional[Literal["active", "inactive"]] = None
