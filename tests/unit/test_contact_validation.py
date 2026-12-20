import pytest
from pydantic import ValidationError

from nexuscrm.modules.contacts.models import ContactSource, ContactStage
from nexuscrm.modules.contacts.schemas import ContactCreate, ContactUpdate


def test_contact_create_valid():
    contact = ContactCreate(
        name="عبدالله المحمدي",
        email="abdullah@example.com",
        phone="+966501234567",
        stage=ContactStage.LEAD,
        source=ContactSource.WEBSITE,
    )
    assert contact.name == "عبدالله المحمدي"
    assert contact.email == "abdullah@example.com"
    assert contact.stage == ContactStage.LEAD


def test_contact_create_invalid_email():
    with pytest.raises(ValidationError):
        ContactCreate(
            name="سالم القحطاني",
            email="not-an-email",
        )


def test_contact_update_empty_dump_excludes_unset():
    update_in = ContactUpdate()
    dumped = update_in.model_dump(exclude_unset=True)
    assert dumped == {}


def test_contact_update_selective_fields():
    update_in = ContactUpdate(name="مؤسسة النور المحدثة", stage=ContactStage.QUALIFIED)
    dumped = update_in.model_dump(exclude_unset=True)
    assert dumped == {
        "name": "مؤسسة النور المحدثة",
        "stage": ContactStage.QUALIFIED,
    }
    assert "email" not in dumped
    assert "phone" not in dumped
