"""
Central Models Registry:
Imports all SQLAlchemy model modules so they are registered on `Base.metadata`
and avoid schema drift or `InvalidRequestError` in async runtime.
"""

import mutabi.modules.audit.models  # noqa: F401
import mutabi.modules.auth.models  # noqa: F401
import mutabi.modules.contacts.models  # noqa: F401
import mutabi.modules.interactions.models  # noqa: F401
import mutabi.modules.pipeline.models  # noqa: F401
import mutabi.modules.tickets.models  # noqa: F401
import mutabi.modules.workflows.models  # noqa: F401
