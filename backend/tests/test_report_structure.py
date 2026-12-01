import os
import uuid
from datetime import date

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from auth import get_current_user
from database import Base, get_db
from models import (
    DailyReportData,
    Department,
    DynamicReportSubtype,
    DynamicReportType,
    ReportDefaultRow,
    User,
)
import routers.reports as reports_router


@pytest.fixture
def report_structure_context(tmp_path):
    database_path = (tmp_path / "report-structure.sqlite").as_posix()
    test_engine = create_engine(
        f"sqlite:///{database_path}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=test_engine)
    db = sessionmaker(bind=test_engine)()
    suffix = uuid.uuid4().hex[:8]
    admin = User(
        name=f"Report Admin {suffix}",
        mobile=f"8{suffix}",
        email=f"report_admin_{suffix}@example.com",
        password_hash="test-hash",
        role="superadmin",
        department="Test",
        designation="Tester",
        status="active",
    )
    unauthorized_user = User(
        name=f"Report User {suffix}",
        mobile=f"9{suffix}",
        email=f"report_user_{suffix}@example.com",
        password_hash="test-hash",
        role="user",
        department="Test",
        designation="Tester",
        status="active",
    )
    db.add_all([admin, unauthorized_user])
    db.commit()
    db.refresh(admin)
    db.refresh(unauthorized_user)

    app = FastAPI()
    app.include_router(reports_router.router, prefix="/reports")
    app.state.current_user = admin
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: app.state.current_user
    context = {
        "app": app,
        "client": TestClient(app),
        "db": db,
        "admin": admin,
        "unauthorized_user": unauthorized_user,
    }
    try:
        yield context
    finally:
        app.dependency_overrides.clear()
        db.close()
        Base.metadata.drop_all(bind=test_engine)
        test_engine.dispose()


def _create_report_structure(db: Session, user: User):
    suffix = uuid.uuid4().hex[:8]
    department = Department(name=f"Report Department {suffix}", created_by=user.id)
    db.add(department)
    db.flush()
    report_type = DynamicReportType(
        department_id=department.id,
        name=f"Type {suffix}",
        created_by=user.id,
        is_active=1,
    )
    db.add(report_type)
    db.flush()
    subtype = DynamicReportSubtype(
        type_id=report_type.id,
        name=f"Subtype {suffix}",
        created_by=user.id,
        has_quantity=True,
        has_duration=False,
        has_description=False,
        is_active=1,
    )
    second_subtype = DynamicReportSubtype(
        type_id=report_type.id,
        name=f"Other Subtype {suffix}",
        created_by=user.id,
        is_active=1,
    )
    db.add_all([subtype, second_subtype])
    db.flush()
    selected_default = ReportDefaultRow(
        department_id=department.id,
        subtype_id=subtype.id,
        is_default=1,
        created_by=user.id,
    )
    unselected_default = ReportDefaultRow(
        department_id=department.id,
        subtype_id=second_subtype.id,
        is_default=0,
        created_by=user.id,
    )
    db.add_all([selected_default, unselected_default])
    db.commit()
    return department, report_type, subtype, second_subtype


def test_update_type_name_preserves_department_and_default_mappings(report_structure_context):
    context = report_structure_context
    department, report_type, subtype, second_subtype = _create_report_structure(
        context["db"], context["admin"]
    )
    original_mappings = [
        (row.subtype_id, row.is_default)
        for row in context["db"].query(ReportDefaultRow)
        .filter(ReportDefaultRow.department_id == department.id)
        .order_by(ReportDefaultRow.id)
        .all()
    ]

    response = context["client"].put(
        f"/reports/admin/types/{report_type.id}",
        json={"name": "Renamed Type"},
    )

    assert response.status_code == 200
    assert response.json()["id"] == report_type.id
    assert response.json()["name"] == "Renamed Type"
    context["db"].refresh(report_type)
    assert report_type.department_id == department.id
    assert context["db"].query(DynamicReportType).count() == 1
    assert [
        (row.subtype_id, row.is_default)
        for row in context["db"].query(ReportDefaultRow)
        .filter(ReportDefaultRow.department_id == department.id)
        .order_by(ReportDefaultRow.id)
        .all()
    ] == original_mappings
    assert {subtype.id, second_subtype.id} == {item[0] for item in original_mappings}


def test_update_subtype_name_and_flags_preserves_type_and_default_mappings(report_structure_context):
    context = report_structure_context
    department, report_type, subtype, _ = _create_report_structure(
        context["db"], context["admin"]
    )
    historical_report = DailyReportData(
        user_id=context["admin"].id,
        attendance_date=date(2026, 12, 1),
        department_id=department.id,
        subtype_id=subtype.id,
        quantity=7,
        description="Historical value",
    )
    context["db"].add(historical_report)
    context["db"].commit()
    original_mappings = [
        (row.subtype_id, row.is_default)
        for row in context["db"].query(ReportDefaultRow)
        .filter(ReportDefaultRow.department_id == department.id)
        .order_by(ReportDefaultRow.id)
        .all()
    ]

    response = context["client"].put(
        f"/reports/admin/subtypes/{subtype.id}",
        json={
            "name": "Renamed Subtype",
            "has_quantity": False,
            "has_duration": True,
            "has_description": True,
        },
    )

    assert response.status_code == 200
    assert response.json()["id"] == subtype.id
    assert response.json()["name"] == "Renamed Subtype"
    assert response.json()["has_quantity"] is False
    assert response.json()["has_duration"] is True
    assert response.json()["has_description"] is True
    context["db"].refresh(subtype)
    assert subtype.type_id == report_type.id
    assert context["db"].query(DynamicReportSubtype).count() == 2
    assert [
        (row.subtype_id, row.is_default)
        for row in context["db"].query(ReportDefaultRow)
        .filter(ReportDefaultRow.department_id == department.id)
        .order_by(ReportDefaultRow.id)
        .all()
    ] == original_mappings
    persisted_report = context["db"].query(DailyReportData).filter(
        DailyReportData.id == historical_report.id
    ).one()
    assert persisted_report.quantity == 7
    assert persisted_report.description == "Historical value"


@pytest.mark.parametrize(
    ("flag", "initial_value", "updated_value"),
    [
        ("has_quantity", True, False),
        ("has_duration", False, True),
        ("has_description", False, True),
    ],
)
def test_subtype_field_flags_update_independently(
    report_structure_context, flag, initial_value, updated_value
):
    context = report_structure_context
    _, _, subtype, _ = _create_report_structure(context["db"], context["admin"])
    payload = {
        "name": subtype.name,
        "has_quantity": subtype.has_quantity,
        "has_duration": subtype.has_duration,
        "has_description": subtype.has_description,
    }
    assert payload[flag] is initial_value
    payload[flag] = updated_value

    response = context["client"].put(
        f"/reports/admin/subtypes/{subtype.id}",
        json=payload,
    )

    assert response.status_code == 200
    assert response.json()[flag] is updated_value


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/reports/admin/types/1", {"name": "Unauthorized"}),
        (
            "/reports/admin/subtypes/1",
            {
                "name": "Unauthorized",
                "has_quantity": True,
                "has_duration": True,
                "has_description": False,
            },
        ),
    ],
)
def test_report_structure_edits_require_manage_permission(
    report_structure_context, path, payload
):
    context = report_structure_context
    context["app"].state.current_user = context["unauthorized_user"]

    response = context["client"].put(path, json=payload)

    assert response.status_code == 403


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/reports/admin/types/999999", {"name": "Missing"}),
        ("/reports/admin/types/0", {"name": "Missing"}),
        (
            "/reports/admin/subtypes/999999",
            {
                "name": "Missing",
                "has_quantity": True,
                "has_duration": True,
                "has_description": False,
            },
        ),
        (
            "/reports/admin/subtypes/0",
            {
                "name": "Missing",
                "has_quantity": True,
                "has_duration": True,
                "has_description": False,
            },
        ),
    ],
)
def test_report_structure_edits_return_404_for_missing_records(
    report_structure_context, path, payload
):
    response = report_structure_context["client"].put(path, json=payload)

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/reports/admin/types/1", {"name": "   "}),
        (
            "/reports/admin/subtypes/1",
            {
                "name": "   ",
                "has_quantity": True,
                "has_duration": True,
                "has_description": False,
            },
        ),
    ],
)
def test_report_structure_edits_reject_blank_names(
    report_structure_context, path, payload
):
    response = report_structure_context["client"].put(path, json=payload)

    assert response.status_code == 422


