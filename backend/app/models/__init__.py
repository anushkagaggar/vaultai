# Import every model here. Alembic's autogenerate (alembic/env.py does `import app.models`) only
# knows about tables whose classes have been imported, and it proposes to DROP any table in the
# database that it does not know about. So a model missing from this list is a migration hazard.
from app.models.user import User
from app.models.expense import Expense
from .insight import Insight
from app.models.execution import InsightExecution
from app.models.plan import Plan
from app.models.rag_document import RagDocument
from app.models.bill import BillUpload, CategoryFeedback
from app.models.feedback import Feedback
from app.models.api_token import ApiToken, McpAudit
