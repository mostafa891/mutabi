"""
Central Models Registry:
Imports all SQLAlchemy model modules so they are registered on `Base.metadata`
and avoid schema drift or `InvalidRequestError` in async runtime.
"""

import nexuscrm.modules.audit.models  # noqa: F401
import nexuscrm.modules.auth.models  # noqa: F401
import nexuscrm.modules.contacts.models  # noqa: F401
import nexuscrm.modules.interactions.models  # noqa: F401
import nexuscrm.modules.pipeline.models  # noqa: F401
import nexuscrm.modules.tickets.models  # noqa: F401
import nexuscrm.modules.workflows.models  # noqa: F401
