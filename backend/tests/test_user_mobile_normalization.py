import pytest
from pydantic import ValidationError

from schemas import PersonalProfileUpdate, UserCreate, UserUpdate


def test_mobile_whitespace_is_removed_from_user_create_and_update():
    user = UserCreate(
        name="Example User",
        mobile=" 98765 43210 ",
        department="Operations",
        designation="Associate",
        date_of_joining="2026-01-01",
        password="temporary-password",
    )
    update = UserUpdate(mobile=" 98765\t43210 ")

    assert user.mobile == "9876543210"
    assert update.mobile == "9876543210"


def test_mobile_whitespace_is_removed_from_personal_profile_update():
    update = PersonalProfileUpdate(mobile=" 98765 43210 ")

    assert update.mobile == "9876543210"


@pytest.mark.parametrize("model, payload", [
    (UserCreate, {
        "name": "Example User",
        "mobile": "   ",
        "department": "Operations",
        "designation": "Associate",
        "date_of_joining": "2026-01-01",
        "password": "temporary-password",
    }),
    (UserUpdate, {"mobile": " \t "}),
])
def test_mobile_cannot_be_only_whitespace(model, payload):
    with pytest.raises(ValidationError):
        model(**payload)
