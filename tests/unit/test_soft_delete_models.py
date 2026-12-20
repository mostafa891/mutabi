"""
فحص سلامة معمارية الحذف الناعم (Soft Delete) عبر كافة النماذج والجداول.
التأكد من أن جميع الكيانات التاريخية ترث خصائص الحذف الناعم لمنع فقدان البيانات.
"""

from nexuscrm.core.base_models import SoftDeleteMixin
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.interactions.models import Interaction
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket
from nexuscrm.modules.workflows.models import Workflow, WorkflowTriggerType


def test_models_inherit_soft_delete_mixin():
    """التحقق من أن جميع الجداول التاريخية ترث SoftDeleteMixin مباشرة."""
    assert issubclass(Contact, SoftDeleteMixin)
    assert issubclass(Interaction, SoftDeleteMixin)
    assert issubclass(Ticket, SoftDeleteMixin)
    assert issubclass(Deal, SoftDeleteMixin)
    assert issubclass(Workflow, SoftDeleteMixin)


def test_soft_delete_attributes_present_on_instances():
    """التحقق من وجود حقلي is_deleted و deleted_at على الكلاسات."""
    for model_cls in [Contact, Interaction, Ticket, Deal, Workflow]:
        assert hasattr(model_cls, "is_deleted")
        assert hasattr(model_cls, "deleted_at")

    # التحقق من أن الكائنات تملك الحقول وتتعامل معها بنجاح
    contact = Contact(name="عميل تجريبي", is_deleted=False)
    assert contact.is_deleted is False
    assert contact.deleted_at is None

    interaction = Interaction(raw_text="محادثة تجريبية", is_deleted=False)
    assert interaction.is_deleted is False
    assert interaction.deleted_at is None

    ticket = Ticket(subject="تذكرة تجريبية", is_deleted=False)
    assert ticket.is_deleted is False
    assert ticket.deleted_at is None

    deal = Deal(title="صفقة تجريبية", is_deleted=False)
    assert deal.is_deleted is False
    assert deal.deleted_at is None

    workflow = Workflow(
        name="مسار تجريبي",
        trigger_type=WorkflowTriggerType.CONTACT_CREATED,
        is_deleted=False,
    )
    assert workflow.is_deleted is False
    assert workflow.deleted_at is None