def test_subtype_delete_remains_soft_and_disabled_entries_can_be_reenabled(
    report_structure_context,
):
    context = report_structure_context
    department, report_type, subtype, _ = _create_report_structure(
        context["db"], context["admin"]
    )
    historical_report = DailyReportData(
        user_id=context["admin"].id,
        attendance_date=date(2026, 12, 1),
        department_id=department.id,
        subtype_id=subtype.id,
        quantity=7,
        description="Historical value",
    )
    context["db"].add(historical_report)
    context["db"].commit()

    delete_response = context["client"].delete(
        f"/reports/admin/subtypes/{subtype.id}"
    )

    assert delete_response.status_code == 200
    context["db"].refresh(subtype)
    assert subtype.is_active == 0
    assert context["db"].query(DailyReportData).filter(
        DailyReportData.id == historical_report.id
    ).one().description == "Historical value"
    active_subtypes = context["client"].get("/reports/subtypes").json()
    assert subtype.id not in {item["id"] for item in active_subtypes}
    assert subtype.id in {
        item["id"]
        for item in context["client"].get("/reports/admin/subtypes").json()
    }
    assert context["db"].query(ReportDefaultRow).filter(
        ReportDefaultRow.subtype_id == subtype.id
    ).count() == 0

    enable_response = context["client"].put(
        f"/reports/admin/subtypes/{subtype.id}/enable"
    )

    assert enable_response.status_code == 200
    context["db"].refresh(subtype)
    assert subtype.is_active == 1
    assert subtype.id in {
        item["id"] for item in context["client"].get("/reports/subtypes").json()
    }
    assert context["db"].query(ReportDefaultRow).filter(
        ReportDefaultRow.subtype_id == subtype.id
    ).count() == 0


def test_type_delete_remains_soft_and_keeps_historical_report_data(
    report_structure_context,
):
    context = report_structure_context
    department, report_type, subtype, _ = _create_report_structure(
        context["db"], context["admin"]
    )
    historical_report = DailyReportData(
        user_id=context["admin"].id,
        attendance_date=date(2026, 12, 1),
        department_id=department.id,
        subtype_id=subtype.id,
        quantity=7,
        description="Historical value",
    )
    context["db"].add(historical_report)
    context["db"].commit()

    response = context["client"].delete(
        f"/reports/admin/types/{report_type.id}"
    )

    assert response.status_code == 200
    context["db"].refresh(report_type)
    context["db"].refresh(subtype)
    assert report_type.is_active == 0
    assert subtype.is_active == 0
    assert context["db"].query(DailyReportData).filter(
        DailyReportData.id == historical_report.id
    ).one().description == "Historical value"
    assert report_type.id not in {
        item["id"] for item in context["client"].get("/reports/types").json()
    }
    assert report_type.id in {
        item["id"]
        for item in context["client"].get("/reports/admin/types").json()
    }

    enable_type_response = context["client"].put(
        f"/reports/admin/types/{report_type.id}/enable"
    )

    assert enable_type_response.status_code == 200
    context["db"].refresh(report_type)
    context["db"].refresh(subtype)
    assert report_type.is_active == 1
    assert subtype.is_active == 0
    assert report_type.id in {
        item["id"] for item in context["client"].get("/reports/types").json()
    }
